import os
import re
import time
import traceback
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QStandardPaths, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QPixmap

from .. import emulator, helper, installer, instances, macros, mirror, native, paths, profiles, system
from . import tasks
from .tasks import background, on_main_thread

RECORDING_LIMIT = 180


def media_folder(kind):
    location = QStandardPaths.StandardLocation.PicturesLocation if kind == "image" \
        else QStandardPaths.StandardLocation.MoviesLocation
    folder = Path(QStandardPaths.writableLocation(location)) / "Androidbox"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def saved_in(path):
    """Where a saved picture or recording is, as the user would say it: Pictures/Androidbox/name.png"""
    parts = Path(path).parts
    return os.sep.join(parts[-3:] if Path(path).suffix else parts[-2:])


def file_stamp(name):
    return f"{re.sub(r'[^A-Za-z0-9 _-]', '', name) or 'Android'} {datetime.now():%Y-%m-%d %H-%M-%S}"


def volume_text(state):
    if not state or state["level"] is None:
        return "音量未知"
    level = f"{state['level']}/{state['max']}" if state["max"] else str(state["level"])
    return f"音量 {level} 已静音" if state["muted"] else f"音量 {level}"


def plural(count, word):
    return f"{count} {word}"


class Controller(QObject):
    changed = Signal()
    attached = Signal()
    app_changed = Signal()
    macros_changed = Signal()
    image_missing = Signal()
    notify = Signal(str, str)
    android_notification = Signal(object)
    # Set by the window while it is hidden in the tray, for every controller at once
    relaxed = False

    def __init__(self, instance, all_instances):
        super().__init__()
        self.instance = instance
        self.all_instances = all_instances
        self.emulator = mirror.RealPhone(instance) if instance.real else emulator.Emulator(instance)
        self.bridge = None
        self.reattached = 0.0
        self.phone_failure = None
        self.token = None
        self.phase = "off"
        # Set when a start never finished and was stopped, so the page says so until the next start
        self.boot_failed = False
        self.stopping = False
        # Set while the emulator process is being started on a thread; checks wait, and a stop waits for it
        self.launching = False
        self.after_launch = []
        self.epoch = 0
        self.checking = False
        self.ticks = 0
        self.pending = []
        self.package = None
        self.video = None
        self.video_part = 0
        self.video_stamp = ""
        self.player = None
        self.playing = None
        # Which run of a macro is the current one
        self.play_number = 0
        self.last_clip = None
        self.skip_clip = True
        self.apps = None
        self.running = set()
        self.pending_launch = None
        self.applied_fps = None
        self.usage = None
        self.sample = None
        self.ready_at = 0.0
        self.thumb = None
        self.thumbing = False
        self.relaunched = 0.0
        self.volume = None
        # Whether the Androidbox helper is on this instance: None until it has been looked up
        self.helper_installed = None
        self.tail = None
        self.typing = []
        self.typing_busy = False
        self.timer = QTimer(self, interval=1500, timeout=self.poll)
        self.timer.start()
        self.video_timer = QTimer(self, singleShot=True, timeout=self.video_finished)
        self.poll()

    @property
    def state(self):
        return "stopping" if self.stopping else self.phase

    @property
    def on(self):
        return self.state == "on" and self.bridge is not None

    @property
    def recording_video(self):
        return bool(self.video or self.video_part)

    @property
    def recording_macro(self):
        return self.bridge is not None and self.bridge.recording is not None

    def save(self):
        instances.save(self.all_instances)

    def nudge(self):
        # The next check looks at the foreground app, so a window brought back doesn't show a stale game
        self.ticks = 1

    def poll(self):
        if self.checking or self.launching:
            return
        self.checking = True
        self.ticks += 1
        epoch = self.epoch
        # Hidden in the tray nobody is looking, and the foreground check costs a whole adb process
        wants_package = self.ticks % (10 if Controller.relaxed else 2) == 0
        background(lambda: self.check(wants_package), lambda result: self.apply(*result, epoch))

    def check(self, wants_package):
        try:
            if self.emulator.running():
                if self.phase == "on" or self.emulator.booted():
                    phase = "on"
                else:
                    phase = "stuck" if self.emulator.stuck() else "hung" if self.emulator.hung() else "booting"
            else:
                phase = "crashed" if self.boot_failed or self.emulator.crashed() else "off"
            package = self.package
            if phase == "on" and wants_package:
                package = self.emulator.foreground_app() or package
            # Once attached the token only changes with a restart, which shows up as the emulator going away
            looking = phase == "booting" or (phase == "on" and (not self.token or self.ticks % 4 == 0))
            token = self.emulator.grpc_token() if looking else None
            # Only a game that has been asked for is looked for, every few checks, once Android has had time to
            # open it by itself
            keep = self.instance.keep_running
            missing = phase == "on" and bool(keep) and self.ticks % 4 == 0 and time.monotonic() - self.ready_at > 90 \
                and not self.emulator.app_running(keep)
            return phase, package, token, self.emulator.usage() if phase == "on" else None, missing
        except (OSError, IndexError, ValueError):
            # An odd reply from an older Android is skipped; one bad check mustn't raise a dialog every tick
            return self.phase, self.package, None, None, False
        finally:
            self.checking = False

    def measure(self, sample):
        # Processor use as a share of the whole PC, like Task Manager's, from the emulator's time between two checks
        previous, self.sample = self.sample, sample
        if not sample:
            self.usage = None
        elif previous:
            busy = (sample[1] - previous[1]) / max(sample[0] - previous[0], 0.001) / system.host_cores()
            self.usage = (max(0.0, min(100.0, busy * 100)), sample[2] / (1 << 30))

    def apply(self, phase, package, token, sample, missing, epoch):
        if epoch != self.epoch or self.stopping:
            return
        if getattr(self.emulator, "moved", False):
            self.emulator.moved = False
            self.save()
        self.measure(sample)
        if phase == "stuck":
            self.notify.emit(f"{self.instance.name} 快速启动卡住了 正在完整重启", "text")
            self.stop(then=lambda: self.start(fresh=True))
            return
        if phase == "hung":
            self.notify.emit(f"{self.instance.name} Android 没能完成启动 所以已将其停止", "bad")
            self.stop(then=self.give_up_boot)
            return
        ready = phase == "on" and self.phase != "on"
        moved = phase != self.phase
        self.phase = phase
        if token and token != self.token:
            self.detach()
            self.attach(token)
            moved = True
        if phase in ("off", "crashed") and self.bridge:
            self.detach()
            moved = True
        if phase == "on" and self.instance.real and self.bridge and self.bridge.ended:
            moved = self.phone_stream_ended() or moved
        if package != self.package:
            self.package = package
            self.app_changed.emit()
            self.refresh_frame_rate()
        if moved:
            self.changed.emit()
        self.sync_notifications()
        if ready:
            self.ready()
        elif missing:
            self.relaunch()
        if phase == "on":
            if self.ticks % 6 == 0 and not Controller.relaxed:
                self.refresh_thumb()
        elif self.thumb:
            self.thumb = None

    def refresh_thumb(self):
        # A small picture of the screen about every ten seconds, for the instance cards
        bridge = self.bridge
        if not bridge or self.thumbing:
            return
        self.thumbing = True
        width = 132
        height = round(width * self.instance.height / self.instance.width)

        def fetched(png):
            self.thumbing = False
            picture = QPixmap()
            if picture.loadFromData(png):
                self.thumb = picture

        background(lambda: bridge.thumbnail(width, height), fetched, lambda _: setattr(self, "thumbing", False))

    def relaunch(self):
        # Opens a closed or crashed game again, at most every half minute so a game that dies on start can't
        # keep the instance busy
        now = time.monotonic()
        if now - self.relaunched < 30:
            return
        self.relaunched = now
        package = self.instance.keep_running
        self.notify.emit(f"{self.instance.name} {package} 已停止 正在重新打开", "text")
        background(lambda: self.emulator.launch(package))

    def phone_stream_ended(self):
        # The stream from a real phone stops when its screen locks adb out or scrcpy's server quits. Starting it
        # again is cheap, but not every check, in case it keeps failing
        failure = self.bridge.failure
        now = time.monotonic()
        if now - self.reattached < 10:
            return False
        self.reattached = now
        # The same reason every ten seconds says nothing new
        if failure and failure != self.phone_failure:
            self.notify.emit(f"{self.instance.name}: {failure}", "bad")
        self.phone_failure = failure
        self.remirror(self.package)
        return True

    def remirror(self, bring=None):
        """Starts a real phone's stream again, moving bring onto its separate screen if it uses one. Ending the old
        stream sent that app back to the phone's own screen"""
        token = self.token
        # A separate screen's recording takes its frames from the bridge: hand it to the next one
        recorder = None
        if self.instance.real and self.bridge:
            recorder, self.bridge.recorder = self.bridge.recorder, None
        self.detach()
        self.attach(token, bring)
        if recorder:
            self.bridge.recorder = recorder

    def attach(self, token, bring=None):
        self.token = token
        if self.instance.real:
            bring = bring or self.instance.keep_running or None
            self.bridge = mirror.PhoneBridge(self.instance, log=paths.LOGS / f"{self.instance.id}-mirror.log",
                                             bring=bring)
            self.bridge.on_volume = lambda level: on_main_thread(lambda: self.pc_volume_changed(level))
        else:
            # gRPC takes a while to load, and isn't needed until an emulator is up
            from ..bridge import Bridge
            self.bridge = Bridge(self.instance.grpc_port, token,
                                 frames=paths.FRAMES / f"androidbox-{self.instance.id}.frame")
        self.skip_clip = True
        self.bridge.watch_clipboard(lambda text: on_main_thread(lambda: self.clip_from_android(text)))
        QGuiApplication.clipboard().dataChanged.connect(self.clip_from_windows)
        self.attached.emit()

    def detach(self):
        self.token = None
        self.stop_tail()
        if not self.bridge:
            return
        QGuiApplication.clipboard().dataChanged.disconnect(self.clip_from_windows)
        self.stop_macro()
        self.bridge.close()
        self.bridge = None
        self.apps = None
        self.attached.emit()

    def ready(self):
        self.ready_at = time.monotonic()
        self.applied_fps = None
        self.refresh_frame_rate()
        if self.instance.api == installer.LEGACY_API and not self.instance.real:
            # Giving the guest gamepad buttons restarts Android's input, so everything else waits for it
            background(self.emulator.map_gamepad, lambda _: self.finish_ready(), lambda _: self.finish_ready())
        else:
            self.finish_ready()

    def finish_ready(self):
        if not self.on:
            return
        background(self.emulator.keep_awake)
        if self.instance.block_ads:
            background(lambda: self.emulator.block_ads(True))
        if self.instance.eco:
            background(lambda: self.emulator.set_priority(True))
        if self.instance.cpu_limit and not self.instance.real:
            background(lambda: self.emulator.set_cpu_limit(self.instance.cpu_limit))
        if self.instance.network:
            background(lambda: self.emulator.set_network(self.instance.network))
        if self.instance.muted:
            background(lambda: self.apply_mute(True), lambda _: self.refresh_volume())
        else:
            self.refresh_volume()
        self.look_up_helper()
        files, self.pending = self.pending, []
        if files:
            self.open_files(files)
        if self.pending_launch:
            package, self.pending_launch = self.pending_launch, None
            # The launcher needs a moment after Android reports it has booted
            QTimer.singleShot(3000, lambda: self.on and background(lambda: self.emulator.launch(package)))

    def look_up_helper(self):
        if not helper.supported(self.instance.api):
            self.helper_installed = False
            return
        def found(installed):
            self.helper_installed = installed
            if installed and self.instance.helper_notifications:
                background(self.emulator.grant_helper_notifications)
            self.changed.emit()
        background(self.emulator.helper_installed, found)

    def sync_notifications(self):
        """Follows Android's notifications while the instance is on and the option is on, and starts the
        follower again if it died (adb dropping, the phone being unplugged)"""
        wanted = self.on and self.instance.helper_notifications and helper.supported(self.instance.api)
        if wanted and not (self.tail and self.tail.alive):
            self.stop_tail()
            try:
                self.tail = self.emulator.notification_tail(
                    lambda found: on_main_thread(lambda: self.android_notification.emit(found)))
                self.tail.start()
            except OSError:
                self.tail = None
        elif not wanted:
            self.stop_tail()

    def stop_tail(self):
        if self.tail:
            self.tail.stop()
            self.tail = None

    def set_helper_notifications(self, enabled, then):
        """then(ok, message) says whether the option took, so the switch can be put back if it didn't"""
        if not enabled or not self.on:
            self.instance.helper_notifications = enabled
            self.save()
            self.sync_notifications()
            then(True, "")
            return

        def granted(result):
            ok, message = result
            self.instance.helper_notifications = ok
            self.save()
            self.sync_notifications()
            then(ok, message)
        background(self.emulator.grant_helper_notifications, granted, lambda error: then(False, str(error)))

    def install_helper(self, then):
        def done(result):
            self.helper_installed = result[0] or self.helper_installed
            self.changed.emit()
            then(*result)
        background(self.emulator.install_helper, done, lambda error: then(False, str(error)))

    def remove_helper(self, then):
        def done(removed):
            self.helper_installed = False if removed else self.helper_installed
            self.instance.helper_notifications = self.instance.helper_notifications and not removed
            self.save()
            self.sync_notifications()
            self.changed.emit()
            then(removed)
        background(lambda: self.emulator.remove_helper(), done, lambda error: then(False))

    def can_type_unicode(self):
        return self.on and bool(self.helper_installed)

    def type_unicode(self, text):
        """Text typed one piece after another goes in order, and what comes in while one is going is joined into
        the next, since each switches the phone's keyboard and back"""
        self.typing.append(text)
        if not self.typing_busy:
            self.type_next()

    def type_next(self):
        text, self.typing = "".join(self.typing), []
        if not text:
            return
        self.typing_busy = True

        def finished(result=(True, "")):
            self.typing_busy = False
            if not result[0]:
                self.notify.emit(result[1], "bad")
            if self.typing:
                self.type_next()
        background(lambda: self.emulator.type_unicode(text), finished, lambda error: finished((False, str(error))))

    def refresh_frame_rate(self):
        # A game can have its own frame rate, which applies while it is in front
        own = profiles.game(self.package).get("fps") if self.package else None
        fps = own or self.instance.fps
        if self.state == "on" and fps != self.applied_fps:
            self.applied_fps = fps
            background(lambda: self.emulator.set_frame_rate(fps))

    def launch(self, package):
        if self.on:
            background(lambda: self.emulator.launch(package))
            return
        self.pending_launch = package
        if self.state in ("off", "crashed"):
            self.start()

    def start(self, wipe=False, fresh=False):
        if self.state not in ("off", "crashed"):
            return
        if not self.instance.real and not installer.runnable(self.instance.api):
            self.image_missing.emit()
            return
        self.epoch += 1
        self.boot_failed = False
        if self.instance.wipe_next:
            wipe = True
            self.instance.wipe_next = False
            self.save()
        before = self.phase
        self.phase = "booting"
        self.launching = True
        self.changed.emit()

        def launched(_=None):
            self.launching = False
            waiting, self.after_launch = self.after_launch, []
            for callback in waiting:
                callback()

        def failed(error):
            self.phase = before
            self.changed.emit()
            launched()
            tasks.relay.on_error("".join(traceback.format_exception(error)))

        # Starting can wait seconds for the last run to let go, and Android 4.1 makes its SD card the first time,
        # so it runs off the window's thread
        background(lambda: self.emulator.start(wipe, fresh), launched, failed)

    def give_up_boot(self):
        self.boot_failed = True
        self.phase = "crashed"
        self.changed.emit()

    def stop(self, then=None):
        if self.launching:
            self.after_launch.append(lambda: self.stop(then))
            return
        if self.stopping or self.state in ("off", "crashed"):
            if then:
                then()
            return
        self.epoch += 1
        self.stopping = True
        recording = self.recording_video

        def finished(_=None):
            self.stopping = False
            self.epoch += 1
            self.phase = "off"
            self.changed.emit()
            if then:
                then()

        def shut_down():
            background(self.emulator.stop, finished, finished)

        # A recording is fetched from Android, so turning it off waits for that
        if recording:
            self.stop_video(shut_down)
        self.detach()
        self.changed.emit()
        if not recording:
            shut_down()

    def restart(self):
        # A full boot, like turning a phone off and on, rather than going back to the state saved on the way out
        self.stop(then=lambda: self.start(fresh=True))

    def factory_reset(self):
        self.stop(then=lambda: self.start(wipe=True))

    def open_files(self, files):
        files = [str(file) for file in files]
        if not self.on:
            self.pending.extend(files)
            if self.state in ("off", "crashed"):
                self.start()
            self.notify.emit(f"{plural(len(self.pending), '个文件')}将在 Android 就绪后添加", "text")
            return
        first = Path(files[0]).name
        self.notify.emit(f"正在添加 {first}…" if len(files) == 1 else f"正在添加 {len(files)} 个文件…", "text")

        def work():
            results = []
            for index, file in enumerate(files, 1):
                name = Path(file).name
                prefix = f"({index}/{len(files)}) " if len(files) > 1 else ""
                if emulator.is_app_package(file):
                    self.notify.emit(f"{prefix}正在安装 {name}…", "text")
                    ok, reason = self.emulator.install(file)
                else:
                    def report(done, total, name=name, prefix=prefix):
                        self.notify.emit(f"{prefix}正在复制 {name} · {done * 100 // total}%", "text")

                    ok, reason = self.emulator.push(file, report)
                results.append((Path(file).name, emulator.is_app_package(file), ok, reason))
            return results

        background(work, self.files_added)

    def files_added(self, results):
        failed = [(name, reason) for name, _, ok, reason in results if not ok]
        apps = sum(1 for _, is_app, ok, _ in results if ok and is_app)
        files = sum(1 for _, is_app, ok, _ in results if ok and not is_app)
        if apps:
            self.apps = None
        for name, reason in failed:
            self.notify.emit(f"无法添加 {name} {reason}", "bad")
        done = []
        if apps:
            done.append(f"已安装 {plural(apps, '个应用')}")
        if files:
            done.append(f"已复制 {plural(files, '个文件')}到 Download 文件夹")
        if done:
            self.notify.emit(" ".join(done), "good")

    def key(self, name):
        if self.bridge:
            self.bridge.key(name)

    def wake(self):
        if self.on:
            background(self.emulator.keep_awake)

    def rotate(self):
        if self.bridge:
            bridge = self.bridge
            background(lambda: bridge.rotate(0 if bridge.rotation() else 90))

    def shake(self):
        if self.bridge:
            background(self.bridge.shake)

    def locate(self, latitude, longitude):
        if self.bridge:
            bridge = self.bridge
            background(lambda: bridge.locate(latitude, longitude),
                       lambda _: self.notify.emit(f"位置已设为 {latitude:.4f}, {longitude:.4f}", "good"))

    def screenshot(self):
        if not self.bridge:
            return
        bridge = self.bridge

        def work():
            file = media_folder("image") / f"{file_stamp(self.instance.name)}.png"
            file.write_bytes(bridge.screenshot())
            return file

        background(work, lambda file: self.notify.emit(f"截图已保存到 {saved_in(file)}", "good"),
                   lambda error: self.notify.emit(f"无法保存截图 {error}", "bad"))

    def toggle_video(self):
        if self.recording_video:
            self.stop_video()
            return
        if not self.on:
            return
        self.video_stamp = file_stamp(self.instance.name)
        self.video_part = 1
        self.record_part()

    def record_part(self):
        suffix = f" part {self.video_part}" if self.video_part > 1 else ""
        extension = ".mp4" if self.instance.real else ".webm"
        self.video = media_folder("video") / f"{self.video_stamp}{suffix}{extension}"
        self.changed.emit()

        def started(ok):
            if ok:
                self.video_timer.start(RECORDING_LIMIT * 1000)
                if self.video_part == 1:
                    self.notify.emit("正在录屏 再点一次录制按钮停止", "text")
            else:
                self.video = None
                self.video_part = 0
                self.changed.emit()
                self.notify.emit("无法开始录屏", "bad")

        background(self.emulator.start_recording, started, lambda _: started(False))

    def stop_video(self, then=None):
        """then() is called once the recording has been saved, or couldn't be"""
        file, self.video = self.video, None
        parts = self.video_part
        self.video_part = 0
        self.video_timer.stop()
        self.changed.emit()
        if not file:
            if then:
                then()
            return

        def saved(ok):
            if not ok:
                self.notify.emit("录屏无法保存", "bad")
            elif parts > 1:
                self.notify.emit(f"录屏已分 {parts} 段保存到 {saved_in(file.parent)}", "good")
            else:
                self.notify.emit(f"录屏已保存到 {saved_in(file)}", "good")
            if then:
                then()

        background(lambda: self.emulator.stop_recording(file), saved, lambda _: saved(False))

    def video_finished(self):
        if not self.video:
            return
        file, self.video = self.video, None
        self.video_part += 1

        def next_part(_=None):
            if self.video_part and self.on:
                self.record_part()

        background(lambda: self.emulator.stop_recording(file), next_part, next_part)

    def trigger_macro(self, key):
        if not self.bridge:
            return False
        macro = next((macro for macro in macros.load() if macro.get("hotkey") == key), None)
        if not macro:
            return False
        self.toggle_macro_playback(macro)
        return True

    def run_macro_named(self, name):
        macro = next((macro for macro in macros.load() if macro["name"] == name), None)
        if macro:
            self.toggle_macro_playback(macro)
        else:
            self.notify.emit(f"宏 {name} 不在这个档案里", "bad")

    def toggle_macro_playback(self, macro):
        if self.playing == macro["name"]:
            self.stop_macro()
        else:
            self.play_macro(macro)

    def update_macro(self, current, **changes):
        try:
            macros.update(current, **changes)
        except (OSError, ValueError) as error:
            self.notify.emit(str(error), "bad")
        self.macros_changed.emit()

    def toggle_macro(self):
        if not self.bridge:
            return
        if self.bridge.recording is None:
            self.stop_macro()
            self.bridge.recording = []
            self.notify.emit("正在录制宏 操作 Android 完成后再点一次宏按钮", "text")
        else:
            recording, self.bridge.recording = self.bridge.recording, None
            macro = macros.save(macros.next_name(), recording, (self.instance.width, self.instance.height))
            if macro:
                self.notify.emit(f"已保存 {macro['name']}({macro['duration']:.1f} 秒)", "good")
            else:
                self.notify.emit("什么都没录到", "text")
            self.macros_changed.emit()
        self.changed.emit()

    def macro_problem(self, macro):
        # Why this instance can't play the macro right now, in a few words, or None when it can
        if not self.bridge:
            return "off" if self.state in ("off", "crashed") else "仍在启动"
        display = macro.get("display")
        if display and list(display) != [self.instance.width, self.instance.height]:
            return f"在 {display[0]}×{display[1]} 上录制"
        return None

    def play_macro(self, macro, loops=None):
        loops = macro.get("loops", 1) if loops is None else loops
        if not self.bridge:
            self.notify.emit("启动 Android 才能播放宏", "text")
            return
        display = macro.get("display")
        if display and list(display) != [self.instance.width, self.instance.height]:
            self.notify.emit(f"{macro['name']} 是在 {display[0]}×{display[1]} 的显示尺寸上录制的 只能在显示尺寸相同的实例上播放", "bad")
            return
        self.stop_macro()
        self.playing = macro["name"]
        self.play_number += 1
        number = self.play_number
        self.player = macros.Player(
            self.bridge, macro, loops, on_done=lambda: on_main_thread(lambda: self.macro_done(number)),
            on_note=lambda text: on_main_thread(lambda: self.notify.emit(text, "bad")))
        self.macros_changed.emit()

    def stop_macro(self):
        if self.player:
            self.player.stop()

    def macro_done(self, number):
        # One that was stopped to make way for another finishes after the other has started
        if number != self.play_number:
            return
        self.player = None
        self.playing = None
        self.macros_changed.emit()

    def set_eco(self, enabled):
        self.instance.eco = enabled
        self.save()
        if self.on:
            background(lambda: self.emulator.set_priority(enabled))
        self.changed.emit()

    def apply_mute(self, muted):
        # Runs off the main thread, since it waits on adb
        self.emulator.set_music_muted(muted)

    def refresh_volume(self, announce=False):
        if not self.on:
            return

        def read(state):
            if state != self.volume:
                self.volume = state
                self.changed.emit()
            if announce:
                self.notify.emit(volume_text(state), "text")
        background(self.emulator.audio, read, lambda _: None)

    def pc_volume_changed(self, level):
        self.save()
        self.notify.emit(f"电脑音量 {level}/{mirror.VOLUME_STEPS}", "text")

    def change_volume(self, key):
        if self.bridge:
            self.bridge.key(key)
            # A phone whose sound plays on the PC has its volume changed here instead, which announces itself
            if not getattr(self.bridge, "plays_on_pc", lambda: False)():
                QTimer.singleShot(400, lambda: self.refresh_volume(announce=True))

    def set_cpu_limit(self, percent):
        self.instance.cpu_limit = percent
        self.save()
        if self.on and not self.instance.real:
            background(lambda: self.emulator.set_cpu_limit(percent),
                       lambda ok: ok or self.notify.emit("这台电脑无法在这里限制处理器", "bad"))

    def set_network(self, profile):
        self.instance.network = profile
        self.save()
        if self.on:
            background(lambda: self.emulator.set_network(profile))

    def set_autostart(self, enabled):
        self.instance.autostart = enabled
        self.save()

    def set_quick_boot(self, enabled):
        self.instance.quick_boot = enabled
        self.save()

    def set_separate_screen(self, enabled):
        self.instance.separate_screen = enabled
        self.save()
        if not (self.on and self.bridge):
            return
        package = self.package
        self.remirror(package)
        if not enabled and package:
            # The game lands behind whatever the phone shows, so bring it to the front there once it has moved
            QTimer.singleShot(3000, lambda: self.on and background(lambda: self.emulator.launch(package)))
        self.changed.emit()

    def set_muted(self, muted):
        self.instance.muted = muted
        self.save()
        if self.on:
            background(lambda: self.apply_mute(muted), lambda _: self.refresh_volume())
        self.changed.emit()

    def hush(self, quiet):
        # The boss key silences every instance without changing which of them are muted for good
        if self.on and not self.instance.muted:
            background(lambda: self.apply_mute(quiet), lambda _: self.refresh_volume())

    def set_block_ads(self, enabled):
        self.instance.block_ads = enabled
        self.save()
        if self.on:
            background(lambda: self.emulator.block_ads(enabled))

    def clip_from_android(self, text):
        if self.skip_clip:
            self.skip_clip = False
            self.last_clip = text
            return
        if text and text != self.last_clip:
            self.last_clip = text
            QGuiApplication.clipboard().setText(text)

    def clip_from_windows(self):
        text = QGuiApplication.clipboard().text()
        if self.bridge and text and text != self.last_clip:
            self.last_clip = text
            bridge = self.bridge
            background(lambda: bridge.set_clipboard(text))

    def clipboard_shortcut(self, key):
        """Ctrl+V/C/X from the keyboard: Android never sees the control character, so give it the Windows
        clipboard and ask it to paste, copy or cut by key code"""
        code = {"V": "KEYCODE_PASTE", "C": "KEYCODE_COPY", "X": "KEYCODE_CUT"}.get(key)
        if not code or not self.bridge:
            return False
        bridge = self.bridge
        text = QGuiApplication.clipboard().text() if key == "V" else ""
        if text:
            self.last_clip = text

        def work():
            if text:
                bridge.set_clipboard(text)
            self.emulator.adb("shell", "input", "keyevent", code, timeout=10)

        background(work)
        return True

    def open_log(self):
        if self.instance.log.exists():
            native.open_file(self.instance.log)
