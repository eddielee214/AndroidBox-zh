import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from androidbox import emulator, installer, instances, paths


def temporary():
    return Path(tempfile.mkdtemp())


class ImageCheck(unittest.TestCase):
    def setUp(self):
        self.sdk = temporary()
        patcher = mock.patch.object(paths, "SDK", self.sdk)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.folder = self.sdk / installer.image_dir("36")

    def test_an_empty_folder_isnt_an_installed_image(self):
        self.folder.mkdir(parents=True)
        self.assertFalse(installer.image_installed("36"))
        self.assertEqual(installer.missing_image_files("36"), list(installer.IMAGE_FILES))

    def test_a_folder_with_the_image_files_is(self):
        self.folder.mkdir(parents=True)
        for name in installer.IMAGE_FILES:
            (self.folder / name).write_bytes(b"x")
        self.assertTrue(installer.image_installed("36"))
        (self.folder / "system.img").unlink()
        self.assertFalse(installer.image_installed("36"))
        self.assertEqual(installer.missing_image_files("36"), ["system.img"])

    def test_an_image_with_files_missing_is_downloaded_again(self):
        self.folder.mkdir(parents=True)
        (self.folder / "source.properties").write_bytes(b"x")
        image = installer.Package("Android 16", "", 1, "", "", installer.image_dir("36"))
        tools = installer.Package("adb", "", 1, "", "", Path("platform-tools"))
        (self.sdk / "platform-tools").mkdir()
        self.assertFalse(image.installed)
        self.assertTrue(tools.installed)


class Download(unittest.TestCase):
    def setUp(self):
        home = temporary()
        for name, value in (("DOWNLOADS", home / "downloads"), ("LOGS", home / "logs"),
                            ("DOWNLOAD_LOG", home / "logs" / "downloads.log")):
            patcher = mock.patch.object(paths, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        paths.DOWNLOADS.mkdir(parents=True)
        self.data = b"system image"
        self.package = installer.Package("Android 16", installer.REPOSITORY + "sys-img/x/image.zip", len(self.data),
                                         hashlib.sha1(self.data).hexdigest(), "", Path("x"))

    def test_a_good_archive_left_from_before_is_reused(self):
        (paths.DOWNLOADS / "image.zip").write_bytes(self.data)
        with mock.patch.object(installer, "fetch") as fetch:
            self.assertEqual(installer.download(self.package, lambda *progress: None), paths.DOWNLOADS / "image.zip")
        fetch.assert_not_called()

    def test_a_damaged_archive_left_from_before_is_downloaded_again(self):
        (paths.DOWNLOADS / "image.zip").write_bytes(b"something else")

        def fetch(address, partial, have, package, progress):
            partial.write_bytes(self.data)
            return len(self.data)

        with mock.patch.object(installer, "fetch", side_effect=fetch) as fetched:
            final = installer.download(self.package, lambda *progress: None)
        fetched.assert_called_once()
        self.assertEqual(final.read_bytes(), self.data)
        self.assertIn("doesn't match the checksum", paths.DOWNLOAD_LOG.read_text())

    def test_the_log_says_where_each_file_came_from_without_a_login(self):
        def fetch(address, partial, have, package, progress):
            if "dl.google.com" in address:
                raise OSError("blocked")
            partial.write_bytes(self.data)
            return len(self.data)

        with mock.patch.object(installer, "MIRRORS", ["https://user:secret@mirror.example/sdk/"]), \
                mock.patch.object(installer, "fetch", side_effect=fetch):
            installer.download(self.package, lambda *progress: None)
        log = paths.DOWNLOAD_LOG.read_text()
        self.assertIn("dl.google.com", log)
        self.assertIn("from https://mirror.example/sdk/sys-img/x/image.zip", log)
        self.assertIn("checksum matches Google's", log)
        self.assertNotIn("secret", log)

    def test_the_log_stays_small(self):
        paths.LOGS.mkdir(parents=True)
        paths.DOWNLOAD_LOG.write_text("old line\n" * (installer.DOWNLOAD_LOG_LIMIT // 8))
        installer.note("new line")
        text = paths.DOWNLOAD_LOG.read_text()
        self.assertLess(len(text), installer.DOWNLOAD_LOG_LIMIT)
        self.assertTrue(text.startswith("old line\n"))
        self.assertTrue(text.rstrip().endswith("new line"))


class ColdBoot(unittest.TestCase):
    def emulator(self, api="36", quick=False, started=None):
        instance = SimpleNamespace(api=api)
        machine = emulator.Emulator(instance)
        machine.quick_boot = quick
        machine.started = time.monotonic() - started if started is not None else 0.0
        return machine

    def test_a_full_start_that_runs_too_long_is_hung(self):
        self.assertFalse(self.emulator(started=60).hung())
        self.assertTrue(self.emulator(started=emulator.COLD_BOOT_LIMIT + 1).hung())

    def test_the_arm_image_gets_longer(self):
        self.assertFalse(self.emulator(installer.LEGACY_API, started=emulator.COLD_BOOT_LIMIT + 1).hung())
        self.assertTrue(self.emulator(installer.LEGACY_API, started=emulator.LEGACY_COLD_BOOT_LIMIT + 1).hung())

    def test_quick_boot_and_unknown_starts_are_left_to_other_checks(self):
        self.assertFalse(self.emulator(quick=True, started=emulator.COLD_BOOT_LIMIT + 1).hung())
        self.assertFalse(self.emulator().hung())

    def test_a_hung_start_is_stopped_and_shown_as_failed(self):
        from androidbox.ui import controller as ui
        instance = instances.Instance(id="a", name="Phone", slot=0)
        with mock.patch.object(ui.Controller, "stop", lambda self, then=None: then and then()):
            control = ui.Controller(instance, [instance])
            notes = []
            control.notify.connect(lambda text, kind: notes.append(kind))
            control.phase = "booting"
            control.apply("hung", None, None, None, False, control.epoch)
        self.assertEqual(control.state, "crashed")
        self.assertTrue(control.boot_failed)
        self.assertEqual(notes, ["bad"])


class QuickBoot(unittest.TestCase):
    def launch(self, quick_boot=True, fresh=False, saved=True):
        home = temporary()
        instance = instances.Instance(id="a", name="Phone", slot=0, storage_path=str(home), quick_boot=quick_boot)
        state = instance.folder / "snapshots" / "default_boot"
        if saved:
            state.mkdir(parents=True)
        machine = emulator.Emulator(instance)
        with mock.patch.object(paths, "LOGS", home / "logs"), \
                mock.patch.object(instances, "write_avd", return_value=False), \
                mock.patch.object(installer, "emulator_exe", return_value=Path("emulator")), \
                mock.patch.object(installer, "needs_legacy_emulator", return_value=False), \
                mock.patch.object(emulator.Emulator, "wait_for_previous_run"), \
                mock.patch.object(emulator.Path, "home", return_value=home), \
                mock.patch.object(emulator, "run"), \
                mock.patch.object(emulator.subprocess, "Popen") as popen:
            machine.start(fresh=fresh)
        return popen.call_args.args[0], machine, state

    def test_on_by_default_it_resumes_the_saved_state(self):
        args, machine, state = self.launch()
        self.assertNotIn("-no-snapshot", args)
        self.assertNotIn("-no-snapshot-load", args)
        self.assertTrue(machine.quick_boot)
        self.assertTrue(state.exists())

    def test_off_does_a_full_boot_and_saves_nothing_on_close(self):
        args, machine, state = self.launch(quick_boot=False)
        self.assertIn("-no-snapshot", args)
        self.assertFalse(machine.quick_boot)
        # A stale state would put Android back in time if Quick Boot were turned on again
        self.assertFalse(state.exists())

    def test_a_fresh_start_skips_the_saved_state_but_keeps_saving(self):
        args, machine, _ = self.launch(fresh=True)
        self.assertIn("-no-snapshot-load", args)
        self.assertNotIn("-no-snapshot", args)
        self.assertFalse(machine.quick_boot)

    def test_older_settings_files_keep_quick_boot_on(self):
        self.assertTrue(instances.from_dict({"id": "a", "name": "Phone", "slot": 0}).quick_boot)

    def test_restart_is_a_full_boot(self):
        from androidbox.ui import controller as ui
        instance = instances.Instance(id="a", name="Phone", slot=0)
        control = ui.Controller(instance, [instance])
        with mock.patch.object(ui.Controller, "stop", lambda self, then=None: then and then()), \
                mock.patch.object(ui.Controller, "start") as start:
            control.restart()
        start.assert_called_once_with(fresh=True)


class StartOffTheWindowThread(unittest.TestCase):
    def wait(self, app, condition):
        deadline = time.monotonic() + 5
        while not condition() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)

    def test_a_stop_asked_for_while_starting_runs_after_the_start(self):
        import os
        import threading
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from androidbox.ui import controller as ui
        app = QApplication.instance() or QApplication([])
        instance = instances.Instance(id="a", name="Phone", slot=0)
        control = ui.Controller(instance, [instance])
        control.timer.stop()
        release, order = threading.Event(), []

        def slow_start(wipe, fresh):
            release.wait(5)
            order.append("started")

        with mock.patch.object(installer, "runnable", return_value=True), \
                mock.patch.object(control.emulator, "start", slow_start), \
                mock.patch.object(control.emulator, "stop", lambda: order.append("stopped")):
            control.start()
            # The window isn't held up, and shows it starting straight away
            self.assertEqual(control.state, "booting")
            control.stop(then=lambda: order.append("then"))
            self.assertEqual(order, [])
            release.set()
            self.wait(app, lambda: "then" in order)
        self.assertEqual(order, ["started", "stopped", "then"])
        self.assertEqual(control.state, "off")

    def test_a_start_that_fails_goes_back_to_off_and_reports_it(self):
        import os
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from androidbox.ui import controller as ui, tasks
        app = QApplication.instance() or QApplication([])
        instance = instances.Instance(id="a", name="Phone", slot=0)
        control = ui.Controller(instance, [instance])
        control.timer.stop()
        reports = []

        def broken(wipe, fresh):
            raise OSError("no emulator here")

        with mock.patch.object(installer, "runnable", return_value=True), \
                mock.patch.object(control.emulator, "start", broken), \
                mock.patch.object(tasks.relay, "on_error", reports.append):
            control.start()
            self.wait(app, lambda: reports)
        self.assertEqual(control.state, "off")
        self.assertFalse(control.launching)
        self.assertIn("no emulator here", reports[0])


if __name__ == "__main__":
    unittest.main()
