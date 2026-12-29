"""Builds assets/androidbox-helper.apk from helper/. Run from the repo root: python tools/build_helper.py

There's no Android Studio or Gradle involved: javac, d8, aapt2, zipalign and apksigner are run one after another.
Anything missing is fetched into a cache folder outside the repo (a portable JDK from Adoptium, and the build
tools and a platform from Google's repository), so the first run downloads about 400 MB and later runs don't.
JAVA_HOME and ANDROID_HOME are used instead when they already hold what's needed."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from androidbox import installer, native, paths  # noqa: E402

CACHE = Path(os.environ.get("ANDROIDBOX_HELPER_CACHE") or Path.home() / ".cache" / "androidbox-helper-build")
SOURCE = ROOT / "helper"
OUTPUT = ROOT / "assets" / "androidbox-helper.apk"
PLATFORM_API = "35"
MIN_API = "16"
JDK_VERSION = "17"
# The key only has to stay the same between builds, so a phone accepts an update. It never leaves the cache.
KEY_ALIAS = "androidbox-helper"
KEY_PASSWORD = "androidbox"
EXE = ".exe" if native.WINDOWS else ""
BAT = ".bat" if native.WINDOWS else ""


def say(text):
    print(text, flush=True)


shown_step = {}


def progress(package, done, total, stage):
    # One line per 10 MB and per stage, so a log of this run stays readable
    step = (stage, done >> 23 if stage == "download" else 0)
    if shown_step.get(package.label) != step:
        shown_step[package.label] = step
        detail = f"{done >> 20} of {total >> 20} MB" if stage == "download" else ""
        say(f"  {package.label}: {stage} {detail}".rstrip())


def run(command, **options):
    result = subprocess.run([str(part) for part in command], capture_output=True, text=True, **options)
    if result.returncode:
        raise SystemExit(f"{Path(str(command[0])).name} failed:\n{result.stdout}{result.stderr}")
    return result


def urlopen(url):
    # Adoptium turns away Python's default client name
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "curl/8"}), timeout=60)


def java_ok(home):
    return home and (Path(home) / "bin" / f"javac{EXE}").exists() and (Path(home) / "bin" / f"keytool{EXE}").exists()


def find_jdk():
    if java_ok(os.environ.get("JAVA_HOME")):
        return Path(os.environ["JAVA_HOME"])
    cached = CACHE / "jdk"
    if java_ok(cached):
        return cached
    say(f"Downloading a portable JDK {JDK_VERSION} (Eclipse Temurin, GPLv2 with Classpath Exception)")
    fetch_jdk(cached)
    return cached


def fetch_jdk(destination):
    os_name = "windows" if native.WINDOWS else "linux"
    arch = installer.HOST_ARCH
    url = (f"https://api.adoptium.net/v3/assets/latest/{JDK_VERSION}/hotspot"
           f"?architecture={arch}&image_type=jdk&os={os_name}&vendor=eclipse")
    with urlopen(url) as response:
        package = json.load(response)[0]["binary"]["package"]
    archive = CACHE / package["name"]
    CACHE.mkdir(parents=True, exist_ok=True)
    with urlopen(package["link"]) as response, open(archive, "wb") as file:
        shutil.copyfileobj(response, file)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != package["checksum"]:
        archive.unlink()
        raise SystemExit("The JDK download didn't match its checksum. Run this again.")
    staging = CACHE / "jdk-unpacking"
    shutil.rmtree(staging, ignore_errors=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as zipped:
            zipped.extractall(staging)
    else:
        with tarfile.open(archive) as tarred:
            tarred.extractall(staging, filter="data")
    shutil.rmtree(destination, ignore_errors=True)
    next(staging.iterdir()).rename(destination)
    shutil.rmtree(staging, ignore_errors=True)
    archive.unlink()


def newest_build_tools(repository):
    best = None
    for package in repository:
        path = package.get("path") or ""
        channel = installer.first(package, "channelRef")
        if not path.startswith("build-tools;") or channel is None or channel.get("ref") != installer.STABLE:
            continue
        try:
            version = tuple(int(part) for part in path.split(";")[1].split("."))
        except ValueError:
            continue
        if best is None or version > best[0]:
            best = version, path
    return best[1]


def sdk_pieces(home):
    """Returns the build-tools folder and android.jar, from ANDROID_HOME if it has them, else from the cache"""
    if home:
        tools = sorted((Path(home) / "build-tools").glob("*/aapt2" + EXE))
        jar = Path(home) / "platforms" / f"android-{PLATFORM_API}" / "android.jar"
        if tools and jar.exists() and (tools[-1].parent / "lib" / "d8.jar").exists():
            return tools[-1].parent, jar
    return fetch_sdk()


def fetch_sdk():
    # The installer fetches into paths.SDK, so it's pointed at the cache for the length of this run
    paths.SDK, paths.DOWNLOADS = CACHE / "sdk", CACHE / "downloads"
    paths.LOGS = CACHE / "logs"
    paths.DOWNLOAD_LOG = paths.LOGS / "downloads.log"
    repository = installer.fetch_xml(installer.REPOSITORY + "repository2-3.xml")
    path = newest_build_tools(repository)
    tools = installer.newest(repository, path, installer.REPOSITORY, "build tools",
                             Path("build-tools") / path.split(";")[1])
    platform = installer.newest(repository, f"platforms;android-{PLATFORM_API}", installer.REPOSITORY,
                                "Android platform", Path("platforms") / f"android-{PLATFORM_API}")
    missing = [package for package in (tools, platform) if not package.installed]
    if missing:
        say("Android SDK License (you accept it by using these packages):\n")
        say(installer.licenses(repository)[tools.license])
        say("")
        installer.install(missing, progress)
        say("")
    return paths.SDK / tools.folder, paths.SDK / platform.folder / "android.jar"


def make_key(java):
    keystore = CACHE / "helper.keystore"
    if not keystore.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        say("Making the signing key (kept in the cache, not in the repo)")
        run([java / "bin" / f"keytool{EXE}", "-genkeypair", "-keystore", keystore, "-alias", KEY_ALIAS,
             "-keyalg", "RSA", "-keysize", "2048", "-validity", "36500", "-storepass", KEY_PASSWORD,
             "-keypass", KEY_PASSWORD, "-dname", "CN=Androidbox helper"])
    return keystore


def build(java, tools, jar, keystore, work):
    classes, dex = work / "classes", work / "dex"
    classes.mkdir()
    dex.mkdir()
    sources = sorted((SOURCE / "src").rglob("*.java"))
    say("javac")
    run([java / "bin" / f"javac{EXE}", "-source", "8", "-target", "8", "-Xlint:-options", "-bootclasspath", jar,
         "-d", classes, *sources])
    say("d8")
    class_files = sorted(classes.rglob("*.class"))
    run([java / "bin" / f"java{EXE}", "-cp", tools / "lib" / "d8.jar", "com.android.tools.r8.D8", "--release",
         "--min-api", MIN_API, "--lib", jar, "--output", dex, *class_files])
    say("aapt2")
    compiled, base = work / "res.zip", work / "base.apk"
    run([tools / f"aapt2{EXE}", "compile", "--dir", SOURCE / "res", "-o", compiled])
    run([tools / f"aapt2{EXE}", "link", "-o", base, "-I", jar, "--manifest", SOURCE / "AndroidManifest.xml",
         "--min-sdk-version", MIN_API, "--target-sdk-version", PLATFORM_API, compiled])
    with zipfile.ZipFile(base, "a", zipfile.ZIP_DEFLATED) as apk:
        apk.write(dex / "classes.dex", "classes.dex")
    say("zipalign and apksigner")
    aligned, signed = work / "aligned.apk", work / "signed.apk"
    run([tools / f"zipalign{EXE}", "-f", "-p", "4", base, aligned])
    run([java / "bin" / f"java{EXE}", "-jar", tools / "lib" / "apksigner.jar", "sign", "--ks", keystore,
         "--ks-key-alias", KEY_ALIAS, "--ks-pass", f"pass:{KEY_PASSWORD}", "--out", signed, aligned])
    run([java / "bin" / f"java{EXE}", "-jar", tools / "lib" / "apksigner.jar", "verify", signed])
    return signed


def main():
    java = find_jdk()
    tools, jar = sdk_pieces(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT"))
    keystore = make_key(java)
    with tempfile.TemporaryDirectory() as folder:
        signed = build(java, tools, jar, keystore, Path(folder))
        OUTPUT.parent.mkdir(exist_ok=True)
        shutil.copyfile(signed, OUTPUT)
    say(f"built {OUTPUT.relative_to(ROOT)} ({OUTPUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
