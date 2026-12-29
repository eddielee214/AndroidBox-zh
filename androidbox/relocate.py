import contextlib
import os
import re
import shutil
import stat
from pathlib import Path

from . import paths

CHUNK = 1 << 22
# Snapshots and locks belong to the folder they were made in, and Android rebuilds them on the next start
SKIPS = {"snapshots", "hardware-qemu.ini.lock", "multiinstance.lock", "hardware-qemu.ini", "emu-launch-params.txt"}
KEPT_IN_DEFAULT = {paths.LOCATION.name, paths.CLEANUP.name}


def skipped(relative):
    return bool(SKIPS.intersection(relative.parts)) or relative.suffix in (".frame", ".lock")


def files_to_move(source):
    # Links are moved as links: the emulator's Linux libraries are found through them
    return [path for path in source.rglob("*")
            if (path.is_symlink() or path.is_file()) and path.name not in KEPT_IN_DEFAULT
            and not skipped(path.relative_to(source))]


def copy_link(path, destination, source, target):
    link = os.readlink(path)
    if os.path.isabs(link) and Path(link).is_relative_to(source):
        link = str(target / Path(link).relative_to(source))
    os.symlink(link, destination)


def target_for(parent):
    return Path(parent) / "Androidbox" if Path(parent).name.lower() != "androidbox" else Path(parent)


def point_avds_at(target):
    avds = target / "data" / "avd"
    for marker in avds.glob("*.ini"):
        text = marker.read_text(encoding="utf-8")
        folder = avds / f"{marker.stem}.avd"
        marker.write_text(re.sub(r"(?m)^path=.*$", lambda _: f"path={folder}", text), encoding="utf-8")


def discard(target):
    """Removes a copy that didn't finish. Moving back to the default folder, the note there saying where the files
    really are has to stay"""
    if target != paths.DEFAULT_HOME:
        shutil.rmtree(target, ignore_errors=True)
        return
    for child in target.iterdir() if target.is_dir() else ():
        if child.name in KEPT_IN_DEFAULT:
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                child.unlink()


def move(parent, progress):
    source = paths.HOME
    target = target_for(parent)
    if target == source:
        raise RuntimeError("Androidbox 的文件已经在那里了")
    if target.is_relative_to(source):
        raise RuntimeError("请选一个不在当前 Androidbox 文件夹里的位置")
    if target.exists() and any(child.name not in KEPT_IN_DEFAULT for child in target.iterdir()):
        raise RuntimeError(f"{target} 里已经有文件了 请选一个空文件夹")
    files = files_to_move(source)
    total = sum(path.lstat().st_size for path in files) or 1
    # The drive the folder goes on: its nearest folder that exists ("/" on Linux can be a read-only image)
    free = shutil.disk_usage(next(folder for folder in target.parents if folder.exists())).free
    if free < total * 1.02:
        raise RuntimeError(f"那个磁盘只有 {free / 1e9:.1f} GB 可用 而 Androidbox 需要 {total / 1e9:.1f} GB")
    done = 0
    try:
        for path in files:
            destination = target / path.relative_to(source)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if path.is_symlink():
                copy_link(path, destination, source, target)
                continue
            with open(path, "rb") as reader, open(destination, "wb") as writer:
                while chunk := reader.read(CHUNK):
                    writer.write(chunk)
                    done += len(chunk)
                    progress(done, total)
            # On Linux the emulator, qemu and adb only run with their executable bit
            shutil.copymode(path, destination)
        point_avds_at(target)
    except BaseException:
        discard(target)
        raise
    paths.DEFAULT_HOME.mkdir(parents=True, exist_ok=True)
    if target == paths.DEFAULT_HOME:
        paths.LOCATION.unlink(missing_ok=True)
    else:
        paths.LOCATION.write_text(str(target), encoding="utf-8")
    paths.CLEANUP.write_text(str(source), encoding="utf-8")
    return target


def writable_then_retry(remove, path, error):
    # The emulator marks some files read-only, which Windows refuses to delete
    with contextlib.suppress(OSError):
        os.chmod(path, stat.S_IWRITE)
        remove(path)


def clean_up_old_location():
    # Runs after the restart, once nothing holds the old folder open
    try:
        old = Path(paths.CLEANUP.read_text(encoding="utf-8").strip())
    except OSError:
        return
    if old == paths.HOME or not old.exists():
        paths.CLEANUP.unlink(missing_ok=True)
        return
    for child in old.iterdir():
        if old == paths.DEFAULT_HOME and child.name in KEPT_IN_DEFAULT:
            continue
        if child.is_dir():
            shutil.rmtree(child, onexc=writable_then_retry)
        else:
            with contextlib.suppress(OSError):
                child.unlink()
    if old != paths.DEFAULT_HOME:
        with contextlib.suppress(OSError):
            old.rmdir()
    paths.CLEANUP.unlink(missing_ok=True)
