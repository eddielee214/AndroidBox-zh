import hashlib
import json
import re
import urllib.request
from dataclasses import dataclass

from . import UPDATES_REPOSITORY, VERSION, native, paths

RELEASES = f"https://api.github.com/repos/{UPDATES_REPOSITORY}/releases/latest"
# Only an installer that GitHub itself serves from this project's releases is ever downloaded (GitHub's
# spelling of the repository name can differ in case from ours, so the prefix is compared without case)
DOWNLOADS = f"https://github.com/{UPDATES_REPOSITORY}/releases/download/"
WINDOWS_INSTALLER = re.compile(r"^Androidbox-Setup-\d+(\.\d+)*\.exe$")
# On Linux, the release's source with the install script, which the app runs again over its own copy
LINUX_PACKAGE = re.compile(r"^Androidbox-\d+(\.\d+)*-linux\.tar\.gz$")
NOTES_LIMIT = 600
# The first paragraph of every release page tells people on an old copy how to download; the app already does that
PAGE_INSTRUCTIONS = "点「下载」"
CHUNK = 1 << 18


@dataclass
class Release:
    version: str
    page: str
    notes: str = ""
    name: str = ""
    url: str = ""
    size: int = 0
    sha256: str = ""

    @property
    def installable(self):
        # Without GitHub's checksum there is nothing to verify the download against, so it stays a manual download
        return bool(self.url and self.size and self.sha256)


def parse(version):
    return tuple(int(part) for part in version.split(".") if part.isdigit())


def request(url):
    return urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "Androidbox"})


def latest():
    with urllib.request.urlopen(request(RELEASES), timeout=15) as response:
        release = json.loads(response.read())
    installer = WINDOWS_INSTALLER if native.WINDOWS else LINUX_PACKAGE
    assets = [asset for asset in release.get("assets", []) if installer.match(asset.get("name", ""))
              and asset.get("browser_download_url", "").lower().startswith(DOWNLOADS.lower())]
    asset = assets[0] if assets else {}
    digest = asset.get("digest") or ""
    return Release(version=release["tag_name"].removeprefix("zh-").lstrip("v"), page=release["html_url"],
                   notes=tidy_notes(release.get("body") or ""), name=asset.get("name", ""),
                   url=asset.get("browser_download_url", ""), size=asset.get("size", 0),
                   sha256=digest.removeprefix("sha256:") if digest.startswith("sha256:") else "")


def tidy_notes(body):
    """The release notes as the app shows them: without the download instructions meant for the release page,
    and cut between two changes rather than half way through one"""
    text = body.replace("\r\n", "\n").strip()
    first, _, rest = text.partition("\n\n")
    if first.startswith(PAGE_INSTRUCTIONS) and rest:
        text = rest.strip()
    if len(text) <= NOTES_LIMIT:
        return text
    return text[:NOTES_LIMIT].rsplit("\n", 1)[0] + "\n…"


def newer(version):
    return parse(version) > parse(VERSION)


def folder():
    return paths.DOWNLOADS / "update"


def checksum(file):
    digest = hashlib.sha256()
    with open(file, "rb") as source:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def downloaded(release):
    """The installer for this release if it was already fetched and is still intact, else None"""
    file = folder() / release.name
    return file if release.installable and file.is_file() and file.stat().st_size == release.size \
        and checksum(file) == release.sha256 else None


def download(release, progress):
    """Fetches the installer, checks it against GitHub's checksum, and returns where it is. Raises if it's wrong"""
    kept = downloaded(release)
    if kept:
        return kept
    folder().mkdir(parents=True, exist_ok=True)
    for old in folder().glob("*"):
        old.unlink(missing_ok=True)
    partial = folder() / f"{release.name}.part"
    digest = hashlib.sha256()
    done = 0
    with urllib.request.urlopen(urllib.request.Request(release.url, headers={"User-Agent": "Androidbox"}),
                                timeout=30) as response, open(partial, "wb") as target:
        while chunk := response.read(CHUNK):
            target.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            progress(done, release.size)
    if done != release.size or digest.hexdigest() != release.sha256:
        partial.unlink(missing_ok=True)
        raise RuntimeError("下载的文件和 GitHub 发布的不一致 已丢弃")
    file = folder() / release.name
    partial.replace(file)
    return file
