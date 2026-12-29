"""Cameras the emulator can't see on Windows: OBS Virtual Camera and others that only exist in DirectShow.

The emulator lists cameras through Media Foundation, so one that only exists in DirectShow is never listed. The
emulator can also play a video file as a camera, and a named pipe passes for one. So Androidbox reads the camera
itself, OBS from the shared memory it publishes and any other through DirectShow, and streams it as live H.264 into a
pipe. No driver and no admin rights.

Each pipe is served by a small Androidbox process of its own that ends with the emulator, so the camera carries on
when the window is closed, and works for "androidbox start" too."""

import contextlib
import ctypes
import fractions
import re
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import native, paths

OBS = "OBS Virtual Camera"
# The class OBS registers its DirectShow camera under
OBS_CLASS = "{A3FCE0F5-3493-419F-958A-ABA1250EC20B}"
MEMORY = "OBSVirtualCamVideo"
# write_idx, read_idx, state, offsets[3], type, cx, cy, then the frame interval and reserved words
HEADER = struct.Struct("<9I")
MAPPING_SIZE = 80
FRAME_HEADER = 32
READY = 2
# New pictures a second, and how many times each is sent. The emulator's decoder holds on to a fixed number of
# pictures, so the faster they go by the sooner one reaches Android: at 30 a second it lagged half a second behind an
# ordinary webcam. Every picture stands alone, so sending one again costs no encoding
RATE = 30
REPEATS = 6
# The emulator reads a few megabytes before it shows anything, and Android stands still until it has them. A still
# scene packs down to almost nothing, so the stream is padded out to this whatever it shows
BITRATE = 40_000_000
LARGEST = 1920


def offered():
    """Whether the pipe is how this PC offers OBS: on Windows, with OBS's virtual camera installed"""
    if not native.WINDOWS:
        return False
    import winreg

    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        with contextlib.suppress(OSError):
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, f"CLSID\\{OBS_CLASS}", 0,
                                           winreg.KEY_READ | view))
            return True
    return False


def parse_directshow(messages):
    """[(name, device id)] of the video devices in what FFmpeg prints when asked to list DirectShow's"""
    found, name = [], None
    # FFmpeg hands a line over in pieces, so they are put together before being read
    for line in "".join(messages).splitlines():
        if device := re.search(r'"(.*)" \((?:video|none)[^)]*\)', line):
            name = device.group(1)
        elif name and (alternative := re.search(r'Alternative name "(.*)"', line)):
            found.append((name, alternative.group(1)))
            name = None
        elif "(audio" in line:
            name = None
    return found


def directshow():
    """The PC's cameras as DirectShow has them, readable names included. Empty anywhere but Windows"""
    if not native.WINDOWS:
        return []
    try:
        import av

        level = av.logging.get_level()
        av.logging.set_level(av.logging.INFO)
        try:
            with av.logging.Capture() as logs, contextlib.suppress(Exception):
                av.open("dummy", format="dshow", options={"list_devices": "true"})
        finally:
            av.logging.set_level(level)
    except ImportError:
        return []
    return parse_directshow([message for _, _, message in logs])


def usb_key(text):
    """The part of a Windows device path that names one physical camera, the same in Media Foundation's and
    DirectShow's spelling of it"""
    found = re.search(r"\\\\\?\\(.+?)#\{", text)
    return found.group(1).lower() if found else None


def named(webcams, output, devices):
    """The emulator's (port, name) list with readable names put where it printed a Windows device path"""
    keys = {usb_key(device): name for name, device in devices if usb_key(device)}
    lines = {port: line for line in output.splitlines() for port in re.findall(r"'(webcam\d+)'", line)}
    return [(port, keys.get(usb_key(lines.get(port, "")), name)) for port, name in webcams]


def fed(webcams):
    """The cameras Androidbox hands the emulator itself: those DirectShow has and the emulator doesn't list"""
    names = [name for name, device in directshow() if not usb_key(device)]
    if offered() and OBS not in names:
        names.append(OBS)
    listed = {name for _, name in webcams}
    return [name for name in names if name not in listed]


class DirectShowCamera:
    """The newest picture of a DirectShow camera, read on a thread of its own, or None while it gives none"""

    def __init__(self, name):
        self.name = name
        self.frame = None
        threading.Thread(target=self.read, daemon=True).start()

    def __call__(self):
        return self.frame

    def read(self):
        import av

        while True:
            try:
                device = dict(directshow()).get(self.name, self.name)
                with av.open(f"video={device}", format="dshow") as camera:
                    for image in camera.decode(video=0):
                        width, height = image.width // 2 * 2, image.height // 2 * 2
                        image = image.reformat(width, height, "nv12")
                        self.frame = width, height, b"".join(packed(plane, width, rows) for plane, rows in
                                                             zip(image.planes, (height, height // 2)))
            except (OSError, RuntimeError, ValueError):
                pass  # unplugged, stopped, or another program has it
            self.frame = None
            time.sleep(1)


def packed(plane, width, rows):
    data = bytes(plane)
    if plane.line_size == width:
        return data[:width * rows]
    return b"".join(data[row * plane.line_size:row * plane.line_size + width] for row in range(rows))


def command(pipe, pid, camera):
    """What starts the process serving one camera for as long as the process pid lives"""
    if getattr(sys, "frozen", False):
        # Androidbox.exe even when it is androidbox-cli.exe asking: that one only knows the terminal commands
        start = [str(Path(sys.executable).with_name("Androidbox.exe"))]
    else:
        start = [sys.executable, str(paths.BUNDLE / "Androidbox.pyw")]
    return [*start, "camera-feed", pipe, str(pid), camera]


def launch(pipe, pid, camera):
    subprocess.Popen(command(pipe, pid, camera), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, **native.child_options())


def pipe_path(name):
    return rf"\\.\pipe\androidbox-camera-{name}.mp4"


def serve(pipe, pid, camera):
    """The camera-feed process: serves one pipe until the emulator is gone"""
    feed = Feed(pipe, obs_frame if camera == OBS else DirectShowCamera(camera))
    while native.process_alive(int(pid)) and feed.thread.is_alive():
        time.sleep(1)
    feed.close()


def layout(header):
    """(width, height, where the newest picture starts) from the start of OBS's memory, or None when there is
    no picture to read"""
    _, newest, state, *offsets, _, width, height = HEADER.unpack_from(header)
    if state != READY or not (0 < width <= 8192 and 0 < height <= 8192) or width % 2 or height % 2:
        return None
    return width, height, offsets[newest % 3] + FRAME_HEADER


def obs_frame():
    """(width, height, NV12 bytes) of what OBS is showing, or None while its virtual camera is stopped. The memory
    is opened and let go each time: OBS can't start its camera again while anyone still holds it"""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenFileMappingW.restype = ctypes.c_void_p
    kernel.MapViewOfFile.restype = ctypes.c_void_p
    kernel.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                                     ctypes.c_size_t]
    kernel.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    mapping = kernel.OpenFileMappingW(4, False, MEMORY)  # FILE_MAP_READ
    if not mapping:
        return None
    try:
        view = kernel.MapViewOfFile(mapping, 4, 0, 0, 0)
        if not view:
            return None
        try:
            found = layout(ctypes.string_at(view, MAPPING_SIZE))
            if not found:
                return None
            width, height, start = found
            return width, height, ctypes.string_at(view + start, width * height * 3 // 2)
        finally:
            kernel.UnmapViewOfFile(view)
    finally:
        kernel.CloseHandle(mapping)


def stream_size(width, height):
    scale = min(1.0, LARGEST / max(width, height))
    return int(width * scale) // 2 * 2, int(height * scale) // 2 * 2


def picture(frame):
    """A PyAV frame from (width, height, NV12 bytes)"""
    import av

    width, height, data = frame
    image = av.VideoFrame(width, height, "nv12")
    taken = 0
    for plane, rows in zip(image.planes, (height, height // 2)):
        line = plane.line_size
        if line == width:
            plane.update(data[taken:taken + width * rows])
        else:
            padded = bytearray(line * rows)
            for row in range(rows):
                padded[row * line:row * line + width] = data[taken + row * width:taken + (row + 1) * width]
            plane.update(padded)
        taken += width * rows
    return image


def stream(output, source, closed):
    """Writes what source returns into output as live H.264 until the reader goes away or closed is set. With
    no picture to show it sends plain grey, never another camera"""
    import av

    frame = source()
    width, height = stream_size(*frame[:2]) if frame else (1280, 720)
    grey = (width, height, bytes([64]) * (width * height) + bytes([128]) * (width * height // 2))
    with av.open(output, "w", format="matroska", options={"flush_packets": "1", "live": "1"}) as container:
        video = container.add_stream("libx264", rate=RATE)
        video.width, video.height, video.pix_fmt = width, height, "yuv420p"
        video.codec_context.time_base = fractions.Fraction(1, RATE)
        video.bit_rate = BITRATE
        # Every picture stands alone, and nal-hrd=cbr is what makes libx264 pad up to the bitrate
        video.options = {"preset": "ultrafast", "tune": "zerolatency", "profile": "baseline", "g": "1",
                         "maxrate": str(BITRATE), "bufsize": str(BITRATE // RATE * 2), "x264-params": "nal-hrd=cbr"}
        number, encoded = 0, []
        tick = fractions.Fraction(1, RATE * REPEATS)
        while not closed.is_set():
            if number % REPEATS == 0:
                image = picture(frame or grey).reformat(width, height, "yuv420p")
                image.pts, image.time_base = number // REPEATS, video.codec_context.time_base
                encoded = [bytes(packet) for packet in video.encode(image)]
                frame = source()
            for data in encoded:
                packet = av.Packet(data)
                packet.stream, packet.time_base, packet.is_keyframe = video, tick, True
                packet.pts = packet.dts = number
                container.mux(packet)
            number += 1
            # No clock here: the emulator plays at the timestamps' speed and the full pipe holds this back. Pacing it
            # from this end too left the emulator waiting inside its main loop for each picture, and Android dragged


class Writer:
    """The file PyAV writes into: one reader at the far end of a pipe"""

    def __init__(self, write):
        self.send = write

    def write(self, data):
        view = memoryview(bytes(data))
        while view:
            view = view[self.send(view):]
        return len(data)


class WindowsPipe:
    def __init__(self, name):
        self.path = pipe_path(name)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateNamedPipeW.restype = ctypes.c_void_p
        self.kernel.ConnectNamedPipe.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.kernel.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_void_p,
                                          ctypes.c_void_p]
        self.kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        self.waiting = self.create()

    def create(self):
        # Outbound, bytes, blocking, and any number of instances: the emulator opens the pipe once to look at it and
        # again to play it, so the next one has to be there before this one is let go
        handle = self.kernel.CreateNamedPipeW(self.path, 2, 0, 255, 1 << 16, 0, 0, None)
        if handle in (None, ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def accept(self):
        """Waits for a reader. Returns how to write to it and how to hang up"""
        handle = self.waiting
        # 535: a reader got in between the pipe being made and this call. 232: it has already gone again, which
        # only looking whether the pipe exists does. Both count as connected, and writing finds out the rest
        if not self.kernel.ConnectNamedPipe(handle, None) and ctypes.get_last_error() not in (232, 535):
            raise ctypes.WinError(ctypes.get_last_error())
        self.waiting = self.create()

        def write(data):
            done = ctypes.c_uint32()
            chunk = bytes(data)
            if not self.kernel.WriteFile(handle, chunk, len(chunk), ctypes.byref(done), None):
                raise BrokenPipeError
            return done.value

        return write, lambda: self.kernel.CloseHandle(handle)

    def unblock(self):
        with contextlib.suppress(OSError):
            open(self.path, "rb").close()


class Feed:
    def __init__(self, name, source=obs_frame, pipe=None):
        # The tests hand in a pipe of their own, to run this anywhere
        self.pipe = pipe or WindowsPipe(name)
        self.path = self.pipe.path
        self.source = source
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while not self.closed.is_set():
            try:
                write, hang_up = self.pipe.accept()
            except OSError:
                return
            threading.Thread(target=self.play, args=(write, hang_up), daemon=True).start()

    def play(self, write, hang_up):
        try:
            if not self.closed.is_set():
                stream(Writer(write), self.source, self.closed)
        except Exception as error:
            # PyAV reports a pipe that went away as its own callback error, which is a RuntimeError
            if not isinstance(error, (OSError, ValueError)) and type(error).__name__ != "PyAVCallbackError":
                raise
            # the reader closed: the app left the camera, or Android stopped
        finally:
            with contextlib.suppress(OSError):
                hang_up()

    def close(self):
        self.closed.set()
        self.pipe.unblock()
