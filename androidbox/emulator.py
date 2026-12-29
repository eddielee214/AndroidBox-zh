import contextlib
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import camfeed, helper, installer, instances, native, paths, socks_relay

AD_BLOCKING_DNS = "dns.adguard-dns.com"
# Tools like Android Studio and Godot restart the shared adb server on 5037 whenever they like, which drops
# every running instance, so Androidbox keeps its own
ADB_SERVER_PORT = "5137"
QUICK_BOOT_LIMIT = 45
# A full start that still hasn't finished after this long won't: the first start of a new image takes a few
# minutes at most, and the emulated ARM phone for Android 4.1 is the slowest by far
COLD_BOOT_LIMIT = 15 * 60
LEGACY_COLD_BOOT_LIMIT = 30 * 60
APP_PACKAGES = {".apk", ".apks", ".xapk", ".apkm"}
# The Android 4.1 guest's only input device is the emulator's keyboard, and the kernel drops any key it
# didn't declare, which includes the Linux gamepad codes (BTN_A and friends). It does declare these spare
# scancodes, so the guest's key layout is told they are the gamepad buttons, and they are sent instead
PAD_SCANCODES = {
    "Pad A": (432, "BUTTON_A"), "Pad B": (433, "BUTTON_B"), "Pad X": (434, "BUTTON_X"), "Pad Y": (435, "BUTTON_Y"),
    "Pad LB": (436, "BUTTON_L1"), "Pad RB": (437, "BUTTON_R1"), "Pad LT": (438, "BUTTON_L2"),
    "Pad RT": (439, "BUTTON_R2"), "Pad Back": (440, "BUTTON_SELECT"), "Pad Start": (441, "BUTTON_START"),
    "Pad LS": (442, "BUTTON_THUMBL"), "Pad RS": (443, "BUTTON_THUMBR"),
}
GUEST_LAYOUT = "/system/usr/keylayout/Generic.kl"
GUEST_LAYOUT_COPY = "/data/local/tmp/Generic.kl"


def ad_blocking_reachable(timeout=4):
    try:
        with socket.create_connection((AD_BLOCKING_DNS, 853), timeout=timeout):
            return True
    except OSError:
        return False


def environment():
    return {
        **os.environ,
        "ANDROID_HOME": str(paths.SDK),
        "ANDROID_SDK_ROOT": str(paths.SDK),
        "ANDROID_USER_HOME": str(paths.DATA),
        "ANDROID_AVD_HOME": str(paths.AVD_HOME),
        "ANDROID_ADB_SERVER_PORT": ADB_SERVER_PORT,
    }


def run(args, timeout=30):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=environment(),
                                encoding="utf-8", errors="replace", **native.quiet_options())
    except subprocess.TimeoutExpired:
        return -1, f"{timeout} 秒后仍没有响应"
    return result.returncode, (result.stdout + result.stderr).strip()


def hardware_acceleration():
    code, output = run([str(paths.EMULATOR), "-accel-check"])
    lines = output.splitlines()
    return code == 0, lines[-2] if len(lines) > 1 else output



def stream_state(dump, stream):
    lines = [line.strip() for line in dump.splitlines()]
    if f"- {stream}:" not in lines:
        return None
    block = []
    for line in lines[lines.index(f"- {stream}:") + 1:]:
        if line.startswith("- STREAM_") or not line:
            break
        block.append(line)
    fields = {}
    for line in block:
        key, _, value = line.partition(":")
        fields.setdefault(key.strip(), value.strip())
    numbers = lambda text: [int(number) for number in re.findall(r"\d+", text)]
    top = numbers(fields.get("Max", ""))
    level = numbers(fields.get("streamVolume", ""))
    if not level:
        current = re.findall(r"(\w+)(?: \(([^)]*)\))?: (\d+)", fields.get("Current", ""))
        speaker = [int(value) for _, device, value in current if device == "speaker"]
        level = speaker or [int(value) for *_, value in current[:1]]
    return {"muted": fields.get("Muted") == "true", "level": level[0] if level else None,
            "max": top[0] if top else None}


class Emulator:
    def __init__(self, instance):
        self.instance = instance
        self.process = None
        self.quick_boot = False
        self.started = 0.0
        self.pad_lock = threading.Lock()
        self.pad_console = None
        self.relay = None

    @property
    def lock(self):
        return self.instance.folder / "hardware-qemu.ini.lock"

    def start(self, wipe=False, fresh=False):
        fresh = instances.write_avd(self.instance) or fresh
        # The emulator keeps a lock file in ~/.android even though ANDROID_USER_HOME points elsewhere. On a PC
        # that never had Android tools the folder isn't there, and it retries for ever instead of booting
        android = Path.home() / ".android"
        android.mkdir(exist_ok=True)
        # The emulator also hands Android whatever adb key is there at launch, and adb only makes one when it first
        # runs. Without it Android boots but refuses everything adb asks
        if not (android / "adbkey").exists():
            run([str(paths.ADB), "keygen", str(android / "adbkey")])
        # The emulator leaves dynamic GLES off by default, which caps Android 11 at OpenGL ES 2.0 and
        # makes the Play Store hide every game that needs ES 3, BitLife among them
        args = [str(installer.emulator_exe(self.instance.api)), "-avd", self.instance.id,
                "-port", str(self.instance.console_port), "-grpc", str(self.instance.grpc_port), "-grpc-use-token",
                "-no-window", "-gpu", self.instance.gpu_mode, "-feature", "GLESDynamicVersion", "-no-boot-anim"]
        if installer.needs_legacy_emulator(self.instance.api):
            # The older emulator refuses to find any system image unless the SDK has a platforms folder, even
            # an empty one, and doesn't know -no-metrics
            (paths.SDK / "platforms").mkdir(exist_ok=True)
            # That emulator won't make the SD card image Android 4.1 needs for its storage by itself
            card = self.sdcard()
            if card:
                args += ["-sdcard", str(card)]
        else:
            args.append("-no-metrics")
        if wipe:
            args.append("-wipe-data")
        if not self.instance.quick_boot:
            # Neither loads Android's saved state nor saves one on the way out; saved states still work
            args.append("-no-snapshot")
        elif fresh:
            args.append("-no-snapshot-load")
        self.close_relay()
        proxy = instances.proxy_argument(self.instance.proxy)
        parsed = instances.effective_proxy(self.instance.proxy)
        if parsed and parsed[0] == "socks":
            # The emulator only speaks HTTP proxy, so a SOCKS one goes through a relay on this PC
            _, host, port, user, password = parsed
            self.relay = socks_relay.Relay(host, port, user, password)
            proxy = self.relay.address
        if proxy:
            args += ["-http-proxy", proxy]
        if phone := instances.phone_argument(self.instance.phone_number):
            args += ["-phone-number", phone]
            if profile := self.sim_profile(phone):
                # Android 12 and newer ignore -phone-number: the number lives on the SIM the modem reads
                args += ["-icc-profile", str(profile)]
        if self.instance.network in instances.NETWORK_PROFILES:
            _, speed, delay = instances.NETWORK_PROFILES[self.instance.network]
            args += ["-netspeed", speed, "-netdelay", delay]
        feeds = self.camera_feeds()
        for side, pipe, _ in feeds:
            args += [f"-camera-{side}", f"videofile:{camfeed.pipe_path(pipe)}"]
        self.wait_for_previous_run()
        quick = self.instance.folder / "snapshots" / "default_boot"
        if not self.instance.quick_boot:
            # A state left from before Quick Boot was turned off would put Android back weeks if it's turned on again
            shutil.rmtree(quick, ignore_errors=True)
        self.quick_boot = quick.exists() and not (wipe or fresh)
        self.started = time.monotonic()
        paths.LOGS.mkdir(parents=True, exist_ok=True)
        native.exclude_from_error_reporting()
        with open(self.instance.log, "w") as log, native.without_crash_dialogs():
            self.process = subprocess.Popen(args, env=environment(), stdout=log, stderr=subprocess.STDOUT,
                                            **native.child_options())
        for _, pipe, camera in feeds:
            camfeed.launch(pipe, self.process.pid, camera)

    def camera_feeds(self):
        """(side, pipe name, camera) for each of Android's cameras that Androidbox has to feed itself"""
        chosen = {side: getattr(self.instance, f"{side}_camera") for side in ("front", "back")}
        if not (self.instance.camera and any(chosen.values()) and native.WINDOWS
                and not installer.needs_legacy_emulator(self.instance.api)):
            return []
        fed = camfeed.fed(instances.webcams())
        return [(side, f"{self.instance.id}-{side}", name) for side, name in chosen.items() if name in fed]

    def sim_profile(self, number):
        """A copy of the image's SIM profile carrying this number, or None when the image has no such SIM"""
        template = paths.SDK / installer.image_dir(self.instance.api) / instances.SIM_PROFILE
        try:
            profile = instances.sim_profile_with_number(template.read_text(encoding="utf-8"), number)
            if profile is None:
                return None
            target = self.instance.folder / "icc-profile.xml"
            target.write_text(profile, encoding="utf-8")
        except OSError:
            return None
        return target

    def sdcard(self):
        """The SD card image of an Android 4.1 instance, made on first use. Android 4.1 keeps every app's saves,
        downloads and expansion files on it: without one /sdcard is a locked folder and games and the OUYA
        launcher fail the moment they write to it. None if it couldn't be made, so the instance still starts"""
        card = self.instance.folder / "sdcard.img"
        if card.exists():
            return card
        maker = paths.LEGACY_EMULATOR.with_name(native.exe("mksdcard"))
        if not maker.exists():
            return None
        code, _ = run([str(maker), instances.LEGACY_SDCARD, str(card)], timeout=120)
        return card if code == 0 and card.exists() else None

    def wait_for_previous_run(self):
        # A previous emulator still winding down makes the new one quit with "Running multiple emulators with
        # the same AVD", so give it a moment, end it if it won't go, and clear the lock a dead one left behind
        pid = self.qemu_pid()
        if pid and process_alive(pid) and native.is_emulator(pid):
            deadline = time.monotonic() + 10
            while process_alive(pid) and time.monotonic() < deadline:
                time.sleep(0.2)
            if process_alive(pid):
                native.kill_tree(pid)
                time.sleep(1)
        if not self.locked():
            self.clear_lock()

    def clear_lock(self):
        # Windows makes the lock a folder with the process id inside, Linux a plain file holding it
        if self.lock.is_dir():
            shutil.rmtree(self.lock, ignore_errors=True)
        else:
            self.lock.unlink(missing_ok=True)

    def running(self):
        if self.process and self.process.poll() is None:
            return True
        try:
            with socket.create_connection(("127.0.0.1", self.instance.console_port), timeout=0.2):
                return True
        except OSError:
            return False

    def locked(self):
        # A crashed qemu never removes its lock, so only a lock whose owner is still alive counts
        if not self.lock.exists():
            return False
        pid = self.qemu_pid()
        return pid is None or process_alive(pid) and native.is_emulator(pid)

    def fully_stopped(self):
        return not self.running() and not self.locked()

    def crashed(self):
        return self.process is not None and self.process.poll() not in (None, 0)

    def booted(self):
        code, output = self.adb("shell", "getprop", "sys.boot_completed", timeout=5)
        if code == 0 and output == "1":
            return True
        if "unauthorized" in output:
            # adb refuses a guest that is up, and its screen is where the prompt to allow it shows,
            # so ask the emulator itself instead of waiting for adb forever
            token = self.grpc_token()
            # gRPC takes a while to load, and most commands never talk to the emulator this way
            from . import bridge
            return bool(token) and bridge.booted(self.instance.grpc_port, token)
        return False

    def stuck(self):
        return self.quick_boot and time.monotonic() - self.started > QUICK_BOOT_LIMIT

    def hung(self):
        """Whether a full start made by this Androidbox has run so long that it won't finish. One already running
        when Androidbox opened has no known start time, so it is left alone"""
        limit = LEGACY_COLD_BOOT_LIMIT if installer.needs_legacy_emulator(self.instance.api) else COLD_BOOT_LIMIT
        return bool(self.started) and not self.quick_boot and time.monotonic() - self.started > limit

    def grpc_token(self):
        found = []
        for ini in (file for folder in paths.DISCOVERY for file in folder.glob("pid_*.ini")):
            try:
                pid = int(ini.stem.removeprefix("pid_"))
                modified = ini.stat().st_mtime
                values = discovery_values(ini, modified)
            except (OSError, ValueError):
                continue
            if values.get("port.serial") == str(self.instance.console_port) and "grpc.token" in values \
                    and process_alive(pid):
                found.append((modified, values["grpc.token"]))
        return max(found)[1] if found else None

    def stop(self):
        self.close_pad_console()
        since = self.log_size()
        try:
            self.console("kill")
        except OSError:
            pass
        deadline = time.monotonic() + 40
        while not self.fully_stopped() and time.monotonic() < deadline:
            # The emulator's graphics teardown can crash after the state is already saved, so once the
            # snapshot is on disk there is nothing left worth waiting for
            if self.snapshot_saved(since):
                break
            native.close_crash_dialogs()
            time.sleep(0.1)
        if not self.fully_stopped():
            self.kill()
        self.process = None
        self.close_relay()

    def close_relay(self):
        if self.relay:
            self.relay.close()
            self.relay = None

    def log_size(self):
        try:
            return self.instance.log.stat().st_size
        except OSError:
            return 0

    def snapshot_saved(self, since):
        """Whether the emulator has logged finishing a snapshot save after the given point in its log"""
        try:
            with open(self.instance.log, "rb") as log:
                log.seek(since)
                return re.search(rb"Saving snapshot .* took ", log.read()) is not None
        except OSError:
            return False

    def kill(self):
        # Not force_stop: that name belongs to the method below that ends one app inside Android
        pids = [self.process.pid] if self.process else []
        pid = self.qemu_pid()
        if pid and native.is_emulator(pid):
            pids.append(pid)
        for pid in pids:
            native.kill_tree(pid)

    def qemu_pid(self):
        try:
            file = self.lock / "pid" if self.lock.is_dir() else self.lock
            # Linux's emulator ends the number with a NUL byte
            return int(file.read_text().replace("\0", " ").split()[0])
        except (OSError, ValueError, IndexError):
            return None

    def console(self, command, timeout=5):
        token = paths.CONSOLE_TOKEN.read_text().strip()
        with socket.create_connection(("127.0.0.1", self.instance.console_port), timeout=timeout) as connection:
            connection.sendall(f"auth {token}\r\n{command}\r\nquit\r\n".encode())
            reply = b""
            try:
                while chunk := connection.recv(4096):
                    reply += chunk
            except OSError:
                pass
        return reply.decode(errors="replace")

    def set_network(self, profile):
        _, speed, delay = instances.NETWORK_PROFILES.get(profile, instances.NETWORK_PROFILES[""])
        return all("KO" not in self.console(command) for command in (f"network speed {speed}",
                                                                      f"network delay {delay}"))

    def snapshots(self):
        # Saved states live as folders beside Android's own quick-boot snapshot
        folder = self.instance.folder / "snapshots"
        try:
            return sorted((item.name for item in folder.iterdir() if item.is_dir() and item.name != "default_boot"),
                          key=str.lower)
        except OSError:
            return []

    def save_snapshot(self, name):
        return "KO" not in self.console(f"avd snapshot save {snapshot_name(name)}", timeout=120)

    def load_snapshot(self, name):
        return "KO" not in self.console(f"avd snapshot load {snapshot_name(name)}", timeout=120)

    def delete_snapshot(self, name):
        return "KO" not in self.console(f"avd snapshot delete {snapshot_name(name)}", timeout=60)

    def app_running(self, package):
        code, output = self.adb("shell", "pidof", "-s", package, timeout=5)
        return code == 0 and output.strip().isdigit()

    def adb(self, *args, timeout=30):
        return run([str(paths.ADB), "-s", self.instance.serial, *args], timeout)

    def install(self, package):
        path = Path(package)
        if path.suffix.lower() == ".apk":
            code, output = self.adb("install", "-r", str(path), timeout=600)
            return code == 0 and "Success" in output, last_line(output)
        with tempfile.TemporaryDirectory() as folder:
            with zipfile.ZipFile(path) as bundle:
                bundle.extractall(folder)
            apks = sorted(str(apk) for apk in Path(folder).rglob("*.apk"))
            if not apks:
                return False, "这个安装包里没有 APK 文件"
            code, output = self.adb("install-multiple", "-r", *apks, timeout=900)
            if code != 0 or "Success" not in output:
                return False, last_line(output)
            for obb in Path(folder).rglob("*.obb"):
                target = f"/sdcard/Android/obb/{obb.parent.name}/{obb.name}"
                self.adb("shell", f"mkdir -p /sdcard/Android/obb/{obb.parent.name}")
                code, output = self.adb("push", str(obb), target, timeout=1800)
                if code != 0:
                    return False, f"应用已安装 但游戏数据没有复制过去 {last_line(output)}"
        return True, ""

    def remote_size(self, target):
        quoted = target.replace("'", "'\\''")
        code, output = self.adb("shell", f"stat -c %s '{quoted}'", timeout=10)
        return int(output) if code == 0 and output.strip().isdigit() else None

    def push_once(self, file, target, progress):
        """One attempt at copying a file in. Reports how far along it is by watching the file grow on the device"""
        size = Path(file).stat().st_size
        process = subprocess.Popen([str(paths.ADB), "-s", self.instance.serial, "push", str(file), target],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=environment(),
                                   encoding="utf-8", errors="replace", **native.quiet_options())
        deadline = time.monotonic() + max(600, size / 2e6)
        while process.poll() is None:
            if time.monotonic() > deadline:
                process.kill()
                return False, "复制耗时太久 已停止"
            if progress and size:
                done = self.remote_size(target)
                if done is not None:
                    progress(min(done, size), size)
            time.sleep(0.7)
        output = process.stdout.read().strip()
        if process.returncode:
            return False, last_line(output)
        # adb can report success for a copy that stopped short, so the size on the device has to match
        if size and self.remote_size(target) != size:
            return False, "文件传输不完整"
        return True, ""

    def push(self, file, progress=None, attempts=3):
        target = f"/sdcard/Download/{Path(file).name}"
        reason = ""
        for attempt in range(attempts):
            if attempt:
                self.adb("wait-for-device", timeout=30)
                time.sleep(2)
            ok, reason = self.push_once(file, target, progress)
            if ok:
                quoted = target.replace("'", "'\\''")
                self.adb("shell", f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d 'file://{quoted}'")
                return True, ""
        return False, reason

    def block_ads(self, enabled):
        # Strict private DNS leaves Android with no internet at all when the network blocks DNS-over-TLS
        # (port 853), as many school, work, VPN and firewall setups do, so only turn it on if it can be reached
        if enabled and ad_blocking_reachable():
            self.adb("shell", f"settings put global private_dns_specifier {AD_BLOCKING_DNS}"
                              " && settings put global private_dns_mode hostname")
        else:
            self.adb("shell", "settings put global private_dns_mode opportunistic")

    def map_gamepad(self):
        # /system is read-only, so a copy of the guest's key layout with the gamepad scancodes added is laid
        # over it, and Android's input is restarted to read it. It is gone after a full boot, so this is
        # checked every time the guest comes up
        code, mounts = self.adb("shell", "cat", "/proc/mounts", timeout=10)
        if code != 0 or GUEST_LAYOUT in mounts:
            return
        lines = " && ".join(f"echo 'key {scancode} {name}' >> {GUEST_LAYOUT_COPY}"
                            for scancode, name in PAD_SCANCODES.values())
        code, _ = self.adb("shell", f"cat {GUEST_LAYOUT} > {GUEST_LAYOUT_COPY} && {lines}"
                                    f" && mount -o bind {GUEST_LAYOUT_COPY} {GUEST_LAYOUT} && stop && start", timeout=60)
        if code != 0:
            return
        # sys.boot_completed stays at 1 through the restart, so wait for a window to have focus again
        deadline = time.monotonic() + 90
        time.sleep(3)
        while time.monotonic() < deadline and "mCurrentFocus=Window{" not in self.adb("shell", "dumpsys", "window")[1]:
            time.sleep(2)

    def raw_key(self, scancode, down):
        # The emulator's console can hand the guest a raw Linux key event, which gRPC's raw key codes don't
        # reach on this old emulator. One connection is kept for these, as a new one for every button press
        # and release added its own delay to the controller
        command = f"event send EV_KEY:{scancode}:{int(down)}\r\nevent send EV_SYN:0:0\r\n".encode()
        with self.pad_lock:
            for _ in range(2):
                try:
                    if self.pad_console is None:
                        self.pad_console = self.open_pad_console()
                    self.pad_console.sendall(command)
                    return
                except OSError:
                    self.close_pad_console()

    def open_pad_console(self):
        token = paths.CONSOLE_TOKEN.read_text().strip()
        connection = socket.create_connection(("127.0.0.1", self.instance.console_port), timeout=5)
        # Connecting is bounded, but this then sits quietly between button presses, which isn't a timeout
        connection.settimeout(None)
        connection.sendall(f"auth {token}\r\n".encode())

        def drain():
            # The console answers every command, and answers nobody reads would pile up
            try:
                while connection.recv(4096):
                    pass
            except OSError:
                pass
            with self.pad_lock:
                if self.pad_console is connection:
                    self.pad_console = None
            connection.close()

        threading.Thread(target=drain, daemon=True).start()
        return connection

    def close_pad_console(self):
        connection, self.pad_console = self.pad_console, None
        if connection:
            with contextlib.suppress(OSError):
                connection.close()

    def keep_awake(self):
        self.adb("shell", "svc power stayon true && input keyevent KEYCODE_WAKEUP")

    def set_frame_rate(self, fps):
        self.adb("shell", f"settings put system peak_refresh_rate {fps}.0"
                          f" && settings put system min_refresh_rate {fps}.0")

    def open_url(self, url):
        return self.adb("shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", f"'{url}'", timeout=20)

    def launch(self, package):
        self.adb("shell", "monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1", timeout=20)

    def crash_log(self):
        """Android's record of apps that crashed or stopped responding, for the game list's drafts"""
        code, output = self.adb("shell", "logcat", "-b", "events", "-d", "am_crash:I", "am_anr:I", "'*:S'", timeout=15)
        return output if code == 0 else ""

    def apps(self):
        code, output = self.adb("shell", "pm", "list", "packages", "-3", timeout=20)
        if code != 0:
            return []
        lines = [line for line in output.splitlines() if line.startswith("package:")]
        return sorted(line.removeprefix("package:").strip() for line in lines)

    def running_apps(self, packages):
        """Which of these packages have a process alive right now (an app's services run as package:name)"""
        code, output = self.adb("shell", "ps", "-A", "-o", "NAME", timeout=15)
        if code != 0:
            return set()
        names = {line.strip().split(":")[0] for line in output.splitlines()}
        return {package for package in packages if package in names}

    def force_stop(self, package):
        """Ends the app and its services without touching its data"""
        code, _ = self.adb("shell", "am", "force-stop", package, timeout=15)
        return code == 0

    def clear_data(self, package):
        code, output = self.adb("shell", "pm", "clear", package, timeout=30)
        return code == 0 and "Success" in output

    def uninstall(self, package):
        code, output = self.adb("uninstall", package, timeout=120)
        return code == 0 and "Success" in output

    def helper_installed(self):
        return helper.installed(self.adb)

    def install_helper(self):
        return helper.install(self.adb, self.install, self.uninstall)

    def remove_helper(self):
        return helper.remove(self.adb, self.uninstall)

    def grant_helper_notifications(self):
        return helper.grant_listener(self.adb)

    def type_unicode(self, text):
        return helper.type_text(self.adb, text)

    def notification_tail(self, show):
        command = helper.logcat_command(paths.ADB, self.instance.serial)
        return helper.NotificationTail(command, environment(), show)

    def memory(self):
        return helper.memory(self.adb)

    def audio(self):
        code, output = self.adb("shell", "dumpsys", "audio", timeout=10)
        return stream_state(output, "STREAM_MUSIC") if code == 0 else None

    def music_muted(self):
        state = self.audio()
        return state["muted"] if state else None

    def set_music_muted(self, muted):
        if muted:
            self.set_quiet_notifications(True)
        if bool(self.music_muted()) != muted:
            self.adb("shell", "input", "keyevent", "KEYCODE_VOLUME_MUTE", timeout=10)
        if not muted:
            self.set_quiet_notifications(False)

    def set_quiet_notifications(self, quiet):
        self.adb("shell", "cmd", "notification", "set_dnd", "on" if quiet else "off", timeout=10)

    def listing(self, folder):
        quoted = "'" + folder.replace("'", "'\\''") + "'"
        code, output = self.adb("shell", f"ls -1p {quoted}", timeout=15)
        if code != 0:
            return None
        names = [line.strip() for line in output.splitlines() if line.strip() and "Permission denied" not in line]
        return sorted(names, key=lambda name: (not name.endswith("/"), name.lower()))

    def pull(self, remote, destination):
        code, output = self.adb("pull", remote, str(destination), timeout=3600)
        return code == 0, last_line(output)

    def usage(self):
        # The emulator's own process: processor time used so far (seconds) and memory held (bytes)
        pid = self.qemu_pid()
        if not pid:
            return None
        seconds = native.process_times(pid)
        memory = native.process_memory(pid)
        return None if seconds is None or memory is None else (time.monotonic(), seconds, memory)

    def foreground_app(self):
        # Filtered here rather than with grep, which Android 4.1's shell doesn't have
        code, output = self.adb("shell", "dumpsys", "window", timeout=5)
        if code != 0:
            return None
        for line in output.splitlines():
            if "mCurrentFocus" in line:
                match = re.search(r"(\S+)/", line)
                return match.group(1) if match else None
        return None

    def set_priority(self, eco):
        pid = self.qemu_pid()
        if not pid:
            return
        native.set_priority(pid, eco)

    def set_cpu_limit(self, percent):
        pid = self.qemu_pid()
        return bool(pid) and native.set_cpu_limit(pid, percent)

    @property
    def recording(self):
        paths.DATA.mkdir(parents=True, exist_ok=True)
        return Path(short_path(paths.DATA)) / f"{self.instance.id}.webm"

    def start_recording(self):
        self.recording.unlink(missing_ok=True)
        return "KO" not in self.console(f"screenrecord start --time-limit 180 {self.recording}")

    def stop_recording(self, destination):
        self.console("screenrecord stop")
        deadline = time.monotonic() + 15
        size = -1
        while time.monotonic() < deadline:
            current = self.recording.stat().st_size if self.recording.exists() else -1
            if current > 0 and current == size:
                break
            size = current
            time.sleep(0.5)
        if not self.recording.exists():
            return False
        shutil.move(self.recording, destination)
        return True


DISCOVERY_CACHE = {}


def discovery_values(ini, modified):
    """What an emulator's discovery file says. It is looked at every second or two for as long as an instance
    runs, and only changes when the emulator rewrites it, so it is read again only when its time stamp moves"""
    cached = DISCOVERY_CACHE.get(ini)
    if cached and cached[0] == modified:
        return cached[1]
    values = dict(line.split("=", 1) for line in ini.read_text().splitlines() if "=" in line)
    DISCOVERY_CACHE[ini] = (modified, values)
    return values


process_alive = native.process_alive
short_path = native.short_path


def snapshot_name(name):
    # The console takes one word, and the folder name has to be safe on Windows
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name.strip()).strip("_")[:40] or "state"


def last_line(output):
    return output.strip().splitlines()[-1] if output.strip() else ""


def is_app_package(file):
    return Path(file).suffix.lower() in APP_PACKAGES
