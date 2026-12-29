"""The optional Androidbox helper app: typing text Android's shell can't (Persian, emoji, anything non-Latin) and
passing Android's notifications to the PC. Everything here takes `adb`, a function that runs one adb command on
the instance and returns (exit code, output), so it works the same for emulators and real phones"""
import base64
import json
import re
import subprocess
import threading
import time

from . import native, paths

PACKAGE = "dev.wolklaw.androidbox.helper"
IME = f"{PACKAGE}/.TypeService"
RECEIVER = f"{PACKAGE}/.TypeReceiver"
ACTION = f"{PACKAGE}.TYPE"
LISTENER = f"{PACKAGE}/{PACKAGE}.NotificationService"
LOG_TAG = "AndroidboxNotify"
APK = paths.BUNDLE / "assets" / "androidbox-helper.apk"
# Text goes over in pieces of this many characters, so no command line grows past what Android's shell takes
CHUNK = 200
# The keyboard takes a moment to bind after the switch, and the first few broadcasts can find no field to type into
ATTEMPTS = 8
RETRY_WAIT = 0.4
# A reinstall over a copy signed with another key, or with a newer version, can't update in place
REINSTALL_ERRORS = ("INSTALL_FAILED_UPDATE_INCOMPATIBLE", "INSTALL_FAILED_VERSION_DOWNGRADE")
FAILED = ("exception", "error", "denied", "not found", "unknown")
MIN_NOTIFICATION_API = 18


def supported(api):
    """Android 4.1 can't run the notification listener, and the helper isn't tried there at all. A real phone
    has no api on record and is assumed to be recent"""
    return not str(api).isdigit() or int(api) >= MIN_NOTIFICATION_API


def needs_helper(text):
    """Android's own text command only types ASCII"""
    return not text.isascii()


def installed(adb):
    code, output = adb("shell", "pm", "list", "packages", PACKAGE, timeout=15)
    return code == 0 and f"package:{PACKAGE}" in output.split()


def install(adb, install_apk, uninstall):
    """install_apk(path) returns (ok, message). An update that Android refuses because of the signature is
    retried after the old copy is removed, which is safe since the helper keeps nothing"""
    ok, message = install_apk(APK)
    if not ok and any(error in message for error in REINSTALL_ERRORS):
        uninstall(PACKAGE)
        ok, message = install_apk(APK)
    return ok, message


def refused(code, output):
    return code != 0 or any(word in output.lower() for word in FAILED)


def broadcast(text):
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return ["shell", "am", "broadcast", "-n", RECEIVER, "-a", ACTION, "--es", "b64", encoded]


def chunks(text):
    return [text[start:start + CHUNK] for start in range(0, len(text), CHUNK)]


def typed(output):
    match = re.search(r"result=(-?\d+)", output)
    return bool(match) and match.group(1) == "1"


def send(adb, text, wait=time.sleep):
    for _ in range(ATTEMPTS):
        code, output = adb(*broadcast(text), timeout=15)
        if code == 0 and typed(output):
            return True
        wait(RETRY_WAIT)
    return False


def current_keyboard(adb):
    code, output = adb("shell", "settings", "get", "secure", "default_input_method", timeout=10)
    name = output.strip()
    return name if code == 0 and "/" in name and not refused(0, name) else ""


def enabled_keyboards(adb):
    code, output = adb("shell", "ime", "list", "-s", timeout=10)
    return output.split() if code == 0 else []


def type_text(adb, text, wait=time.sleep):
    """Switches to the helper's keyboard, types, and switches back. Returns (ok, message)"""
    before = current_keyboard(adb)
    was_enabled = IME in enabled_keyboards(adb)
    code, output = adb("shell", "ime", "enable", IME, timeout=15)
    if refused(code, output):
        return False, keyboard_refused(output)
    code, output = adb("shell", "ime", "set", IME, timeout=15)
    if refused(code, output):
        return False, keyboard_refused(output)
    try:
        if not all(send(adb, piece, wait) for piece in chunks(text)):
            return False, "没有输入任何内容 请先点一下手机上的输入框"
        return True, ""
    finally:
        restore_keyboard(adb, before, was_enabled)


def restore_keyboard(adb, before, was_enabled):
    if before and before != IME:
        adb("shell", "ime", "set", before, timeout=15)
    else:
        adb("shell", "ime", "reset", timeout=15)
    if not was_enabled:
        adb("shell", "ime", "disable", IME, timeout=15)


def keyboard_refused(output):
    detail = output.strip().splitlines()[-1] if output.strip() else "没有给出原因"
    return ("Android 不肯切换到助手的键盘(" + detail + ") 有些手机要在开发者选项里打开 USB 调试(安全设置)才允许")


def grant_listener(adb):
    code, output = adb("shell", "cmd", "notification", "allow_listener", LISTENER, timeout=15)
    if refused(code, output):
        return False, ("Android 不允许助手读取通知 请在手机上打开 设置 通知 通知使用权 允许 Androidbox 助手")
    return True, ""


def revoke_listener(adb):
    adb("shell", "cmd", "notification", "disallow_listener", LISTENER, timeout=15)


def remove(adb, uninstall):
    revoke_listener(adb)
    return uninstall(PACKAGE)


def parse_notification(line):
    """One logcat line from the helper, or None for anything else (the log's own headers, a line cut short)"""
    start = line.find("{")
    if LOG_TAG not in line or start < 0:
        return None
    try:
        found = json.loads(line[start:])
    except ValueError:
        return None
    if not isinstance(found, dict) or not (found.get("title") or found.get("text")):
        return None
    return {key: str(found.get(key, "")) for key in ("package", "app", "title", "text", "time")}


def logcat_command(adb_path, serial):
    # -T 1 starts from now, so what was posted before Androidbox looked isn't shown all at once
    return [str(adb_path), "-s", serial, "logcat", "-T", "1", "-v", "brief", "-s", f"{LOG_TAG}:I"]


class NotificationTail:
    """Follows the helper's log lines while an instance is on, calling show(notification) for each one"""

    def __init__(self, command, env, show):
        self.command = command
        self.env = env
        self.show = show
        self.process = None
        self.stopped = False

    @property
    def alive(self):
        return bool(self.process) and self.process.poll() is None and not self.stopped

    def start(self):
        self.stopped = False
        self.process = subprocess.Popen(self.command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                        encoding="utf-8", errors="replace", env=self.env, **native.quiet_options())
        threading.Thread(target=self.read, args=(self.process,), daemon=True).start()

    def read(self, process):
        last = None
        for line in process.stdout:
            found = parse_notification(line)
            # An update to a notification is logged again, and so can the last line be when this starts
            if found and found != last and not self.stopped:
                last = found
                self.show(found)

    def stop(self):
        self.stopped = True
        if self.process and self.process.poll() is None:
            self.process.terminate()


def parse_meminfo(output):
    """Memory in use, in KB, per app, from the 'Total PSS by process' list of dumpsys meminfo. An app's services
    run as package:name, and count towards the app"""
    used = {}
    inside = False
    for line in output.splitlines():
        if line.startswith("Total PSS by process"):
            inside = True
            continue
        if not inside:
            continue
        match = re.match(r"\s*([\d,.]+)\s*(?:K|kB):\s*(\S+)", line)
        if not match:
            if used and not line.strip():
                break
            continue
        package = match.group(2).split(":")[0]
        used[package] = used.get(package, 0) + int(re.sub(r"\D", "", match.group(1)))
    return used


def memory(adb):
    code, output = adb("shell", "dumpsys", "meminfo", timeout=30)
    return parse_meminfo(output) if code == 0 else {}
