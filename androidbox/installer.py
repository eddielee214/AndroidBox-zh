import hashlib
import http.client
import os
import platform
import shutil
import stat
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import native, paths

REPOSITORY = "https://dl.google.com/android/repository/"
STABLE = "channel-0"
# Extra download sources the user added, for places where Google's servers are slow or blocked
MIRRORS = []

IMAGE_TAG = "google_apis_playstore"
IMAGE_ABI = "x86_64"
# OUYA and GameStick ran Android 4.1 (API 16), years before Google Play system images existed, and
# their games are ARM so they need a real ARM image rather than the x86-plus-translator Androidbox
# otherwise uses: that translator is already known to be unreliable with older ARM-only games.
LEGACY_API = "16"
LEGACY_TAG = "google_apis"
LEGACY_ABI = "armeabi-v7a"
# A 32-bit guest hangs at boot, with adb stuck offline, when given 4 GB or more
LEGACY_MAX_RAM = 3072
ARCH_FAMILY = {"x86_64": "x86_64", "x86": "x86", "armeabi-v7a": "arm", "arm64-v8a": "arm64"}
# Google's current emulator can't start a 32-bit ARM image at all ("CPU Architecture 'arm' is not supported"),
# so that image runs on the last emulator that still can. 30.3.5 is the newest build found that boots one while
# still offering the gRPC screen and input service Androidbox is built on, and it sits beside the current
# emulator rather than replacing it.
LEGACY_EMULATOR = Path("emulator-legacy")
if native.WINDOWS:
    LEGACY_EMULATOR_URL = REPOSITORY + "emulator-windows_x64-7033400.zip"
    LEGACY_EMULATOR_SIZE = 320335172
    LEGACY_EMULATOR_SHA1 = "96bdb19ff3728586432fafac6220339d2d30f3c2"
else:
    LEGACY_EMULATOR_URL = REPOSITORY + "emulator-linux_x64-7033400.zip"
    LEGACY_EMULATOR_SIZE = 266293111
    LEGACY_EMULATOR_SHA1 = "3cec9833ab787ed496f727a9e152332ef2b4b00c"
# The name Google's repository files give this system, and the processor they have to be for
HOST_OS = "windows" if native.WINDOWS else "linux"
HOST_ARCH = "aarch64" if platform.machine().lower() in ("aarch64", "arm64") else "x64"
TAG_LABELS = {"google_apis_playstore": "Google Play", "google_apis": "Google APIs"}
# Android 15 stays known so existing instances keep running, but new instances get 16, 11 or the legacy image
ANDROID_VERSIONS = {"36": "Android 16", "35": "Android 15", "30": "Android 11",
                    LEGACY_API: "Android 4.1(OUYA / GameStick 实验性)"}
DEFAULT_API = "36"
IMAGE_NAME = ANDROID_VERSIONS[DEFAULT_API]


def image_tag(api):
    return LEGACY_TAG if api == LEGACY_API else IMAGE_TAG


def image_abi(api):
    return LEGACY_ABI if api == LEGACY_API else IMAGE_ABI


def needs_legacy_emulator(api):
    return api == LEGACY_API


def usable_ram(api, ram):
    return min(ram, LEGACY_MAX_RAM) if needs_legacy_emulator(api) else ram


def emulator_exe(api):
    return paths.LEGACY_EMULATOR if needs_legacy_emulator(api) else paths.EMULATOR


def runnable(api):
    """Whether everything an instance of this Android version starts with is on this PC"""
    return image_installed(api) and (not needs_legacy_emulator(api) or (paths.SDK / LEGACY_EMULATOR).is_dir())


def image_repository(api):
    return f"{REPOSITORY}sys-img/{image_tag(api)}/"


def has_playstore(api):
    return image_tag(api) == IMAGE_TAG


def image_dir(api):
    return Path("system-images", f"android-{api}", image_tag(api), image_abi(api))


# Every Android image has these, whatever its kernel is called. Unpacking only moves the folder into place once
# it's complete, but a folder left by an older Androidbox, or with files deleted since, shouldn't count as installed
IMAGE_FILES = ("source.properties", "system.img", "ramdisk.img")
# What was downloaded from where, and whether it matched Google's checksum, for the diagnostics zip
DOWNLOAD_LOG_LIMIT = 256 << 10


def missing_image_files(api, folder=None):
    folder = folder or paths.SDK / image_dir(api)
    return [name for name in IMAGE_FILES if not (folder / name).is_file()]


def image_installed(api):
    return (paths.SDK / image_dir(api)).is_dir() and not missing_image_files(api)


def shown(address):
    """An address with any login taken out, to be written to a log that gets shared"""
    parts = urllib.parse.urlsplit(address)
    if parts.username or parts.password:
        parts = parts._replace(netloc=parts.hostname + (f":{parts.port}" if parts.port else ""))
    return urllib.parse.urlunsplit(parts)


def note(text):
    try:
        paths.LOGS.mkdir(parents=True, exist_ok=True)
        if paths.DOWNLOAD_LOG.exists() and paths.DOWNLOAD_LOG.stat().st_size > DOWNLOAD_LOG_LIMIT:
            kept = paths.DOWNLOAD_LOG.read_bytes()[-DOWNLOAD_LOG_LIMIT // 2:]
            paths.DOWNLOAD_LOG.write_bytes(kept[kept.find(b"\n") + 1:])
        with open(paths.DOWNLOAD_LOG, "a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


REQUIRED = [Path("platform-tools"), Path("emulator"), image_dir(DEFAULT_API)]


@dataclass
class Package:
    label: str
    url: str
    size: int
    sha1: str
    license: str
    folder: Path

    @property
    def installed(self):
        folder = paths.SDK / self.folder
        if self.folder.parts[:1] == ("system-images",):
            # An image with files missing is downloaded again rather than skipped
            return folder.is_dir() and not missing_image_files(None, folder)
        return folder.is_dir()


def is_installed():
    # Any Android image will do: an instance whose image is missing downloads it when it starts,
    # so updating Androidbox never blocks existing instances behind a new default image
    return all((paths.SDK / folder).is_dir() for folder in REQUIRED[:2]) and any(map(image_installed, ANDROID_VERSIONS))


def resolve(api=DEFAULT_API, tools=True):
    repository = fetch_xml(REPOSITORY + "repository2-3.xml")
    image_repo = image_repository(api)
    images = fetch_xml(image_repo + "sys-img2-3.xml")
    packages = []
    if tools:
        packages += [newest(repository, "platform-tools", REPOSITORY, "adb", REQUIRED[0]),
                     newest(repository, "emulator", REPOSITORY, "模拟器", REQUIRED[1])]
    packages.append(newest(images, f"system-images;android-{api};{image_tag(api)};{image_abi(api)}",
                           image_repo, ANDROID_VERSIONS[api], image_dir(api)))
    if needs_legacy_emulator(api):
        current = newest(repository, "emulator", REPOSITORY, "模拟器", REQUIRED[1])
        packages.insert(0, Package(label="Android 4.1 版模拟器", url=LEGACY_EMULATOR_URL,
                                   size=LEGACY_EMULATOR_SIZE, sha1=LEGACY_EMULATOR_SHA1, license=current.license,
                                   folder=LEGACY_EMULATOR))
    texts = {**licenses(images), **licenses(repository)}
    return packages, {p.license: texts.get(p.license, "") for p in packages}


def install(packages, progress, force=False):
    paths.DOWNLOADS.mkdir(parents=True, exist_ok=True)
    for package in packages:
        if package.installed and not force:
            continue
        archive = download(package, progress)
        extract(archive, paths.SDK / package.folder,
                lambda done, total: progress(package, done, total, "unpack"))
        archive.unlink()
    # What earlier downloads left goes too. Not the folders: a downloaded app update waits in one to be installed
    for left in paths.DOWNLOADS.iterdir():
        if left.is_file():
            with contextlib.suppress(OSError):
                left.unlink()


def normalize_mirror(text):
    """A mirror's address in the form used here, or None if it isn't a web address"""
    text = text.strip()
    return text.rstrip("/") + "/" if text.lower().startswith(("http://", "https://")) and len(text) > 8 else None


def set_mirrors(addresses):
    """Alternative places to get the Android packages from, tried in order after Google's own servers"""
    MIRRORS[:] = [mirror for mirror in map(normalize_mirror, addresses) if mirror]


def candidates(url):
    """Every address a Google repository file may be fetched from: Google's own, then each mirror.

    A mirror either copies Google's folder layout or puts every file in one flat folder, so both are tried."""
    if not url.startswith(REPOSITORY):
        return [url]
    relative = url[len(REPOSITORY):]
    found = [url]
    for mirror in MIRRORS:
        for option in (mirror + relative, mirror + relative.rsplit("/", 1)[-1]):
            if option not in found:
                found.append(option)
    return found


def fetch_xml(url):
    error = None
    for address in candidates(url):
        try:
            with urllib.request.urlopen(address, timeout=30) as response:
                root = ET.fromstring(response.read())
            note(f"index {url.rsplit('/', 1)[-1]} from {shown(address)}")
            return root
        except (OSError, ET.ParseError) as problem:
            note(f"index {url.rsplit('/', 1)[-1]} failed from {shown(address)}: {problem}")
            error = error or problem
    raise error


def local(element):
    return element.tag.rsplit("}", 1)[-1]


def first(element, name):
    return next((child for child in element.iter() if local(child) == name), None)


def licenses(root):
    return {element.get("id"): element.text.strip() for element in root if local(element) == "license"}


def newest(root, sdk_path, base_url, label, folder):
    best = None
    for package in root:
        if local(package) != "remotePackage" or package.get("path") != sdk_path:
            continue
        channel = first(package, "channelRef")
        if channel is None or channel.get("ref") != STABLE:
            continue
        revision = tuple(int(part.text) for part in first(package, "revision") if part.text.isdigit())
        for archive in package.iter():
            if local(archive) != "archive" or not runs_here(archive):
                continue
            if best is None or revision > best[0]:
                complete = first(archive, "complete")
                best = revision, Package(
                    label=label,
                    url=base_url + first(complete, "url").text,
                    size=int(first(complete, "size").text),
                    sha1=first(complete, "checksum").text,
                    license=first(package, "uses-license").get("ref"),
                    folder=folder,
                )
    if best is None:
        raise RuntimeError(f"Google 的仓库里没有 {sdk_path} 的 {HOST_OS.capitalize()} 版本")
    return best[1]


def runs_here(archive):
    host = first(archive, "host-os")
    arch = first(archive, "host-arch")
    return (host is None or host.text == HOST_OS) and (arch is None or arch.text == HOST_ARCH)


def fetch(address, partial, have, package, progress):
    headers = {"Range": f"bytes={have}-"} if have else {}
    with urllib.request.urlopen(urllib.request.Request(address, headers=headers), timeout=60) as response:
        if have and response.status != 206:
            have = 0
        with open(partial, "ab" if have else "wb") as file:
            while chunk := response.read(1 << 20):
                file.write(chunk)
                have += len(chunk)
                progress(package, have, package.size, "download")
    if have < package.size:
        # A connection that closes early just reads as the end of the file. Said out loud, what arrived is
        # kept and carried on from, where the checksum would fail and throw all of it away
        raise OSError(f"下载 {package.label} 时连接断开了")
    return have


def matches(file, package):
    digest = hashlib.sha1()
    with open(file, "rb") as handle:
        while chunk := handle.read(1 << 22):
            digest.update(chunk)
    return digest.hexdigest() == package.sha1


def download(package, progress):
    final = paths.DOWNLOADS / Path(package.url).name
    if final.exists():
        # Left by a run that stopped while unpacking. It was checked then, but it's checked again rather than
        # trusted, since a newer package with the same name or a damaged disk would otherwise be unpacked as is
        progress(package, package.size, package.size, "verify")
        if matches(final, package):
            note(f"{package.label}: reusing {final.name}, checksum matches")
            return final
        note(f"{package.label}: {final.name} left from before doesn't match the checksum, downloading again")
        final.unlink()
    partial = final.with_suffix(".part")
    have = partial.stat().st_size if partial.exists() else 0

    error = None
    for address in candidates(package.url) if have < package.size else []:
        try:
            note(f"{package.label}: downloading {Path(package.url).name} from {shown(address)}"
                 + (f", carrying on from {have} bytes" if have else ""))
            have = fetch(address, partial, have, package, progress)
            error = None
            break
        except (OSError, http.client.HTTPException) as problem:
            note(f"{package.label}: {shown(address)} failed: {problem}")
            # Whatever arrived is kept, so the next source carries on from there
            error = error or problem
            have = partial.stat().st_size if partial.exists() else 0
    if error:
        raise error

    progress(package, package.size, package.size, "verify")
    if not matches(partial, package):
        note(f"{package.label}: checksum doesn't match Google's, download thrown away")
        partial.unlink()
        raise RuntimeError(f"{package.label} 下载后已损坏 请重试")
    note(f"{package.label}: checksum matches Google's")
    partial.rename(final)
    return final


def restore_mode(member, path):
    """Zip extraction drops the permissions Google's archives carry, and on Linux the emulator, qemu and adb
    are useless without their executable bit"""
    mode = member.external_attr >> 16
    if native.WINDOWS or not mode:
        return
    if stat.S_ISLNK(mode):
        target = Path(path).read_text()
        Path(path).unlink()
        os.symlink(target, path)
    elif stat.S_ISREG(mode):
        os.chmod(path, stat.S_IMODE(mode) | 0o600)


def extract(archive, destination, progress):
    staging = destination.parent / ".unpacking"
    shutil.rmtree(staging, ignore_errors=True)
    with zipfile.ZipFile(archive) as zipped:
        members = zipped.infolist()
        total = sum(member.file_size for member in members) or 1
        done = 0
        for member in members:
            restore_mode(member, zipped.extract(member, staging))
            done += member.file_size
            progress(done, total)
    contents = list(staging.iterdir())
    source = contents[0] if len(contents) == 1 and contents[0].is_dir() else staging
    shutil.rmtree(destination, ignore_errors=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    source.rename(destination)
    shutil.rmtree(staging, ignore_errors=True)
