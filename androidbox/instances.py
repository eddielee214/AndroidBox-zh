import contextlib
import json
import os
import shutil
import re
import stat
import subprocess
import time
import uuid
import zipfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from . import camfeed, installer, native, paths, system

CONSOLE_PORTS = [5580, 5582, 5584, 5578, 5576, 5574, 5572, 5570, 5568, 5566, 5564, 5562, 5560, 5558, 5556, 5554]
GRPC_BASE = 8554
FRAME_RATES = (60, 90, 120, 144, 240)
DISK_SIZES = (16, 32, 64, 128)
CPU_LIMITS = (10, 25, 40, 50, 60, 75, 90)
# What the emulator's -gpu option takes. Hardware is the fast one, the others are there for GPUs that crash it
GPU_MODES = {"host": "显卡", "auto": "自动", "swangle": "软件(慢)"}
DEFAULT_GPU = "host"
BACKUP_SKIPS = {"snapshots", "hardware-qemu.ini.lock", "multiinstance.lock", "hardware-qemu.ini",
                "emu-launch-params.txt"}
CHUNK = 1 << 22
# The emulator's .ini files take the path separator of the system they were written on
SEP = os.sep

# Shown instead of the preset names, which stay in English because instances store them
RESOLUTION_NAMES = {"Phone": "手机", "Phone (light)": "手机(低配)", "Phone (tall)": "手机(长屏)", "Tablet": "平板",
                    "Tablet (light)": "平板(低配)", "Tablet (QHD)": "平板(2K)", "Custom": "自定义"}


def display_name(preset):
    return RESOLUTION_NAMES.get(preset, preset)


RESOLUTIONS = {
    "Phone": (1080, 1920, 420),
    "Phone (light)": (720, 1280, 320),
    "Phone (tall)": (1080, 2400, 420),
    "Tablet": (1920, 1080, 240),
    "Tablet (light)": (1600, 900, 240),
    "Tablet (QHD)": (2560, 1440, 320),
    "OUYA": (1920, 1080, 320),
    "GameStick": (1280, 720, 213),
}
# What to emulate: the label, then the emulator's -netspeed and -netdelay names

def webcams():
    """The PC's cameras as the emulator lists them: (port, name), such as ("webcam0", "OBS Virtual Camera"). Asked
    every time, because cameras come and go: OBS's only exists while its virtual camera is started"""
    try:
        result = subprocess.run([str(paths.EMULATOR), "-webcam-list"], capture_output=True, text=True,
                                timeout=20, encoding="utf-8", errors="replace", **native.quiet_options())
    except (OSError, subprocess.SubprocessError):
        return []
    found, seen = [], {}
    output = result.stdout + result.stderr
    listed = [(port, name) for name, port in re.findall(r"Camera '(.*)' .*?'(webcam\d+)'", output)]
    if native.WINDOWS:
        listed = camfeed.named(listed, output, camfeed.directshow())
    for port, name in listed:
        seen[name] = seen.get(name, 0) + 1
        found.append((port, name if seen[name] == 1 else f"{name} ({seen[name]})"))
    return found


def camera_names():
    """What the camera lists in Settings offer: the emulator's webcams, and those Androidbox feeds it itself"""
    found = webcams()
    return [name for _, name in found] + camfeed.fed(found)


def camera_hardware(instance, cameras):
    """What Android's front and back cameras are, as hw.camera.front and hw.camera.back take it. A camera chosen by
    name that isn't there becomes the emulator's drawn one, never another of the PC's cameras: someone who chose OBS
    must not find their real webcam live because OBS wasn't started"""
    if not instance.camera:
        return "none", "none"
    ports = {name: port for port, name in cameras}
    every = [port for port, _ in cameras] or ["webcam0"]
    front = ports.get(instance.front_camera, "emulated") if instance.front_camera else None
    back = ports.get(instance.back_camera, "emulated") if instance.back_camera else None
    # Automatic takes a camera the other side didn't ask for, when there is one
    front = front or next((port for port in every if port != back), every[0])
    back = back or next((port for port in every if port != front), every[0])
    return front, back


def parse_proxy(text):
    """(kind, host, port, user, password) for a proxy typed in any of the spellings providers use, with kind
    "http" or "socks" (SOCKS4/5, with or without a socks5h:// name resolution suffix), or None if it's blank or
    makes no sense. Without a scheme it's taken as HTTP, which is all a bare host:port can mean."""
    text = (text or "").strip()
    if not text:
        return None
    kind = "http"
    if "://" in text:
        scheme, text = text.split("://", 1)
        scheme = scheme.lower()
        if scheme in ("socks", "socks5", "socks5h"):
            kind = "socks"
        elif scheme not in ("http", "https"):
            return None
    text = text.rstrip("/")
    user = password = ""
    if "@" in text:
        login, _, text = text.rpartition("@")
        user, _, password = login.partition(":")
    else:
        parts = text.split(":")
        if len(parts) >= 4 and parts[1].isdigit():
            # host:port:user:pass, the password may itself hold colons
            text, user, password = f"{parts[0]}:{parts[1]}", parts[2], ":".join(parts[3:])
        elif len(parts) >= 4 and parts[-1].isdigit():
            # user:pass:host:port
            text, user, password = f"{parts[-2]}:{parts[-1]}", parts[0], ":".join(parts[1:-2])
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit() or not 0 < int(port) < 65536:
        return None
    return kind, host.strip("[]"), int(port), user, password


def proxy_argument(text):
    """What the emulator's -http-proxy wants: http://[user:pass@]host:port. A SOCKS proxy has no such spelling,
    the emulator runs a relay for it instead, so this is "" for one."""
    proxy = parse_proxy(text)
    if not proxy or proxy[0] != "http":
        return ""
    _, host, port, user, password = proxy
    return f"http://{user}:{password}@{host}:{port}" if user else f"http://{host}:{port}"


def phone_argument(text):
    """What the emulator's -phone-number wants: the digits of a number typed with or without a +, spaces, dashes
    or brackets. Empty when it isn't a plausible number (E.164 allows 15 digits at most)"""
    text = str(text or "").strip()
    digits = "".join(character for character in text if character.isdigit())
    if not 5 <= len(digits) <= 15 or any(not (character.isdigit() or character in "+ -().") for character in text):
        return ""
    return digits


# The SIM the emulated modem reads on Android 12 and newer images, which ignores -phone-number
SIM_PROFILE = Path("data", "misc", "modem_simulator", "iccprofile_for_sim0.xml")
# A well-known carrier's (MCC, MNC) for each country calling code, so a SIM with a number from that country reports
# that country and carrier. +1 isn't here: it is the US and Canada at once, and the image's own SIM is American
COUNTRY_SIMS = {
    "7": ("250", "01"), "20": ("602", "01"), "27": ("655", "01"), "30": ("202", "01"), "31": ("204", "08"),
    "32": ("206", "01"), "33": ("208", "01"), "34": ("214", "07"), "36": ("216", "01"), "39": ("222", "01"),
    "40": ("226", "01"), "41": ("228", "01"), "43": ("232", "01"), "44": ("234", "10"), "45": ("238", "01"),
    "46": ("240", "01"), "47": ("242", "01"), "48": ("260", "02"), "49": ("262", "01"), "51": ("716", "10"),
    "52": ("334", "020"), "54": ("722", "310"), "55": ("724", "05"), "56": ("730", "01"), "57": ("732", "101"),
    "58": ("734", "04"), "60": ("502", "12"), "61": ("505", "01"), "62": ("510", "10"), "63": ("515", "02"),
    "64": ("530", "01"), "65": ("525", "01"), "66": ("520", "01"), "81": ("440", "10"), "82": ("450", "05"),
    "84": ("452", "04"), "86": ("460", "00"), "90": ("286", "01"), "91": ("404", "10"), "92": ("410", "01"),
    "212": ("604", "00"), "234": ("621", "30"), "254": ("639", "02"), "351": ("268", "06"), "353": ("272", "01"),
    "358": ("244", "05"), "380": ("255", "01"), "420": ("230", "01"), "852": ("454", "00"), "880": ("470", "01"),
    "886": ("466", "92"), "966": ("420", "01"), "971": ("424", "02"), "972": ("425", "01"),
}


def country_sim(digits):
    """(calling code, MCC, MNC) of the carrier for the country a number starts with, or None"""
    for length in (3, 2, 1):
        if digits[:length] in COUNTRY_SIMS:
            return (digits[:length], *COUNTRY_SIMS[digits[:length]])
    return None


def swap_nibbles(digits):
    padded = digits + "F" * (len(digits) % 2)
    return "".join(padded[i + 1] + padded[i] for i in range(0, len(padded), 2))


def sim_profile_with_country(profile, digits):
    """The profile's SIM identity (IMSI, ICCID and the length of the network code) moved to the carrier of the
    country the number is from. Unchanged for a country that isn't known, or a profile that lacks one of the parts"""
    sim = country_sim(digits)
    iccid = re.search(r'(<EF name="EF_ICCID".*?<SIMIO cmd="B0" [^>]*>144,0,)([0-9A-Fa-f]{20})(</SIMIO>)', profile, re.S)
    length = re.search(r'(<EF name="EF_AD".*?<SIMIO cmd="B0" [^>]*>144,0,[0-9A-Fa-f]{6})([0-9A-Fa-f]{2})(</SIMIO>)',
                       profile, re.S)
    if not (sim and iccid and length and "<CIMI>" in profile and "<CCID>" in profile):
        return profile
    code, mcc, mnc = sim
    new_iccid = ("89" + code + "6000000000133897")[:20]
    profile = re.sub(r"<CIMI>\d+</CIMI>", f"<CIMI>{(mcc + mnc).ljust(15, '0')}</CIMI>", profile)
    profile = re.sub(r"<CCID>\d+</CCID>", f"<CCID>{new_iccid}</CCID>", profile)
    profile = profile[:iccid.start(2)] + swap_nibbles(new_iccid) + profile[iccid.end(2):]
    length = re.search(r'(<EF name="EF_AD".*?<SIMIO cmd="B0" [^>]*>144,0,[0-9A-Fa-f]{6})([0-9A-Fa-f]{2})(</SIMIO>)',
                       profile, re.S)
    return profile[:length.start(2)] + f"{len(mnc):02X}" + profile[length.end(2):]


MSISDN_RECORD = re.compile(r'(<EF name="EF_MSISDN".*?<SIMIO cmd="B2" p1="1" p2="4" p3=")([0-9A-Fa-f]+)'
                           r'(" data="">144,0,)([0-9A-Fa-f]+)(</SIMIO>)', re.S)


def sim_profile_with_number(profile, number):
    """The SIM profile with its phone number (EF_MSISDN) replaced, or None when the profile has no such record.
    The record is a name field, then the number as BCD digits (nibbles swapped, F-padded) behind a length byte and
    0x91 for an international number"""
    digits = phone_argument(number)
    found = MSISDN_RECORD.search(profile)
    if not digits or not found:
        return None
    size = int(found.group(2), 16)
    name = found.group(4)[:max(size - 14, 0) * 2]
    bcd = swap_nibbles(digits)
    record = name + f"{1 + len(bcd) // 2:02X}91" + bcd.ljust(20, "F") + "FFFF"
    if len(record) != size * 2:
        return None
    profile = profile[:found.start(4)] + record + profile[found.end(4):]
    return sim_profile_with_country(profile, digits)


def effective_proxy(text):
    """parse_proxy, except an http:// or bare proxy that actually speaks SOCKS5 comes back as "socks"."""
    from . import socks_relay
    proxy = parse_proxy(text)
    if proxy and proxy[0] == "http" and socks_relay.speaks_socks5(proxy[1], proxy[2]):
        return ("socks", *proxy[1:])
    return proxy


def test_proxy(text):
    """(ok, message) for a proxy as typed in Settings, without starting Android"""
    from . import socks_relay
    proxy = effective_proxy(text)
    if not text.strip():
        return False, "请先填写代理"
    if not proxy:
        return False, "这看起来不像代理地址 试试 主机:端口 或 socks5://用户名:密码@主机:端口"
    return socks_relay.check(*proxy)


def hardware_warnings(instance, everyone, host_megabytes, free_gb, reserved=4096):
    """Plain-language notes about settings that are likely to make Windows or Android struggle. Empty when
    nothing looks off"""
    notes = []
    others = [other for other in everyone if other.id != instance.id]
    total = instance.ram + sum(other.ram for other in others)
    if others and total > host_megabytes - reserved:
        notes.append(f"所有实例合计设置了 {total / 1024:.0f} GB 内存 而这台电脑只有 {host_megabytes / 1024:.0f} GB 同时运行它们可能让系统变慢 或者导致 Android 被关闭 请调低其中一些 或者少开几个")
    if free_gb < 10:
        notes.append(f"这个实例所在的磁盘只剩 {free_gb:.0f} GB 可用空间 Android 需要空间增长 磁盘满了就会停止运行 请清理一些空间 或者把实例移到别的磁盘")
    return notes


def proxy_label(text):
    """The proxy as it can safely be shared, with any login hidden"""
    proxy = parse_proxy(text)
    if not proxy:
        # Text that isn't a proxy can still hold a login, and it is exactly what a bug report needs to show
        text = (text or "").strip()
        if "@" in text:
            return re.sub(r"^((?:[A-Za-z][A-Za-z0-9+.-]*://)?).*@", r"\1***@", text)
        if text.count(":") >= 3:
            return "(不是代理地址 可能包含登录信息 已隐藏)"
        return text
    kind, host, port, user, _ = proxy
    return f"{'socks5' if kind == 'socks' else 'http'}://{'***@' if user else ''}{host}:{port}"


NETWORK_PROFILES = {
    "": ("你的网络", "full", "none"),
    "lte": ("4G", "lte", "none"),
    "umts": ("3G", "umts", "umts"),
    "edge": ("慢(EDGE)", "edge", "edge"),
    "gprs": ("很慢(GPRS)", "gprs", "gprs"),
}
SIZE_LIMITS = {"width": (320, 3840), "height": (320, 3840), "density": (120, 640)}
LEGACY_SDCARD = "1024M"

HARDWARE = {
    "avd.ini.encoding": "UTF-8",
    "hw.gpu.enabled": "yes",
    "hw.keyboard": "yes",
    "hw.mainKeys": "no",
    "hw.sdCard": "no",
    "hw.audioInput": "yes",
    "fastboot.forceColdBoot": "no",
    "showDeviceFrame": "no",
    "skin.path": "_no_skin",
}


@dataclass
class Instance:
    id: str
    name: str
    slot: int
    cores: int = 4
    ram: int = 4096
    width: int = 1080
    height: int = 1920
    density: int = 420
    fps: int = 60
    api: str = installer.DEFAULT_API
    camera: bool = False
    # The PC camera each of Android's two uses, by the name the emulator lists. Empty means automatic
    front_camera: str = ""
    back_camera: str = ""
    block_ads: bool = True
    eco: bool = False
    disk: int = 16
    gpu: str = DEFAULT_GPU
    muted: bool = False
    # The volume of the phone's sound on this PC, 0 to 15, for a real phone whose sound plays here
    pc_volume: int = 15
    autostart: bool = False
    # Saves Android's state when it stops and resumes from it on the next start. Off means every start is a full
    # boot and nothing is saved on the way out
    quick_boot: bool = True
    # A change to storage only takes effect on a fresh data partition, so the next start erases the old one
    wipe_next: bool = False
    # Where this instance's files live. Empty means the default folder, inside Androidbox's own data
    storage_path: str = ""
    # A proxy for all of this instance's network traffic: HTTP (host:port, http://user:pass@host:port) or SOCKS5
    # (socks5://user:pass@host:port)
    proxy: str = ""
    # The number the emulated SIM reports, as the emulator's -phone-number takes it. Empty means the emulator's own
    phone_number: str = ""
    # The network quality to emulate, a key of NETWORK_PROFILES. Empty means the PC's own connection
    network: str = ""
    # A game, by package name, that Androidbox opens again whenever it stops running
    keep_running: str = ""
    # Times of day, as HH:MM, when Androidbox starts and stops this instance by itself
    start_at: str = ""
    stop_at: str = ""
    # A real phone's adb serial (a USB serial number, or host:port over Wi-Fi). Set means this instance is that
    # phone, mirrored, rather than an emulator
    device: str = ""
    # A real phone over Wi-Fi: its own serial number, which finds it again when its address and port change
    phone_serial: str = ""
    # A real phone only: its game runs on a separate virtual screen that Androidbox shows, so the phone's own screen
    # stays free to use
    separate_screen: bool = False
    # A label shared by instances that are started and stopped together, from the window or the command line
    group: str = ""
    # The most of the whole PC's processor this instance may use, as a percentage. 0 means no limit
    cpu_limit: int = 0
    # Android's notifications shown as desktop notifications on this PC. Needs the Androidbox helper installed
    helper_notifications: bool = False

    @property
    def real(self):
        return bool(self.device)

    @property
    def android(self):
        if self.real:
            return "你的手机"
        return installer.ANDROID_VERSIONS.get(self.api, f"Android API {self.api}")

    @property
    def console_port(self):
        return CONSOLE_PORTS[self.slot]

    @property
    def grpc_port(self):
        return GRPC_BASE + self.slot

    @property
    def serial(self):
        return self.device or f"emulator-{self.console_port}"

    @property
    def folder(self):
        base = Path(self.storage_path) if self.storage_path else paths.AVD_HOME
        return base / f"{self.id}.avd"

    @property
    def log(self):
        return paths.LOGS / f"{self.id}.log"

    @property
    def resolution(self):
        return next((name for name, size in RESOLUTIONS.items()
                     if size == (self.width, self.height, self.density)), "Custom")

    @property
    def initials(self):
        return initials(self.name)

    @property
    def gpu_mode(self):
        return self.gpu if self.gpu in GPU_MODES else DEFAULT_GPU

    @property
    def graphics(self):
        return GPU_MODES[self.gpu_mode]


def initials(name):
    letters = [next(char for char in word if char.isalnum())
               for word in name.split() if any(char.isalnum() for char in word)]
    return "".join(letters[:2]).upper() or "A"


def from_dict(values, **overrides):
    known = {field.name for field in fields(Instance)}
    return Instance(**{**{k: v for k, v in values.items() if k in known}, **overrides})


def load(repair=True):
    """The saved instances. repair also adds any found on disk but missing from the list, and saves it"""
    try:
        entries = json.loads(paths.INSTANCES.read_text())
    except (OSError, ValueError):
        entries = []
    instances = []
    for entry in entries if isinstance(entries, list) else []:
        # One damaged entry must not stop Androidbox from opening: recover() rebuilds it from its files
        try:
            instance = from_dict(entry)
        except (TypeError, AttributeError):
            continue
        if isinstance(instance.slot, int) and 0 <= instance.slot < len(CONSOLE_PORTS):
            instances.append(instance)
    if repair and recover(instances):
        save(instances)
    return instances


def number(values, key, default):
    value = values.get(key, "").strip()
    return int(value) if value.isdigit() else default


def marker_folder(marker):
    # The marker's own "path=" line is the source of truth: a custom-storage instance's data
    # doesn't sit next to its marker, the way the default folder always does
    for line in marker.read_text(encoding="utf-8", errors="replace").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "path" and value.strip():
            return Path(value.strip())
    return paths.AVD_HOME / f"{marker.stem}.avd"


def recover(instances):
    known = {instance.id for instance in instances}
    found = False
    for marker in sorted(paths.AVD_HOME.glob("*.ini")):
        if marker.stem in known or len(instances) >= len(CONSOLE_PORTS):
            continue
        folder = marker_folder(marker)
        config = folder / "config.ini"
        if not config.exists():
            continue
        values = dict(line.split("=", 1) for line in config.read_text(encoding="utf-8", errors="replace").splitlines()
                      if "=" in line)
        name = values.get("avd.ini.displayname", "Android").strip() or "Android"
        if any(instance.name == name for instance in instances):
            name = f"{name}(已找回)"
        api = values.get("image.sysdir.1", "").split("android-")[-1].replace("\\", "/").split("/")[0]
        storage_path = str(folder.parent) if folder.parent != paths.AVD_HOME else ""
        instances.append(Instance(
            id=marker.stem, name=name, slot=free_slot(instances), storage_path=storage_path,
            cores=number(values, "hw.cpu.ncore", 4), ram=number(values, "hw.ramSize", 4096),
            width=number(values, "hw.lcd.width", 1080), height=number(values, "hw.lcd.height", 1920),
            density=number(values, "hw.lcd.density", 420), fps=number(values, "hw.lcd.vsync", 60),
            disk=number({"size": values.get("disk.dataPartition.size", "").rstrip("Gg")}, "size", 16),
            gpu=values.get("hw.gpu.mode", DEFAULT_GPU),
            api=api if api in installer.ANDROID_VERSIONS else installer.DEFAULT_API,
            camera=any(values.get(f"hw.camera.{side}", "").startswith("webcam") for side in ("front", "back"))))
        known.add(marker.stem)
        found = True
    return found


def save(instances):
    paths.write_text(paths.INSTANCES, json.dumps([asdict(instance) for instance in instances], indent=2))


def free_slot(instances):
    used = {instance.slot for instance in instances}
    slot = next((slot for slot in range(len(CONSOLE_PORTS)) if slot not in used), None)
    if slot is None:
        raise RuntimeError(f"Androidbox 最多支持 {len(CONSOLE_PORTS)} 个实例")
    return slot


def new_id():
    return f"box{uuid.uuid4().hex[:8]}"


def adopt(instances, instance):
    if not instance.real:
        write_avd(instance)
    instances.append(instance)
    save(instances)
    return instance


def new_hardware(display="Phone", api=installer.DEFAULT_API, disk=DISK_SIZES[0], **chosen):
    """What a new instance gets: the display's size, and a share of this PC unless cores or memory are chosen"""
    width, height, density = RESOLUTIONS[display]
    cores, ram = system.suggested_hardware()
    hardware = {"width": width, "height": height, "density": density, "api": api, "disk": disk, "cores": cores,
                "ram": ram}
    hardware.update({key: value for key, value in chosen.items() if value not in (None, "")})
    return hardware


# The Android versions a new instance can have, by the number people know them by
NEW_VERSIONS = {"16": "36", "11": "30", "4.1": installer.LEGACY_API}
NAME_LIMIT = 32


def creation_settings(wanted):
    """Checks what `androidbox create` asked for, and turns it into create_instance's settings.
    Raises ValueError with a line worth showing when something is off"""
    name = " ".join(str(wanted.get("name", "")).split())
    if not name or len(name) > NAME_LIMIT:
        raise ValueError(f"请给实例起一个 1 到 {NAME_LIMIT} 个字符的名字")
    display = next((key for key in RESOLUTIONS if key.lower() == str(wanted.get("display") or "Phone").lower()), None)
    if not display:
        raise ValueError(f"显示尺寸只能是 {', '.join(RESOLUTIONS)} 之一")
    android = str(wanted.get("android") or "16")
    if android not in NEW_VERSIONS:
        raise ValueError(f"Android 版本只能是 {', '.join(NEW_VERSIONS)} 之一")
    settings = {"name": name, "display": display, "api": NEW_VERSIONS[android]}
    disk = wanted.get("disk")
    if disk is not None:
        if int(disk) not in DISK_SIZES:
            raise ValueError(f"存储大小只能是 {', '.join(map(str, DISK_SIZES))} 之一(GB)")
        settings["disk"] = int(disk)
    if wanted.get("cores") is not None:
        if not 1 <= int(wanted["cores"]) <= 64:
            raise ValueError("核心数请填 1 到 64")
        settings["cores"] = int(wanted["cores"])
    if wanted.get("ram") is not None:
        if not 1024 <= int(wanted["ram"]) <= 65536:
            raise ValueError("内存请填 1024 到 65536 MB")
        settings["ram"] = int(wanted["ram"])
    if wanted.get("gpu") is not None:
        if wanted["gpu"] not in GPU_MODES:
            raise ValueError(f"图形模式只能是 {', '.join(GPU_MODES)} 之一")
        settings["gpu"] = wanted["gpu"]
    group = " ".join(str(wanted.get("group") or "").split())
    if group:
        settings["group"] = group
    return settings


def create(instances, name, **hardware):
    return adopt(instances, Instance(id=new_id(), name=name, slot=free_slot(instances), **hardware))


def clone(source, slot):
    copy = from_dict(asdict(source), id=new_id(), name=f"{source.name} 副本", slot=slot)
    try:
        shutil.copytree(source.folder, copy.folder, ignore=shutil.ignore_patterns(*BACKUP_SKIPS))
    except BaseException:
        # A full disk halfway through would otherwise leave a nameless folder nobody can see or delete
        shutil.rmtree(copy.folder, ignore_errors=True)
        raise
    return copy


def forget(instances, instance):
    # Drop it from the list before touching its files, so a folder that can't be removed yet
    # never leaves a half-deleted instance behind
    (paths.AVD_HOME / f"{instance.id}.ini").unlink(missing_ok=True)
    instances[:] = [kept for kept in instances if kept.id != instance.id]
    save(instances)


def writable_then_retry(remove, path, error):
    # The emulator marks some files read-only (pstore.bin), which Windows refuses to delete
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IWRITE)
        remove(path)


def erase(instance):
    for _ in range(20 if not instance.real else 0):
        with contextlib.suppress(OSError):
            shutil.rmtree(instance.folder, onexc=writable_then_retry)
        if not instance.folder.exists():
            break
        time.sleep(0.5)
    # Frames from before 1.12.2 were kept in the data folder
    for frames in [*paths.FRAMES.glob(f"androidbox-{instance.id}-*.frame"), *paths.DATA.glob(f"{instance.id}-*.frame")]:
        with contextlib.suppress(OSError):
            frames.unlink()


def backup(instance, file, progress):
    root = instance.folder
    files = [path for path in root.rglob("*")
             if path.is_file() and not BACKUP_SKIPS.intersection(path.relative_to(root).parts)]
    total = sum(path.stat().st_size for path in files) or 1
    done = 0
    with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr("instance.json", json.dumps(asdict(instance)))
        for path in files:
            name = f"avd/{path.relative_to(root).as_posix()}"
            with open(path, "rb") as source, archive.open(name, "w", force_zip64=True) as target:
                while chunk := source.read(CHUNK):
                    target.write(chunk)
                    done += len(chunk)
                    progress(done, total)


def restore(file, slot, progress):
    with zipfile.ZipFile(file) as archive:
        try:
            saved = json.loads(archive.read("instance.json"))
        except KeyError:
            raise RuntimeError("这个文件不是 Androidbox 备份") from None
        # The backup's original storage location may not exist on this PC, so restore to the default
        # folder; the instance can be moved to a custom one again afterwards
        instance = from_dict(saved, id=new_id(), slot=slot, storage_path="")
        root = instance.folder.resolve()
        members = [member for member in archive.infolist()
                   if member.filename.startswith("avd/") and not member.is_dir()]
        total = sum(member.file_size for member in members) or 1
        done = 0
        try:
            for member in members:
                target = (root / member.filename[4:]).resolve()
                if not target.is_relative_to(root):
                    raise RuntimeError("这个备份包含不安全的文件路径")
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, open(target, "wb") as output:
                    while chunk := source.read(CHUNK):
                        output.write(chunk)
                        done += len(chunk)
                        progress(done, total)
        except Exception:
            shutil.rmtree(root, ignore_errors=True)
            raise
    return instance


def write_avd(instance):
    instance.folder.mkdir(parents=True, exist_ok=True)
    (paths.AVD_HOME / f"{instance.id}.ini").write_text(
        "avd.ini.encoding=UTF-8\n"
        f"path={instance.folder}\n"
        f"path.rel=avd{SEP}{instance.id}.avd\n"
        f"target=android-{instance.api}\n",
        encoding="utf-8")
    config_path = instance.folder / "config.ini"
    config = {}
    if config_path.exists():
        for line in config_path.read_text(encoding="utf-8", errors="replace").splitlines():
            key, _, value = line.partition("=")
            if key:
                config[key.strip()] = value.strip()
    before = {key: value for key, value in config.items() if key != "avd.ini.displayname"}
    tag = installer.image_tag(instance.api)
    abi = installer.image_abi(instance.api)
    config.update(HARDWARE)
    if installer.needs_legacy_emulator(instance.api):
        # Android 4.1 keeps every app's saves, downloads and expansion files on the SD card. Without one /sdcard
        # is a locked folder, and games and the OUYA launcher fail the moment they try to write to it
        config["hw.sdCard"] = "yes"
    front, back = camera_hardware(instance, webcams() if instance.camera else [])
    config.update({
        "AvdId": instance.id,
        "avd.ini.displayname": instance.name,
        "image.sysdir.1": f"{installer.image_dir(instance.api)}{SEP}",
        "tag.id": tag,
        "tag.display": installer.TAG_LABELS.get(tag, tag),
        "abi.type": abi,
        "hw.cpu.arch": installer.ARCH_FAMILY[abi],
        "PlayStore.enabled": "true" if installer.has_playstore(instance.api) else "false",
        "hw.camera.front": front,
        "hw.camera.back": back,
        "disk.dataPartition.size": f"{instance.disk}G",
        "hw.gpu.mode": instance.gpu_mode,
        "hw.cpu.ncore": str(instance.cores),
        "hw.ramSize": str(installer.usable_ram(instance.api, instance.ram)),
        "hw.lcd.width": str(instance.width),
        "hw.lcd.height": str(instance.height),
        "hw.lcd.density": str(instance.density),
        "hw.lcd.vsync": str(instance.fps),
        "hw.initialOrientation": "portrait" if instance.height >= instance.width else "landscape",
        "skin.name": f"{instance.width}x{instance.height}",
    })
    config_path.write_text("".join(f"{key}={value}\n" for key, value in config.items()), encoding="utf-8")
    return before != {key: value for key, value in config.items() if key != "avd.ini.displayname"}
