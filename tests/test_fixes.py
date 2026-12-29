"""Small fixes to starting, moving, installing and the Claude tools: python -m unittest discover tests"""
import base64
import os
import random
import ssl
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("ANDROIDBOX_HOME", tempfile.mkdtemp(prefix="androidbox-test-"))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp(prefix="androidbox-local-"))

from androidbox import claude, emulator, installer, instances, macros, mirror, native, paths, relocate, vision  # noqa: E402
from androidbox.proto import emulator_controller_pb2 as pb  # noqa: E402


def folder(test):
    made = tempfile.TemporaryDirectory()
    test.addCleanup(made.cleanup)
    return Path(made.name)


def patched(test, owner, name, value):
    patch = mock.patch.object(owner, name, value)
    patch.start()
    test.addCleanup(patch.stop)


class FreshPC(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "only Windows fetches root certificates on demand")
    def test_windows_itself_checks_certificates(self):
        self.assertEqual(ssl.SSLContext.__module__.partition(".")[0], "truststore")

    def test_starting_makes_the_folder_the_emulator_cannot_do_without(self):
        # With no %USERPROFILE%\.android the emulator retries a lock file in it for ever and never boots
        home = folder(self)
        patched(self, paths, "LOGS", home / "logs")
        machine = emulator.Emulator(instances.Instance(id="box", name="A", slot=0, storage_path=str(home)))
        with mock.patch.object(emulator.Path, "home", return_value=home), \
                mock.patch.object(instances, "write_avd", return_value=False), \
                mock.patch.object(emulator.Emulator, "wait_for_previous_run"), \
                mock.patch.object(emulator, "run"), \
                mock.patch.object(emulator.subprocess, "Popen"):
            machine.start()
        self.assertTrue((home / ".android").is_dir())

    def test_the_adb_key_exists_before_the_emulator_is_launched(self):
        # The emulator hands Android the key it finds at launch. adb only makes one when it first runs, so on a
        # new PC Android booted without it and adb stayed unauthorized
        home = folder(self)
        patched(self, paths, "LOGS", home / "logs")
        machine = emulator.Emulator(instances.Instance(id="box", name="A", slot=0, storage_path=str(home)))
        calls = []
        with mock.patch.object(emulator.Path, "home", return_value=home), \
                mock.patch.object(instances, "write_avd", return_value=False), \
                mock.patch.object(emulator.Emulator, "wait_for_previous_run"), \
                mock.patch.object(emulator, "run", side_effect=lambda args, *a: calls.append(args[1:2])), \
                mock.patch.object(emulator.subprocess, "Popen", side_effect=lambda *a, **k: calls.append("launch")):
            machine.start()
        self.assertEqual(calls, [["keygen"], "launch"])


class StaleLock(unittest.TestCase):
    """A lock left by a crash holds a process id that another program may have been given since"""

    def test_another_programs_process_is_not_taken_for_the_emulator(self):
        lock = folder(self) / "hardware-qemu.ini.lock"
        lock.write_text(str(os.getpid()))
        patched(self, emulator.Emulator, "lock", lock)
        machine = emulator.Emulator(instances.Instance(id="box", name="A", slot=0))
        with mock.patch.object(native, "kill_tree") as kill:
            self.assertFalse(machine.locked())
            machine.wait_for_previous_run()
            machine.kill()
        kill.assert_not_called()
        self.assertFalse(lock.exists())

    def test_emulator_programs_are_recognized(self):
        for name in ("qemu-system-x86_64-headless", "qemu-system-x86_64.exe", "emulator64-x86", "emulator.exe"):
            with mock.patch.object(native, "program_name", return_value=name):
                self.assertTrue(native.is_emulator(1), name)
        with mock.patch.object(native, "program_name", return_value="firefox"):
            self.assertFalse(native.is_emulator(1))
        # A process that can't be looked into is left counting, so a running emulator is never started twice
        with mock.patch.object(native, "program_name", return_value=None):
            self.assertTrue(native.is_emulator(1))


class Moving(unittest.TestCase):
    def test_a_failed_move_back_keeps_the_note_of_where_the_files_are(self):
        root = folder(self)
        source, default = root / "drive" / "Androidbox", root / "local" / "Androidbox"
        (source / "data").mkdir(parents=True)
        (source / "data" / "settings.json").write_text("{}")
        default.mkdir(parents=True)
        (default / "location.txt").write_text(str(source))
        for name, value in (("HOME", source), ("DEFAULT_HOME", default), ("LOCATION", default / "location.txt"),
                            ("CLEANUP", default / "cleanup.txt")):
            patched(self, paths, name, value)
        with mock.patch.object(relocate.shutil, "copymode", side_effect=OSError("disk full")):
            self.assertRaises(OSError, relocate.move, root / "local", lambda done, total: None)
        self.assertEqual((default / "location.txt").read_text(), str(source))
        self.assertEqual([child.name for child in default.iterdir()], ["location.txt"])


class Downloads(unittest.TestCase):
    def test_installing_an_image_leaves_a_downloaded_update(self):
        downloads = folder(self) / "downloads"
        update = downloads / "update" / "setup.exe"
        update.parent.mkdir(parents=True)
        update.write_bytes(b"new version")
        patched(self, paths, "DOWNLOADS", downloads)
        installer.install([], lambda *args: None)
        self.assertTrue(update.exists())


class GameData(unittest.TestCase):
    def test_an_xapk_whose_data_does_not_copy_is_not_reported_installed(self):
        bundle = folder(self) / "game.xapk"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("game.apk", "apk")
            archive.writestr("Android/obb/com.game/main.1.com.game.obb", "data")
        machine = emulator.Emulator(instances.Instance(id="box", name="A", slot=0))

        def adb(*args, **options):
            return (1, "adb: error: No space left on device") if args[0] == "push" else (0, "Success")

        with mock.patch.object(machine, "adb", adb):
            ok, reason = machine.install(bundle)
        self.assertFalse(ok)
        self.assertIn("No space left", reason)


class Names(unittest.TestCase):
    def test_a_name_in_any_script_is_written_on_any_windows(self):
        root = folder(self)
        patched(self, paths, "AVD_HOME", root)
        instance = instances.Instance(id="box", name="گوشی 手机 📱", slot=0)
        real_write, real_read = Path.write_text, Path.read_text

        # What Windows does when no encoding is named
        def write(path, text, encoding=None, **options):
            return real_write(path, text, encoding=encoding or "cp1252", **options)

        def read(path, encoding=None, **options):
            return real_read(path, encoding=encoding or "cp1252", **options)

        with mock.patch.object(Path, "write_text", write), mock.patch.object(Path, "read_text", read):
            instances.write_avd(instance)
            instances.write_avd(instance)
        self.assertIn(f"avd.ini.displayname={instance.name}", (instance.folder / "config.ini").read_text("utf-8"))


class ClaudeTools(unittest.TestCase):
    def test_a_connected_phone_is_reached_by_its_own_address(self):
        saved = [{"id": "phone", "name": "Pixel", "slot": 1, "device": "10.0.0.2:5555"},
                 {"id": "box", "name": "Main", "slot": 0, "device": ""}]
        shipped = (claude.TOOL_TEXT.replace("{CONSOLE_PORTS}", "[5580, 5582]").replace("{ADB_SERVER_PORT}", "5137")
                   .replace("{HOME_LINE}", "HOME = Path('.')"))
        plugin = (ROOT / "plugin" / "server" / "androidbox.py").read_text(encoding="utf-8")
        for source in (shipped, plugin):
            source = source.rsplit("\nmain()", 1)[0]
            helper = {"__name__": "helper", "__file__": "helper.py"}
            exec(compile(source, "helper", "exec"), helper)
            helper["running_ports"] = lambda: {}
            helper["read"] = lambda *args: saved
            self.assertEqual([item["serial"] for item in helper["instances"]()], ["10.0.0.2:5555", "emulator-5580"])


def application():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class Pages(unittest.TestCase):
    """A controller says it changed for things a page doesn't show, such as a volume read or a helper lookup.
    Rebuilding the page then stalls the window, and closes a menu open on it"""

    def setUp(self):
        self.app = application()

    def test_the_apps_page_is_only_rebuilt_when_what_it_shows_changed(self):
        from androidbox.ui import pages
        host = mock.Mock(page="library", prefs={"game_list": False})
        page = pages.LibraryPage(host)
        controller = mock.Mock(on=True, apps=["com.example.one"], running=set(),
                               instance=instances.Instance(id="box", name="A", slot=0))
        page.refresh(controller)
        with mock.patch.object(page, "refresh", wraps=page.refresh) as rebuilt:
            page.catch_up(controller)
            rebuilt.assert_not_called()
            controller.running = {"com.example.one"}
            page.catch_up(controller)
            rebuilt.assert_called_once_with(controller)

    def test_the_instances_page_is_only_rebuilt_when_a_card_would_differ(self):
        from androidbox.ui import pages
        phone = mock.Mock(state="on", instance=instances.Instance(id="phone", name="Pixel", slot=0, device="a:1"))
        page = pages.InstancesPage(mock.Mock(controllers={"phone": phone}))
        page.shown = page.cards()
        with mock.patch.object(page, "refresh") as rebuilt:
            page.catch_up()
            rebuilt.assert_not_called()
            phone.state = "booting"
            page.catch_up()
            rebuilt.assert_called_once_with()


def plain_find(frame, width, height, picture, tolerance):
    """The search written the obvious way, one position at a time, to hold the quick one to"""
    pixels, across, down = picture
    depth = vision.depth_of(frame, width, height)
    step = max(1, int(((across * down) / vision.PICTURE_POINTS) ** 0.5))
    points = [(dx, dy) for dy in range(step // 2, down, step) for dx in range(step // 2, across, step)]
    total = 255 * 3 * len(points)

    def cost(x, y):
        return sum(abs(frame[((y + dy) * width + x + dx) * depth + channel] - pixels[(dy * across + dx) * 3 + channel])
                   for dx, dy in points for channel in range(3))

    best, found = min(1.0, tolerance + vision.COARSE_SLACK) * total, None
    for y in range(0, height - down + 1, 2):
        for x in range(0, width - across + 1, 2):
            if cost(x, y) <= best:
                best, found = cost(x, y), (x, y)
    if not found:
        return None
    for y in range(max(0, found[1] - 1), min(height - down, found[1] + 1) + 1):
        for x in range(max(0, found[0] - 1), min(width - across, found[0] + 1) + 1):
            if cost(x, y) <= best:
                best, found = cost(x, y), (x, y)
    return (found[0], found[1], best / total) if best / total <= tolerance else None


class FindingAPicture(unittest.TestCase):
    def test_it_finds_what_the_plain_search_finds(self):
        choose = random.Random(7)
        for case in range(60):
            width, height, depth = choose.randint(20, 61), choose.randint(20, 61), choose.choice((3, 4))
            # Few colours in some frames, so that many positions score the same
            colours = (0, 255) if case % 3 == 0 else range(256)
            frame = bytes(choose.choice(colours) for _ in range(width * height * depth))
            across, down = choose.randint(1, width), choose.randint(1, height)
            left, top = choose.choice((0, width - across)), choose.randint(0, height - down)
            picture = vision.crop(frame, width, height,
                                  (left / width, top / height, across / width, down / height))
            if case % 4 == 0:
                picture = (bytes(choose.randrange(256) for _ in picture[0]), *picture[1:])
            tolerance = choose.choice((0.0, 0.08, 0.3, 1.0))
            self.assertEqual(vision.find(frame, width, height, picture, tolerance),
                             plain_find(frame, width, height, picture, tolerance), case)


class RemotePictures(unittest.TestCase):
    def setUp(self):
        application()
        from androidbox.ui import remote as play
        self.play = play
        self.feed = play.Feed(mock.Mock())
        self.sent = []
        self.feed.frames.publish = lambda jpeg, rotation: self.sent.append(jpeg)
        patched(self, play, "encode", lambda data, *rest: data)

    def test_thirty_a_second_are_sent_from_a_sixty_frame_screen(self):
        now = [100.0]
        with mock.patch.object(self.play.time, "monotonic", lambda: now[0]), \
                mock.patch.object(self.play.threading, "Timer"):
            for number in range(120):
                # Never quite on time, as frames from a phone aren't
                now[0] = 100 + number / 60 + (0.001 if number % 2 else -0.001)
                self.feed.receive(number, 1, 1, 0, 3)
        self.assertGreaterEqual(len(self.sent), 59)
        self.assertLessEqual(len(self.sent), 61)

    def test_the_last_picture_is_sent_even_if_it_came_too_soon(self):
        arrived = threading.Event()
        self.feed.frames.publish = lambda jpeg, rotation: (self.sent.append(jpeg),
                                                           len(self.sent) == 2 and arrived.set())
        self.feed.receive("first", 1, 1, 0, 3)
        self.feed.receive("last", 1, 1, 0, 3)
        self.assertTrue(arrived.wait(2))
        self.assertEqual(self.sent, ["first", "last"])

    def test_remote_play_does_not_wait_on_the_network_to_answer(self):
        from androidbox import remote as server
        self.assertTrue(server.Handler.disable_nagle_algorithm)


class LongLists(unittest.TestCase):
    def setUp(self):
        self.app = application()
        from androidbox.ui import pages
        self.pages = pages
        host = mock.Mock(page="library", prefs={"game_list": False})
        self.page = pages.LibraryPage(host)
        self.addCleanup(self.page.deleteLater)
        self.apps = [f"com.example.app{number:03}" for number in range(60)]
        self.controller = mock.Mock(on=True, apps=self.apps, running=set(),
                                    instance=instances.Instance(id="box", name="A", slot=0))

    def test_the_apps_arrive_in_turns_and_all_of_them_arrive(self):
        self.page.refresh(self.controller)
        self.assertEqual(len(self.page.lines), self.pages.FIRST_ROWS)
        for _ in range(20):
            self.app.processEvents()
        self.assertEqual(len(self.page.lines), 60)

    def test_coming_back_keeps_the_page_until_something_on_it_changed(self):
        self.page.visit(self.controller)
        with mock.patch.object(self.page, "refresh", wraps=self.page.refresh) as rebuilt:
            self.page.visit(self.controller)
            rebuilt.assert_not_called()
            self.page.host.prefs = {"game_list": False, "theme": "other"}
            self.page.visit(self.controller)
            rebuilt.assert_called_once()

    def test_a_build_replaced_half_way_adds_nothing_more(self):
        self.page.refresh(self.controller)
        self.controller.apps = self.apps[:3]
        self.page.refresh(self.controller)
        for _ in range(20):
            self.app.processEvents()
        self.assertEqual(len(self.page.lines), 3)


class PoppedOut(unittest.TestCase):
    def test_its_side_panel_and_diagnostics_buttons_reach_the_window(self):
        application()
        from androidbox.ui.popout import PopoutWindow
        main, controller = mock.Mock(), mock.Mock()
        popout = PopoutWindow.__new__(PopoutWindow)
        popout.main = main
        with mock.patch.object(popout, "refresh_tools", create=True):
            for name, arguments in (("save_snapshot", ()), ("load_snapshot", ("s",)), ("delete_snapshot", ("s",)),
                                    ("set_time", ("start_at", "08:00")), ("collect_diagnostics", ())):
                getattr(popout, name)(controller, *arguments)
                getattr(main, name).assert_called_once_with(controller, *arguments)
            popout.set_automation(controller, keep_running="x")
        main.set_automation.assert_called_once_with(controller, keep_running="x")


class Recording(unittest.TestCase):
    def test_frames_close_together_do_not_lose_the_recording(self):
        file = folder(self) / "clip.mp4"
        recorder = mirror.StreamRecorder(file)
        # Frames a shade over 1/30 s apart, as a 60 fps phone's arrive: two of these round to the same tick
        now = [0.0]
        with mock.patch.object(mirror.time, "monotonic", lambda: now[0]):
            for moment in (0.0, 0.0501, 0.0835, 0.12, 0.16):
                now[0] = 100 + moment
                recorder.add(mirror.av.VideoFrame(64, 32, "yuv420p"))
        self.assertTrue(recorder.finish())
        self.assertEqual(recorder.written, 5)

    def test_a_stream_restart_keeps_the_recording_going(self):
        from androidbox.ui import controller
        application()
        recorder = object()
        old, new = mock.Mock(recorder=recorder), mock.Mock(recorder=None)
        machine = mock.Mock(bridge=old, instance=mock.Mock(real=True))
        machine.attach.side_effect = lambda *args: setattr(machine, "bridge", new)
        machine.detach.side_effect = lambda: self.assertIsNone(old.recorder)
        controller.Controller.remirror(machine)
        self.assertIs(new.recorder, recorder)

    def test_a_separate_screens_recording_is_saved_once_the_screen_has_gone(self):
        root = folder(self)
        patched(self, paths, "DATA", root)
        phone = mirror.RealPhone(instances.Instance(id="phone", name="Pixel", slot=0, device="ABC"))
        screen = mock.Mock(recorder=None)
        screen.start_recording.side_effect = lambda file: setattr(screen, "recorder", mock.Mock())
        with mock.patch.dict(mirror.SCREENS, {"ABC": screen}):
            phone.start_recording()
        screen.start_recording.assert_called_once()
        phone.stream_recorder.finish()
        phone.recording.write_bytes(b"video")
        with mock.patch.object(phone.stream_recorder, "finish", return_value=True), \
                mock.patch.object(phone, "pull") as pull:
            self.assertTrue(phone.stop_recording(root / "saved.mp4"))
        pull.assert_not_called()
        self.assertTrue((root / "saved.mp4").exists())

    def test_turning_off_waits_for_the_recording_to_be_saved(self):
        from androidbox.ui import controller
        application()
        machine = mock.Mock(launching=False, stopping=False, state="on", recording_video=True, epoch=0)
        order = []
        machine.stop_video.side_effect = lambda then: order.append("saving") or order.append(then)
        with mock.patch.object(controller, "background", lambda work, *rest: order.append("stopping")):
            controller.Controller.stop(machine)
            self.assertEqual(order[0], "saving")
            self.assertNotIn("stopping", order)
            order[1]()
        self.assertEqual(order[-1], "stopping")


class Thumbnail(unittest.TestCase):
    def test_a_phones_thumbnail_keeps_its_shape(self):
        application()
        from PySide6.QtGui import QImage
        bridge = mirror.PhoneBridge.__new__(mirror.PhoneBridge)
        bridge.latest = mirror.av.VideoFrame(862, 1920, "yuv420p")
        image = QImage()
        self.assertTrue(image.loadFromData(bridge.thumbnail(132, 294)))
        self.assertEqual((image.width(), image.height()), (132, 294))


class Macros(unittest.TestCase):
    def test_the_macro_that_was_replaced_does_not_forget_the_new_one(self):
        from androidbox.ui import controller
        application()
        machine = mock.Mock(player=None, playing=None, play_number=0,
                            instance=instances.Instance(id="box", name="A", slot=0))
        finished = []

        def player(bridge, macro, loops, on_done, on_note):
            finished.append(on_done)
            return macro["name"]

        with mock.patch.object(controller.macros, "Player", player), \
                mock.patch.object(controller, "on_main_thread", lambda callback: callback()):
            machine.macro_done = lambda number: controller.Controller.macro_done(machine, number)
            controller.Controller.play_macro(machine, {"name": "first"})
            controller.Controller.play_macro(machine, {"name": "second"})
            finished[0]()
            self.assertEqual((machine.player, machine.playing), ("second", "second"))
            finished[1]()
        self.assertEqual((machine.player, machine.playing), (None, None))

    def test_stopping_mid_touch_lifts_the_finger_and_the_key(self):
        down = pb.InputEvent(touch_event=pb.TouchEvent(touches=[pb.Touch(x=5, y=6, identifier=3, pressure=1)]))
        key = pb.InputEvent(key_event=pb.KeyboardEvent(key="w", eventType=pb.KeyboardEvent.keydown))
        sent, played = [], threading.Event()

        def replay(payload):
            event = pb.InputEvent()
            event.ParseFromString(payload)
            sent.append(event)
            if len(sent) == 2:
                played.set()

        done = threading.Event()
        events = [[0.0, base64.b64encode(down.SerializeToString()).decode()],
                  [0.0, base64.b64encode(key.SerializeToString()).decode()],
                  [30.0, base64.b64encode(down.SerializeToString()).decode()]]
        player = macros.Player(mock.Mock(replay=replay), {"events": events}, on_done=done.set)
        self.assertTrue(played.wait(5))
        player.stop()
        self.assertTrue(done.wait(5))
        lifted = sent[2].touch_event.touches[0]
        self.assertEqual((lifted.identifier, lifted.pressure), (3, 0))
        self.assertEqual((sent[3].key_event.key, sent[3].key_event.eventType), ("w", pb.KeyboardEvent.keyup))


class HeldControls(unittest.TestCase):
    def test_releases_are_sent_before_the_view_lets_go_of_the_phone(self):
        from androidbox.ui.phone import PhoneView
        application()
        for leave in (lambda view: PhoneView.show_controller(view, None), PhoneView.hideEvent):
            view = mock.Mock(controller=None)
            order = []
            view.release_input.side_effect = lambda: order.append("release")
            view.stop_stream.side_effect = lambda: order.append("let go")
            leave(view) if leave is not PhoneView.hideEvent else leave(view, None)
            self.assertEqual(order, ["release", "let go"])

    def test_a_game_change_lifts_what_was_held(self):
        from androidbox.ui.phone import PhoneView
        application()
        view = mock.Mock(controller=None)
        view.engine.release_all.return_value = ["touch up"]
        PhoneView.load_controls(view)
        view.send_touches.assert_called_once_with(["touch up"])


class SidebarLinks(unittest.TestCase):
    def test_the_sidebar_leads_to_the_developers_work_and_paypal(self):
        from PySide6.QtWidgets import QApplication, QPushButton
        from androidbox.ui import window

        app = QApplication.instance() or QApplication([])
        host = mock.MagicMock()
        host.prefs = {"game_list": True}
        sidebar = window.MainWindow.build_sidebar(host)
        buttons = {button.text(): button for button in sidebar.findChildren(QPushButton)}
        opened = []
        with mock.patch.object(window.QDesktopServices, "openUrl", lambda url: opened.append(url.toString())):
            buttons["作者的其他作品"].click()
            buttons["感谢作者"].click()
        self.assertEqual(opened, ["https://wolklaw.dev", "https://paypal.me/Wolklaw"])
        self.assertIsNotNone(app)


if __name__ == "__main__":
    unittest.main()
