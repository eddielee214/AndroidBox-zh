import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from . import paths

FOLDER = paths.HOME / "claude"
TOOL = FOLDER / "androidbox.py"
GUIDE = FOLDER / "README.md"

GUIDE_TEXT = """# Androidbox for Claude Code

Androidbox's "Let Claude Code control Android" switch is on.

## As an MCP server (recommended)

Androidbox registers this for you by adding it to Claude Code's user config (~/.claude.json). Restart Claude
Code afterwards. To do it by hand instead, from any folder:

    claude mcp add --scope user androidbox -- python "{tool}" mcp

Claude Code then gets tools for your running instances: list_instances, screenshot (returned inline, no
file to save and read back), read_screen, ui_tree, wait_for_text, screen_record, tap, tap_text, swipe, type_text, key, install_apk, launch_app,
stop_app, list_apps, current_app, wait_for_app, open_url, get_clipboard, set_clipboard, clear_app_data, app_permissions, grant_permission, revoke_permission, push_file, pull_file, rotate, logcat and adb. Run `/mcp` in Claude Code to check it connected.

## As a command line

    python "{tool}" list
    python "{tool}" shot [instance] [file.png]
    python "{tool}" ui [instance]
    python "{tool}" tap [instance] X Y
    python "{tool}" tap-text [instance] "Sign in"
    python "{tool}" swipe [instance] X1 Y1 X2 Y2 [ms]
    python "{tool}" text [instance] "hello"
    python "{tool}" key [instance] BACK|HOME|ENTER|<KEYCODE_...>
    python "{tool}" install [instance] app.apk
    python "{tool}" launch [instance] com.example.app
    python "{tool}" stop-app [instance] com.example.app
    python "{tool}" logcat [instance] [lines]
    python "{tool}" adb [instance] -- <any adb arguments>

`instance` is a name or id from `list`, and can be left out when only one instance is running. Start
instances from the Androidbox window. Either way, the helper refuses to run while the switch is off.
"""

# What a shell on this system calls Python (Fedora, and so SparkOS, only has python3 until told otherwise)
PYTHON = "python" if os.name == "nt" else "python3"
HOME_LINE = ("# This script lives in the claude folder inside Androidbox's own folder, wherever that has been moved to\n"
             "HOME =Path(__file__).resolve().parent.parent")

TOOL_TEXT = r'''import base64
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

{HOME_LINE}
ADB = HOME / "sdk" / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb")
ENVIRONMENT = {**os.environ, "ANDROID_ADB_SERVER_PORT": "{ADB_SERVER_PORT}"}
CONSOLE_PORTS = {CONSOLE_PORTS}
KEYS = {"BACK": "KEYCODE_BACK", "HOME": "KEYCODE_HOME", "ENTER": "KEYCODE_ENTER", "MENU": "KEYCODE_MENU",
        "RECENTS": "KEYCODE_APP_SWITCH", "POWER": "KEYCODE_POWER", "DELETE": "KEYCODE_DEL"}


class Problem(Exception):
    """Something the caller did wrong, as opposed to a bug here: reported, never a crash."""


def fail(message):
    sys.exit(f"androidbox: {message}")


def read(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def allowed():
    return read(HOME / "data" / "settings.json", {}).get("claude_access") is True


def adb(serial, *args, binary=False, check=True):
    result = subprocess.run([str(ADB), "-s", serial, *args], capture_output=True, timeout=600, env=ENVIRONMENT)
    if check and result.returncode:
        raise Problem((result.stdout + result.stderr).decode(errors="replace").strip() or "adb failed")
    return result.stdout if binary else result.stdout.decode(errors="replace")


ONLINE = {"at": 0.0, "found": set()}
UI_DUMP = "/sdcard/androidbox-ui.xml"


def online(fresh=False):
    # Asking adb costs a whole process, and a run of tool calls in a row all want the same answer
    if not fresh and time.monotonic() - ONLINE["at"] < 3:
        return ONLINE["found"]
    out = subprocess.run([str(ADB), "devices"], capture_output=True, text=True, timeout=30, env=ENVIRONMENT).stdout
    ONLINE["found"] = {line.split()[0] for line in out.splitlines()[1:] if line.strip().endswith("device")}
    ONLINE["at"] = time.monotonic()
    return ONLINE["found"]


def running_records():
    # The emulator records which instance is on which port while it runs. That is the truth: the port an
    # instance was given by the build that started it needn't be the one its slot in instances.json suggests
    folders = {Path(tempfile.gettempdir()) / "avd" / "running",
               Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Temp" / "avd" / "running",
               Path(os.environ.get("XDG_RUNTIME_DIR") or "/nonexistent") / "avd" / "running",
               Path("/tmp") / f"android-{os.environ.get('USER', '')}" / "avd" / "running",
               Path.home() / ".android" / "avd" / "running"}
    for folder in folders:
        for ini in folder.glob("pid_*.ini"):
            try:
                yield dict(line.split("=", 1) for line in ini.read_text().splitlines() if "=" in line)
            except OSError:
                continue


def running_ports():
    return {values["avd.id"]: int(values["port.serial"]) for values in running_records()
            if values.get("avd.id") and values.get("port.serial", "").isdigit()}


def instances():
    found, ports = [], running_ports()
    for entry in read(HOME / "data" / "instances.json", []):
        if entry.get("device"):
            # A real phone goes by its own address or USB serial
            found.append({"id": entry["id"], "name": entry["name"], "serial": entry["device"]})
            continue
        port = ports.get(entry["id"]) or CONSOLE_PORTS[entry["slot"]]
        if entry["id"] not in ports and port in ports.values():
            # Not running, and its usual port belongs to another instance right now
            serial = f"stopped-{entry['id']}"
        else:
            serial = f"emulator-{port}"
        found.append({"id": entry["id"], "name": entry["name"], "serial": serial})
    return found


def pick(arguments):
    running = online()
    known = instances()
    live = [item for item in known if item["serial"] in running]
    if arguments:
        wanted = arguments[0].lower()
        for item in known:
            if wanted in (item["id"].lower(), item["name"].lower()):
                arguments.pop(0)
                if item["serial"] not in running:
                    raise Problem(f"{item['name']} isn't running. Start it from the Androidbox window")
                return item["serial"]
    if len(live) == 1:
        return live[0]["serial"]
    raise Problem("no instance running" if not live else "several instances are running, name one: "
                  + ", ".join(item["name"] for item in live))


def resolve(name):
    """Same matching as pick(), but for the MCP tools, where the instance is a named argument, not a
    positional one a command might also want."""
    running = online()
    known = instances()
    live = [item for item in known if item["serial"] in running]
    if name:
        wanted = name.lower()
        for item in known:
            if wanted in (item["id"].lower(), item["name"].lower()):
                if item["serial"] not in running:
                    raise Problem(f"{item['name']} isn't running. Start it from the Androidbox window")
                return item["serial"]
        raise Problem(f"no instance named {name!r}")
    if len(live) == 1:
        return live[0]["serial"]
    raise Problem("no instance running" if not live else "several instances are running, name one: "
                  + ", ".join(item["name"] for item in live))


def pulled(serial, remote):
    # Android 4.1's adb daemon has no exec-out ("error: closed"), so the file is copied across instead
    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "file"
        adb(serial, "pull", remote, str(target))
        return target.read_bytes()


def screenshot(serial):
    try:
        png = adb(serial, "exec-out", "screencap", "-p", binary=True)
        if png.startswith(b"\x89PNG"):
            return png
    except Problem:
        pass
    adb(serial, "shell", "screencap", "-p", "/sdcard/androidbox-shot.png")
    try:
        return pulled(serial, "/sdcard/androidbox-shot.png")
    finally:
        adb(serial, "shell", "rm", "/sdcard/androidbox-shot.png", check=False)


def screen_xml(serial):
    # Dump and read back in one adb call, which Android 4.1 can't do (no exec-out), so it falls through
    try:
        xml = adb(serial, "exec-out", f"uiautomator dump {UI_DUMP} > /dev/null && cat {UI_DUMP}")
        if "<hierarchy" in xml:
            return xml
    except Problem:
        pass
    adb(serial, "shell", "uiautomator", "dump", UI_DUMP)
    try:
        return adb(serial, "exec-out", "cat", UI_DUMP)
    except Problem:
        return pulled(serial, UI_DUMP).decode(errors="replace")


def screen_nodes(serial):
    nodes = []
    for node in ET.fromstring(screen_xml(serial)).iter("node"):
        box = re.findall(r"\d+", node.get("bounds", ""))
        if len(box) == 4:
            x1, y1, x2, y2 = map(int, box)
            nodes.append({"text": node.get("text", ""), "desc": node.get("content-desc", ""),
                          "id": node.get("resource-id", ""), "class": node.get("class", "").split(".")[-1],
                          "clickable": node.get("clickable") == "true", "center": [(x1 + x2) // 2, (y1 + y2) // 2],
                          "bounds": [x1, y1, x2, y2]})
    return nodes


def shell_quote(text):
    return "'" + text.replace("'", "'\\''") + "'"


def text_content(text):
    return {"type": "text", "text": text}


def tool_list_instances(arguments):
    running = online(fresh=True)
    lines = [f"{item['name']}\t{item['id']}\t{item['serial']}\t{'running' if item['serial'] in running else 'off'}"
             for item in instances()]
    return [text_content("\n".join(lines) or "no instances")]


def tool_screenshot(arguments):
    serial = resolve(arguments.get("instance"))
    png = screenshot(serial)
    return [{"type": "image", "data": base64.b64encode(png).decode(), "mimeType": "image/png"}]


def tool_read_screen(arguments):
    serial = resolve(arguments.get("instance"))
    lines = [f"{'*' if n['clickable'] else ' '} {n['class']:<14} {(n['text'] or n['desc'] or n['id'])!r:<40} "
             f"{n['center']}" for n in screen_nodes(serial) if n["text"] or n["desc"] or n["clickable"]]
    return [text_content("\n".join(lines) or "nothing on screen")]


def tool_ui_tree(arguments):
    xml = screen_xml(resolve(arguments.get("instance")))
    return [text_content(xml if len(xml) <= 60000 else xml[:60000] + "\n... cut off, use read_screen for a summary")]


def tool_wait_for_text(arguments):
    serial = resolve(arguments.get("instance"))
    wanted, gone = arguments["text"].lower(), bool(arguments.get("gone"))
    deadline = time.monotonic() + min(max(arguments.get("timeout", 20), 1), 120)
    while True:
        try:
            matches = [n for n in screen_nodes(serial) if wanted in (n["text"] + " " + n["desc"]).lower()]
        except (Problem, ET.ParseError):
            # uiautomator can't dump while the screen is animating, so try again
            matches = None
        if matches is not None and bool(matches) != gone:
            return [text_content("gone" if gone else f"found at {matches[0]['center']}")]
        if time.monotonic() > deadline:
            raise Problem(f"timed out waiting for {arguments['text']!r} to " + ("go away" if gone else "show up"))
        time.sleep(1)


def tool_screen_record(arguments):
    serial = resolve(arguments.get("instance"))
    seconds = min(max(arguments.get("seconds", 10), 1), 60)
    path = arguments.get("path") or os.path.join(tempfile.gettempdir(), f"androidbox-{int(time.time())}.mp4")
    adb(serial, "shell", "screenrecord", "--time-limit", str(seconds), "/sdcard/androidbox-clip.mp4")
    adb(serial, "pull", "/sdcard/androidbox-clip.mp4", path)
    adb(serial, "shell", "rm", "/sdcard/androidbox-clip.mp4", check=False)
    return [text_content(f"saved {seconds} seconds to {path}")]


def tool_tap(arguments):
    serial = resolve(arguments.get("instance"))
    adb(serial, "shell", "input", "tap", str(arguments["x"]), str(arguments["y"]))
    return [text_content("tapped")]


def tool_tap_text(arguments):
    serial = resolve(arguments.get("instance"))
    wanted = arguments["text"].lower()
    matches = [n for n in screen_nodes(serial) if wanted in (n["text"] + " " + n["desc"]).lower()]
    if not matches:
        raise Problem(f"nothing on screen says {arguments['text']!r}")
    adb(serial, "shell", "input", "tap", *map(str, matches[0]["center"]))
    return [text_content(f"tapped {matches[0]['center']}")]


def tool_swipe(arguments):
    serial = resolve(arguments.get("instance"))
    points = [str(arguments["x1"]), str(arguments["y1"]), str(arguments["x2"]), str(arguments["y2"])]
    if "ms" in arguments:
        points.append(str(arguments["ms"]))
    adb(serial, "shell", "input", "swipe", *points)
    return [text_content("swiped")]


HELPER = "dev.wolklaw.androidbox.helper"
HELPER_IME = HELPER + "/.TypeService"


def helper_installed(serial):
    try:
        found = adb(serial, "shell", "pm", "list", "packages", HELPER, check=False)
    except OSError:
        return False
    return "package:" + HELPER in found.split()


def helper_type(serial, typed):
    """Types through the Androidbox helper's keyboard: switch to it, send the text as base64 (the shell can't carry
    it as it is), switch back. The keyboard takes a moment to bind, so the first sends can find nothing to type into"""
    before = adb(serial, "shell", "settings", "get", "secure", "default_input_method", check=False).strip()
    was_on = HELPER_IME in adb(serial, "shell", "ime", "list", "-s", check=False).split()
    adb(serial, "shell", "ime", "enable", HELPER_IME)
    try:
        adb(serial, "shell", "ime", "set", HELPER_IME)
        for start in range(0, len(typed), 200):
            piece = base64.b64encode(typed[start:start + 200].encode("utf-8")).decode("ascii")
            for _ in range(8):
                out = adb(serial, "shell", "am", "broadcast", "-n", HELPER + "/.TypeReceiver", "-a",
                          HELPER + ".TYPE", "--es", "b64", piece, check=False)
                if "result=1" in out:
                    break
                time.sleep(0.4)
            else:
                raise Problem("Nothing was typed: tap a text field first")
    finally:
        if "/" in before and before != HELPER_IME:
            adb(serial, "shell", "ime", "set", before, check=False)
        else:
            adb(serial, "shell", "ime", "reset", check=False)
        if not was_on:
            adb(serial, "shell", "ime", "disable", HELPER_IME, check=False)


def tool_type_text(arguments):
    serial = resolve(arguments.get("instance"))
    typed = arguments["text"]
    if not typed.isascii():
        if not helper_installed(serial):
            raise Problem("Android's input command can only type ASCII. Install the Androidbox helper from this "
                          "instance's Settings to type other text, or put it in through the clipboard or an intent")
        helper_type(serial, typed)
        return [text_content("typed")]
    # adb joins the arguments into one shell command, so & ; ( ) ' " $ and friends need quoting
    adb(serial, "shell", "input", "text", shell_quote(typed.replace(" ", "%s")))
    return [text_content("typed")]


def tool_key(arguments):
    serial = resolve(arguments.get("instance"))
    key = arguments["key"]
    adb(serial, "shell", "input", "keyevent", KEYS.get(key.upper(), key))
    return [text_content("sent")]


def tool_install_apk(arguments):
    serial = resolve(arguments.get("instance"))
    return [text_content(adb(serial, "install", "-r", arguments["path"]).strip())]


def tool_launch_app(arguments):
    serial = resolve(arguments.get("instance"))
    adb(serial, "shell", "monkey", "-p", arguments["package"], "-c", "android.intent.category.LAUNCHER", "1")
    return [text_content("launched")]


def tool_stop_app(arguments):
    serial = resolve(arguments.get("instance"))
    adb(serial, "shell", "am", "force-stop", arguments["package"])
    return [text_content("stopped")]


def tool_list_apps(arguments):
    serial = resolve(arguments.get("instance"))
    flag = [] if arguments.get("system") else ["-3"]
    out = adb(serial, "shell", "pm", "list", "packages", *flag)
    return [text_content("\n".join(sorted(line.removeprefix("package:").strip() for line in out.splitlines()
                                          if line.startswith("package:"))) or "none")]


def tool_current_app(arguments):
    serial = resolve(arguments.get("instance"))
    out = adb(serial, "shell", "dumpsys window | grep mCurrentFocus")
    return [text_content(out.strip() or "unknown")]


def tool_wait_for_app(arguments):
    serial = resolve(arguments.get("instance"))
    package = arguments["package"]
    deadline = time.monotonic() + min(max(arguments.get("timeout", 20), 1), 120)
    while True:
        if package in adb(serial, "shell", "dumpsys window | grep mCurrentFocus", check=False):
            return [text_content(f"{package} is in front")]
        if time.monotonic() > deadline:
            raise Problem(f"timed out waiting for {package} to come to the front")
        time.sleep(1)


def tool_open_url(arguments):
    serial = resolve(arguments.get("instance"))
    adb(serial, "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", shell_quote(arguments["url"]))
    return [text_content("opened")]


def control_port(serial):
    # The emulator's own control channel (gRPC) carries the clipboard; adb has no way to reach it
    if not serial.startswith("emulator-"):
        raise Problem("the clipboard tools only work on Androidbox's own instances, not on a connected phone")
    console = serial.split("-", 1)[1]
    for values in running_records():
        if values.get("port.serial") == console and values.get("grpc.port", "").isdigit():
            return int(values["grpc.port"]), values.get("grpc.token", "")
    raise Problem("couldn't find this instance's control port. Restart it from the Androidbox window")


def hpack_number(value, prefix_bits, first=0):
    limit = (1 << prefix_bits) - 1
    if value < limit:
        return bytes([first | value])
    out = [first | limit]
    value -= limit
    while value >= 128:
        out.append(value % 128 + 128)
        value //= 128
    out.append(value)
    return bytes(out)


def hpack_literal(name, value):
    # Literal header field without indexing, new name, no Huffman: plain to write and every server takes it
    name, value = name.encode(), value.encode()
    return b"\x00" + hpack_number(len(name), 7) + name + hpack_number(len(value), 7) + value


def h2_frame(kind, flags, stream, payload=b""):
    return struct.pack(">I", len(payload))[1:] + bytes([kind, flags]) + struct.pack(">I", stream) + payload


def proto_varint(value):
    out = bytearray()
    while True:
        out.append(value & 0x7F | (0x80 if value > 0x7F else 0))
        value >>= 7
        if not value:
            return bytes(out)


def read_varint(data, at):
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return value, at


def proto_text(text, number=1):
    data = text.encode()
    return proto_varint(number << 3 | 2) + proto_varint(len(data)) + data


def proto_text_field(payload, number=1):
    # The first string field with this number, or "" (protobuf leaves empty strings out altogether)
    at = 0
    while at < len(payload):
        key, at = read_varint(payload, at)
        kind = key & 7
        if kind == 0:
            _, at = read_varint(payload, at)
        elif kind == 1:
            at += 8
        elif kind == 5:
            at += 4
        elif kind == 2:
            size, at = read_varint(payload, at)
            if key >> 3 == number:
                return payload[at:at + size].decode("utf-8", "replace")
            at += size
        else:
            raise Problem("the emulator sent a reply this helper can't read")
    return ""


def read_exactly(sock, count):
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise Problem("the emulator closed the connection")
        data += chunk
    return data


def grpc_call(serial, method, message=b"", timeout=10):
    # One unary call to the emulator's controller over a bare HTTP/2 connection, so the helper needs
    # nothing outside the standard library. Returns the reply message's bytes
    port, token = control_port(serial)
    fields = [(":method", "POST"), (":scheme", "http"), (":authority", f"127.0.0.1:{port}"),
              (":path", f"/android.emulation.control.EmulatorController/{method}"),
              ("content-type", "application/grpc"), ("te", "trailers")]
    if token:
        fields.append(("authorization", f"Bearer {token}"))
    body = b"\x00" + struct.pack(">I", len(message)) + message
    out = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n" + h2_frame(4, 0, 0) + h2_frame(
        1, 4, 1, b"".join(hpack_literal(name, value) for name, value in fields))
    # 16 KB is the largest frame every server must take; the text is capped well under the flow window
    chunks = [body[at:at + 16384] for at in range(0, len(body), 16384)]
    for number, chunk in enumerate(chunks):
        out += h2_frame(0, 1 if number == len(chunks) - 1 else 0, 1, chunk)
    reply = b""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
            sock.sendall(out)
            while True:
                head = read_exactly(sock, 9)
                kind, flags = head[3], head[4]
                stream = struct.unpack(">I", head[5:])[0] & 0x7FFFFFFF
                payload = read_exactly(sock, int.from_bytes(head[:3], "big"))
                if kind == 4 and not flags & 1:
                    sock.sendall(h2_frame(4, 1, 0))
                elif kind == 6 and not flags & 1:
                    sock.sendall(h2_frame(6, 1, 0, payload))
                elif kind == 7:
                    raise Problem("the emulator ended the connection")
                elif stream == 1 and kind == 3:
                    raise Problem("the emulator refused the request")
                elif stream == 1 and kind == 0 and payload:
                    reply += payload
                    credit = struct.pack(">I", len(payload))
                    sock.sendall(h2_frame(8, 0, 0, credit) + h2_frame(8, 0, 1, credit))
                if stream == 1 and kind in (0, 1) and flags & 1:
                    break
    except OSError as error:
        raise Problem(f"couldn't reach the instance's control port: {error}")
    if len(reply) < 5:
        # Only the closing status came back, which is how a wrong token or a failed call looks
        raise Problem("the emulator turned the request down")
    return reply[5:5 + struct.unpack(">I", reply[1:5])[0]]


CLIPBOARD_LIMIT = 60000


def tool_get_clipboard(arguments):
    serial = resolve(arguments.get("instance"))
    text = proto_text_field(grpc_call(serial, "getClipboard"))
    return [text_content(text if text else "(the clipboard is empty)")]


def tool_set_clipboard(arguments):
    serial = resolve(arguments.get("instance"))
    text = arguments["text"]
    if len(text.encode()) > CLIPBOARD_LIMIT:
        raise Problem(f"that's too long for the clipboard tool; keep it under {CLIPBOARD_LIMIT // 1000} KB")
    grpc_call(serial, "setClipboard", proto_text(text))
    return [text_content("copied to the clipboard")]


def tool_clear_app_data(arguments):
    serial = resolve(arguments.get("instance"))
    return [text_content(adb(serial, "shell", "pm", "clear", arguments["package"]).strip())]


def permission_name(name):
    name = name.strip()
    return name if "." in name else "android.permission." + name.upper()


def pm(serial, *args):
    sdk = adb(serial, "shell", "getprop", "ro.build.version.sdk").strip()
    if sdk.isdigit() and int(sdk) < 23:
        raise Problem("Android before 6.0 grants every permission at install, so there is nothing to change")
    try:
        adb(serial, "shell", "pm", *args)
    except Problem as exc:
        # Android answers with a whole Java stack trace; the exception line is the part that says why
        reason = next((line.split(": ", 1)[1] for line in str(exc).splitlines()
                       if "Exception: " in line), str(exc).splitlines()[0])
        raise Problem(reason) from None


def tool_app_permissions(arguments):
    serial = resolve(arguments.get("instance"))
    package = arguments["package"]
    text = adb(serial, "shell", "dumpsys", "package", package)
    if f"Package [{package}]" not in text:
        raise Problem(f"{package} isn't installed")
    granted, denied, listing = {}, {}, False
    for line in text.splitlines():
        found = re.match(r"\s+([\w.]+): granted=(true|false)", line)
        if found:
            (granted if found.group(2) == "true" else denied)[found.group(1)] = True
            listing = False
        elif line.strip() == "grantedPermissions:":
            listing = True   # Android 4.1 lists granted ones under this heading instead
        elif listing and re.match(r"\s+[\w.]+$", line):
            granted[line.strip()] = True
        else:
            listing = False
    denied = [name for name in denied if name not in granted]
    lines = ["Granted:"] + ([f"  {name}" for name in sorted(granted)] or ["  none"])
    lines += ["Not granted:"] + ([f"  {name}" for name in sorted(denied)] or ["  none"])
    return [text_content("\n".join(lines))]


def tool_grant_permission(arguments):
    serial = resolve(arguments.get("instance"))
    name = permission_name(arguments["permission"])
    pm(serial, "grant", arguments["package"], name)
    return [text_content(f"granted {name} to {arguments['package']}")]


def tool_revoke_permission(arguments):
    serial = resolve(arguments.get("instance"))
    name = permission_name(arguments["permission"])
    pm(serial, "revoke", arguments["package"], name)
    return [text_content(f"took {name} back from {arguments['package']}")]


def tool_push_file(arguments):
    serial = resolve(arguments.get("instance"))
    adb(serial, "push", arguments["path"], arguments["destination"])
    return [text_content(f"copied to {arguments['destination']}")]


def tool_pull_file(arguments):
    serial = resolve(arguments.get("instance"))
    destination = arguments.get("destination") or tempfile.gettempdir()
    adb(serial, "pull", arguments["path"], destination)
    return [text_content(f"copied to {destination}")]


def tool_rotate(arguments):
    serial = resolve(arguments.get("instance"))
    turns = {"portrait": "0", "landscape": "1", "reverse portrait": "2", "reverse landscape": "3"}
    wanted = arguments["orientation"].lower()
    if wanted not in turns:
        raise Problem("orientation must be one of: " + ", ".join(turns))
    adb(serial, "shell", "settings", "put", "system", "accelerometer_rotation", "0")
    adb(serial, "shell", "settings", "put", "system", "user_rotation", turns[wanted])
    return [text_content(f"rotated to {wanted}")]


def tool_logcat(arguments):
    serial = resolve(arguments.get("instance"))
    return [text_content(adb(serial, "logcat", "-d", "-t", str(arguments.get("lines", 200))))]


def tool_adb(arguments):
    serial = resolve(arguments.get("instance"))
    return [text_content(adb(serial, *arguments["args"]).strip())]


INSTANCE_PROPERTY = {"instance": {"type": "string", "description": "A name or id from list_instances. "
                                                                    "Leave out when only one is running."}}
TOOLS = [
    {"name": "list_instances", "description": "List Androidbox instances and whether each is running.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "screenshot", "description": "Take a screenshot of an instance's screen.",
     "inputSchema": {"type": "object", "properties": INSTANCE_PROPERTY}},
    {"name": "read_screen", "description": "List the text, labels and tap targets currently on screen.",
     "inputSchema": {"type": "object", "properties": INSTANCE_PROPERTY}},
    {"name": "ui_tree", "description": "The raw accessibility tree of the screen as XML, for when read_screen "
                                       "leaves something out.",
     "inputSchema": {"type": "object", "properties": INSTANCE_PROPERTY}},
    {"name": "wait_for_text", "description": "Wait until text shows up on screen, or with gone set, until it "
                                             "disappears. Fails when the timeout runs out.",
     "inputSchema": {"type": "object", "required": ["text"], "properties": {
         **INSTANCE_PROPERTY, "text": {"type": "string"}, "gone": {"type": "boolean"},
         "timeout": {"type": "integer", "description": "Seconds to wait, up to 120. Defaults to 20."}}}},
    {"name": "screen_record", "description": "Record the screen as an MP4 for a few seconds and save it on "
                                             "this PC. Returns where.",
     "inputSchema": {"type": "object", "properties": {
         **INSTANCE_PROPERTY, "seconds": {"type": "integer", "description": "Up to 60. Defaults to 10."},
         "path": {"type": "string", "description": "Where to save it. Defaults to the temp folder."}}}},
    {"name": "tap", "description": "Tap a point on the screen.",
     "inputSchema": {"type": "object", "required": ["x", "y"], "properties": {
         **INSTANCE_PROPERTY, "x": {"type": "integer"}, "y": {"type": "integer"}}}},
    {"name": "tap_text", "description": "Tap whatever on screen contains this text or accessibility label.",
     "inputSchema": {"type": "object", "required": ["text"], "properties": {
         **INSTANCE_PROPERTY, "text": {"type": "string"}}}},
    {"name": "swipe", "description": "Swipe from one point to another.",
     "inputSchema": {"type": "object", "required": ["x1", "y1", "x2", "y2"], "properties": {
         **INSTANCE_PROPERTY, "x1": {"type": "integer"}, "y1": {"type": "integer"}, "x2": {"type": "integer"},
         "y2": {"type": "integer"}, "ms": {"type": "integer", "description": "How long the swipe takes."}}}},
    {"name": "type_text", "description": "Type text into the focused field. Non-Latin text and emoji need the Androidbox helper installed on the instance.",
     "inputSchema": {"type": "object", "required": ["text"], "properties": {
         **INSTANCE_PROPERTY, "text": {"type": "string"}}}},
    {"name": "key", "description": "Send a key: BACK, HOME, ENTER, MENU, RECENTS, POWER, DELETE, or any "
                                   "KEYCODE_* name.",
     "inputSchema": {"type": "object", "required": ["key"], "properties": {
         **INSTANCE_PROPERTY, "key": {"type": "string"}}}},
    {"name": "install_apk", "description": "Install an APK file.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         **INSTANCE_PROPERTY, "path": {"type": "string"}}}},
    {"name": "launch_app", "description": "Launch an app by its package name.",
     "inputSchema": {"type": "object", "required": ["package"], "properties": {
         **INSTANCE_PROPERTY, "package": {"type": "string"}}}},
    {"name": "stop_app", "description": "Force-stop an app by its package name.",
     "inputSchema": {"type": "object", "required": ["package"], "properties": {
         **INSTANCE_PROPERTY, "package": {"type": "string"}}}},
    {"name": "list_apps", "description": "List installed package names. Only apps the user installed unless "
                                         "system is set.",
     "inputSchema": {"type": "object", "properties": {**INSTANCE_PROPERTY, "system": {"type": "boolean"}}}},
    {"name": "current_app", "description": "The window that has focus right now, which names the app in front.",
     "inputSchema": {"type": "object", "properties": INSTANCE_PROPERTY}},
    {"name": "wait_for_app", "description": "Wait until an app (by package name) is the one in front.",
     "inputSchema": {"type": "object", "required": ["package"], "properties": {
         **INSTANCE_PROPERTY, "package": {"type": "string"},
         "timeout": {"type": "integer", "description": "Seconds to wait, up to 120. Defaults to 20."}}}},
    {"name": "open_url", "description": "Open a web address (or any link an app handles) on the device.",
     "inputSchema": {"type": "object", "required": ["url"], "properties": {
         **INSTANCE_PROPERTY, "url": {"type": "string"}}}},
    {"name": "get_clipboard", "description": "Read the text on the instance's clipboard, for example after "
                                             "an app's copy button. Androidbox instances only, not phones.",
     "inputSchema": {"type": "object", "properties": INSTANCE_PROPERTY}},
    {"name": "set_clipboard", "description": "Put text on the instance's clipboard, ready to paste into an app. "
                                             "Faster than type_text for long text. Androidbox instances only.",
     "inputSchema": {"type": "object", "required": ["text"], "properties": {
         **INSTANCE_PROPERTY, "text": {"type": "string"}}}},
    {"name": "clear_app_data", "description": "Wipe an app's data and cache, as if freshly installed. "
                                              "Destroys its saved state, so only when asked.",
     "inputSchema": {"type": "object", "required": ["package"], "properties": {
         **INSTANCE_PROPERTY, "package": {"type": "string"}}}},
    {"name": "app_permissions", "description": "List the permissions an app has been granted and the ones it "
                                               "asked for but doesn't have.",
     "inputSchema": {"type": "object", "required": ["package"], "properties": {
         **INSTANCE_PROPERTY, "package": {"type": "string"}}}},
    {"name": "grant_permission", "description": "Grant an app a runtime permission without the Android prompt, "
                                                "for example CAMERA or android.permission.POST_NOTIFICATIONS. Android 6 and newer.",
     "inputSchema": {"type": "object", "required": ["package", "permission"], "properties": {
         **INSTANCE_PROPERTY, "package": {"type": "string"}, "permission": {"type": "string"}}}},
    {"name": "revoke_permission", "description": "Take a runtime permission back from an app, to test how it "
                                                 "copes. Android may stop the app when you do.",
     "inputSchema": {"type": "object", "required": ["package", "permission"], "properties": {
         **INSTANCE_PROPERTY, "package": {"type": "string"}, "permission": {"type": "string"}}}},
    {"name": "push_file", "description": "Copy a file from this PC onto the device, for example into "
                                         "/sdcard/Download/.",
     "inputSchema": {"type": "object", "required": ["path", "destination"], "properties": {
         **INSTANCE_PROPERTY, "path": {"type": "string", "description": "A file on this PC."},
         "destination": {"type": "string", "description": "A path on the device."}}}},
    {"name": "pull_file", "description": "Copy a file from the device to this PC.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         **INSTANCE_PROPERTY, "path": {"type": "string", "description": "A path on the device."},
         "destination": {"type": "string", "description": "Where to save it on this PC. Defaults to the temp folder."}}}},
    {"name": "rotate", "description": "Turn the screen: portrait, landscape, reverse portrait or reverse landscape.",
     "inputSchema": {"type": "object", "required": ["orientation"], "properties": {
         **INSTANCE_PROPERTY, "orientation": {"type": "string"}}}},
    {"name": "logcat", "description": "Read the last lines of the device log.",
     "inputSchema": {"type": "object", "properties": {
         **INSTANCE_PROPERTY, "lines": {"type": "integer"}}}},
    {"name": "adb", "description": "Last resort: a raw adb command against the instance, for what the other "
                                   "tools don't cover. Already pointed at Androidbox's adb server.",
     "inputSchema": {"type": "object", "required": ["args"], "properties": {
         **INSTANCE_PROPERTY, "args": {"type": "array", "items": {"type": "string"}}}}},
]
DISPATCH = {
    "list_instances": tool_list_instances, "screenshot": tool_screenshot, "read_screen": tool_read_screen,
    "ui_tree": tool_ui_tree, "wait_for_text": tool_wait_for_text, "screen_record": tool_screen_record,
    "tap": tool_tap, "tap_text": tool_tap_text, "swipe": tool_swipe, "type_text": tool_type_text, "key": tool_key,
    "install_apk": tool_install_apk, "launch_app": tool_launch_app, "stop_app": tool_stop_app,
    "list_apps": tool_list_apps, "current_app": tool_current_app, "wait_for_app": tool_wait_for_app, "open_url": tool_open_url,
    "get_clipboard": tool_get_clipboard, "set_clipboard": tool_set_clipboard,
    "clear_app_data": tool_clear_app_data, "push_file": tool_push_file, "pull_file": tool_pull_file,
    "app_permissions": tool_app_permissions, "grant_permission": tool_grant_permission,
    "revoke_permission": tool_revoke_permission,
    "rotate": tool_rotate, "logcat": tool_logcat, "adb": tool_adb,
}


INSTRUCTIONS = ("These tools drive the Android phones that Androidbox runs on this PC. Use them instead of running adb "
                "yourself: Androidbox keeps its own adb server on port {ADB_SERVER_PORT}, so a plain `adb devices` "
                "shows none of its instances. Start with list_instances, then read_screen (text and tap targets) "
                "before falling back to screenshot, and use tap_text, wait_for_text and install_apk/launch_app "
                "rather than guessing coordinates or shelling out. The adb tool is only for what the others don't "
                "cover. If an instance is off, ask the user to start it from the Androidbox window.")


def respond(id_, result):
    print(json.dumps({"jsonrpc": "2.0", "id": id_, "result": result}), flush=True)


def mcp_server():
    # Line-delimited JSON-RPC 2.0, per the MCP stdio transport: no response to a notification (no "id")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue
        method, has_id, id_ = request.get("method"), "id" in request, request.get("id")
        params = request.get("params") or {}
        if method == "initialize":
            respond(id_, {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                          "capabilities": {"tools": {}}, "serverInfo": {"name": "androidbox", "version": "1.0"},
                          "instructions": INSTRUCTIONS})
        elif method == "tools/list":
            respond(id_, {"tools": TOOLS})
        elif method == "tools/call":
            handler = DISPATCH.get(params.get("name"))
            try:
                if not handler:
                    raise Problem(f"unknown tool: {params.get('name')}")
                if not allowed():
                    raise Problem("Claude Code access is off. Turn on 'Let Claude Code control Android' "
                                  "in Androidbox")
                if not ADB.exists():
                    raise Problem("Androidbox hasn't set up its Android tools yet. Open Androidbox first")
                respond(id_, {"content": handler(params.get("arguments") or {}), "isError": False})
            except Problem as exc:
                respond(id_, {"content": [text_content(str(exc))], "isError": True})
            except Exception as exc:
                respond(id_, {"content": [text_content(f"error: {exc}")], "isError": True})
        elif method == "ping" and has_id:
            respond(id_, {})
        elif has_id and method != "notifications/initialized":
            print(json.dumps({"jsonrpc": "2.0", "id": id_,
                              "error": {"code": -32601, "message": f"method not found: {method}"}}), flush=True)


def run(command, arguments):
    if not allowed():
        raise Problem("Claude Code access is off. Turn on 'Let Claude Code control Android' in Androidbox")
    if not ADB.exists():
        raise Problem("Androidbox hasn't set up its Android tools yet. Open Androidbox first")
    if command == "list":
        running = online(fresh=True)
        for item in instances():
            print(f"{item['name']}\t{item['id']}\t{item['serial']}\t{'running' if item['serial'] in running else 'off'}")
        return
    serial = pick(arguments)
    if command == "shot":
        target = Path(arguments[0] if arguments else "androidbox-shot.png").resolve()
        target.write_bytes(screenshot(serial))
        print(target)
    elif command == "ui":
        for node in screen_nodes(serial):
            if node["text"] or node["desc"] or node["clickable"]:
                label = node["text"] or node["desc"] or node["id"]
                print(f"{'*' if node['clickable'] else ' '} {node['class']:<14} {label!r:<40} {node['center']}")
    elif command == "tap" and len(arguments) == 2:
        adb(serial, "shell", "input", "tap", *arguments)
    elif command == "tap-text" and arguments:
        wanted = arguments[0].lower()
        matches = [n for n in screen_nodes(serial) if wanted in (n["text"] + " " + n["desc"]).lower()]
        if not matches:
            raise Problem(f"nothing on screen says {arguments[0]!r}")
        adb(serial, "shell", "input", "tap", *map(str, matches[0]["center"]))
    elif command == "swipe" and len(arguments) in (4, 5):
        adb(serial, "shell", "input", "swipe", *arguments)
    elif command == "text" and arguments:
        adb(serial, "shell", "input", "text", shell_quote(arguments[0].replace(" ", "%s")))
    elif command == "key" and arguments:
        adb(serial, "shell", "input", "keyevent", KEYS.get(arguments[0].upper(), arguments[0]))
    elif command == "install" and arguments:
        print(adb(serial, "install", "-r", arguments[0]).strip())
    elif command == "launch" and arguments:
        adb(serial, "shell", "monkey", "-p", arguments[0], "-c", "android.intent.category.LAUNCHER", "1")
    elif command == "stop-app" and arguments:
        adb(serial, "shell", "am", "force-stop", arguments[0])
    elif command == "logcat":
        print(adb(serial, "logcat", "-d", "-t", arguments[0] if arguments else "200"))
    elif command == "adb":
        print(adb(serial, *(arguments[1:] if arguments[:1] == ["--"] else arguments)).strip())
    else:
        raise Problem(f"unknown or incomplete command: {command}")


def main():
    # Windows consoles default to cp1252, which can't print Persian, Arabic, CJK or emoji labels from the screen
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    if len(sys.argv) < 2:
        fail("commands: list shot ui tap tap-text swipe text key install launch stop-app logcat adb mcp")
    command, arguments = sys.argv[1], sys.argv[2:]
    if command == "mcp":
        mcp_server()
        return
    try:
        run(command, arguments)
    except Problem as exc:
        fail(str(exc))


main()
'''


def enable():
    from . import emulator, instances
    FOLDER.mkdir(parents=True, exist_ok=True)
    TOOL.write_text(TOOL_TEXT.replace("{CONSOLE_PORTS}", repr(list(instances.CONSOLE_PORTS)))
                    .replace("{ADB_SERVER_PORT}", emulator.ADB_SERVER_PORT)
                    .replace("{HOME_LINE}", HOME_LINE), encoding="utf-8")
    GUIDE.write_text(GUIDE_TEXT.replace('python "{tool}"', f'{PYTHON} "{{tool}}"').format(tool=TOOL),
                     encoding="utf-8")
    threading.Thread(target=register, daemon=True).start()


def disable():
    shutil.rmtree(FOLDER, ignore_errors=True)
    threading.Thread(target=unregister, daemon=True).start()


CONFIG = Path.home() / ".claude.json"
DESKTOP_CONFIG = (Path(os.environ["APPDATA"]) if os.environ.get("APPDATA") else
                  Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")) / "Claude" / "claude_desktop_config.json"
SKILL = Path.home() / ".claude" / "skills" / "androidbox" / "SKILL.md"
SKILL_TEXT = """---
name: androidbox
description: Use for anything on an Android phone, emulator or app on this PC - testing or debugging an app, taking screenshots, tapping, typing, installing an APK, reading logcat. Androidbox runs the phones; use its MCP tools, not raw adb.
---

Androidbox runs Android instances on this PC with a private adb server (port {port}), so plain `adb devices`
shows nothing. Use the `androidbox` MCP tools (mcp__androidbox__*): list_instances, read_screen, screenshot,
tap_text, tap, swipe, type_text, key, wait_for_text, wait_for_app, install_apk, launch_app, stop_app, list_apps, current_app, open_url,
get_clipboard, set_clipboard, clear_app_data, app_permissions, grant_permission, revoke_permission, push_file, pull_file, rotate, logcat, screen_record.
Prefer read_screen over screenshot, and tap_text over tapping coordinates. If the tools are missing, check
`/mcp`; if the user's instance is off, ask them to start it from the Androidbox window. From a shell, the same
helper works: `python "{tool}" list`.
"""


def python_command():
    """A python that can run the helper: the one Androidbox runs on from source, else whatever is on PATH.
    A bare `python` is no good, it can be the Microsoft Store stub that opens a store page instead of running."""
    if not getattr(sys, "frozen", False):
        console = Path(sys.executable).with_name("python.exe")
        return str(console if console.exists() else sys.executable)
    for name in ("python", "py") if os.name == "nt" else ("python3", "python"):
        found = shutil.which(name)
        if found and "WindowsApps" not in found:
            return found
    return "python"


def edit_config(change, path=None):
    """Claude Code keeps user-scope MCP servers in ~/.claude.json. Editing it directly is the fallback for when
    the `claude` command isn't on PATH, as with the desktop app, so registration doesn't depend on it."""
    try:
        path = path or CONFIG
        existed = path.exists()
        data = json.loads(path.read_text(encoding="utf-8")) if existed else {}
        before = json.dumps(data.get("mcpServers") or {}, sort_keys=True)
        servers = data.setdefault("mcpServers", {})
        change(servers)
        if json.dumps(servers, sort_keys=True) == before or not (existed or servers):
            # Nothing to change. Claude Code rewrites this file itself, so it is only touched when it has to
            # be, and taking an entry out never creates a config file that wasn't there
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".androidbox.tmp")
        temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
        temporary.replace(path)
        return True
    except (OSError, ValueError, AttributeError):
        return False


def mcp_command(*arguments):
    """Runs `claude mcp ...`; False when Claude Code isn't installed or the command failed, in which case the
    guide still shows how to register by hand."""
    claude = shutil.which("claude")
    if not claude:
        return False
    try:
        return subprocess.run([claude, "mcp", *arguments], capture_output=True, timeout=60,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def plugin_installed():
    """The Androidbox plugin brings its own server and skill, so registering ours as well would double them."""
    try:
        return "androidbox@" in (Path.home() / ".claude" / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")
    except OSError:
        return False


def forget_old_name():
    """1.9.0 and 1.9.1 registered themselves as `droidcore`; drop that so the tools aren't doubled."""
    edit_config(lambda servers: servers.pop("droidcore", None))
    if DESKTOP_CONFIG.exists():
        edit_config(lambda servers: servers.pop("droidcore", None), DESKTOP_CONFIG)
    shutil.rmtree(Path.home() / ".claude" / "skills" / "droidcore", ignore_errors=True)


def register():
    forget_old_name()
    if plugin_installed():
        unregister()
        return True
    entry = {"type": "stdio", "command": python_command(), "args": [str(TOOL), "mcp"], "env": {}}
    # Written either way, so it lands even when the claude command is missing or fails
    done = edit_config(lambda servers: servers.__setitem__("androidbox", entry))
    if DESKTOP_CONFIG.parent.exists():
        edit_config(lambda servers: servers.__setitem__("androidbox", {k: v for k, v in entry.items() if k != "type"}),
                    DESKTOP_CONFIG)
    try:
        SKILL.parent.mkdir(parents=True, exist_ok=True)
        from . import emulator
        SKILL.write_text(SKILL_TEXT.replace('python "{tool}"', f'{PYTHON} "{{tool}}"')
                         .format(port=emulator.ADB_SERVER_PORT, tool=TOOL), encoding="utf-8")
    except OSError:
        pass
    return done or (mcp_command("remove", "--scope", "user", "androidbox")
                    and mcp_command("add", "--scope", "user", "androidbox", "--", python_command(), str(TOOL), "mcp"))


def registered():
    try:
        return "androidbox" in json.loads(CONFIG.read_text(encoding="utf-8")).get("mcpServers", {})
    except (OSError, ValueError, AttributeError):
        return False


def unregister():
    edit_config(lambda servers: servers.pop("androidbox", None), DESKTOP_CONFIG) if DESKTOP_CONFIG.exists() else None
    shutil.rmtree(SKILL.parent, ignore_errors=True)
    edit_config(lambda servers: servers.pop("androidbox", None))
    return mcp_command("remove", "--scope", "user", "androidbox")
