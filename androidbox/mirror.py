"""Your own phone in Androidbox: its screen streamed into the phone view, and Androidbox's touches, keys, keymaps,
gamepad and macros sent back to it.

It uses scrcpy's server (https://github.com/Genymobile/scrcpy, Apache 2.0), a small Java program adb runs on the
phone. It records the screen with the phone's own video encoder, sends the phone's sound over a second socket and
takes input over a third. The H.264 stream it sends is decoded with PyAV (ffmpeg's decoder, which its wheels bundle)
into plain RGB frames, the same kind the emulator's own stream hands over, and the sound plays through SDL."""
import collections
import contextlib
import ctypes
import fractions
import hashlib
import os
import queue
import random
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.request
import warnings

from . import emulator, gamepad, native, paths
from .proto import emulator_controller_pb2 as pb

class LoadedWhenUsed:
    """PyAV takes a while to load, and only a phone's stream needs it, so it waits until something asks"""

    def __getattr__(self, name):
        global av
        import av
        return getattr(av, name)


av = LoadedWhenUsed()

SERVER_VERSION = "5.0.1"
SERVER_URL = f"https://github.com/Genymobile/scrcpy/releases/download/v{SERVER_VERSION}/scrcpy-server-v{SERVER_VERSION}"
SERVER_SHA256 = "764eb6f79811d5211fe9df341120882ba9994c7a61b897d7bf3fb662e53bc536"
SERVER_SIZE = 733930
REMOTE_SERVER = "/data/local/tmp/androidbox-scrcpy-server.jar"
# The long side of the stream. The phone's full size (2992 on a Pixel 8 Pro) costs a lot to decode and copy for
# a window that is rarely that tall
MAX_SIZE = 1920
MAX_FPS = 60
CONNECT_WAIT = 15
# The sound scrcpy's raw codec sends: 48 kHz, 16-bit, stereo
AUDIO_RATE = 48000
AUDIO_FRAME = 4
# The PC volume the volume keys move, in as many steps as Android's own music volume has
VOLUME_STEPS = 15
# Sound is held back this long before it starts so small hiccups in the stream don't make it crackle, and dropped
# once more than AUDIO_MOST has piled up, which keeps it in step with the picture
AUDIO_START = AUDIO_RATE * AUDIO_FRAME * 60 // 1000
AUDIO_MOST = AUDIO_RATE * AUDIO_FRAME * 250 // 1000

# Phones that show a game on a separate screen, by serial: the PhoneBridge whose session made that screen.
# Launching, the foreground app, screenshots and recording go to it instead of the phone's own screen
SCREENS = {}
DISPLAY_WAIT = 5

# Control messages, from scrcpy's ControlMessage.java
INJECT_KEYCODE = 0
INJECT_TEXT = 1
INJECT_TOUCH = 2
INJECT_SCROLL = 3
GET_CLIPBOARD = 8
SET_CLIPBOARD = 9
SET_DISPLAY_POWER = 10
ROTATE_DEVICE = 11
TEXT_LIMIT = 300
# MotionEvent and KeyEvent actions
ACTION_DOWN, ACTION_UP, ACTION_MOVE = 0, 1, 2
# Messages the phone sends back
DEVICE_CLIPBOARD, DEVICE_ACK_CLIPBOARD, DEVICE_UHID_OUTPUT = 0, 1, 2

# Androidbox's key names (the emulator's, which follow the browser's KeyboardEvent.key) as Android key codes
KEYCODES = {
    "Enter": 66, "Backspace": 67, "Tab": 61, "Escape": 111, "Delete": 112,
    "ArrowLeft": 21, "ArrowRight": 22, "ArrowUp": 19, "ArrowDown": 20,
    "Home": 122, "End": 123, "PageUp": 92, "PageDown": 93, " ": 62,
    "Shift": 59, "Control": 113, "Alt": 57,
    "GoBack": 4, "GoHome": 3, "AppSwitch": 187, "Power": 26,
    "AudioVolumeUp": 24, "AudioVolumeDown": 25, "AudioVolumeMute": 164,
    **{chr(ord("a") + index): 29 + index for index in range(26)},
    **{str(digit): 7 + digit for digit in range(10)},
}
# What a held modifier adds to a key's meta state: the general flag and the left-hand key's
META = {"Shift": 0x41, "Control": 0x3000, "Alt": 0x12}


def server_file():
    return paths.DATA / f"scrcpy-server-v{SERVER_VERSION}"


def checksum(file):
    digest = hashlib.sha256()
    with open(file, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch_server():
    """scrcpy's server, downloaded once from its GitHub release and checked against the checksum it was released
    with, so a file changed on the way never reaches the phone"""
    file = server_file()
    if file.exists() and file.stat().st_size == SERVER_SIZE and checksum(file) == SERVER_SHA256:
        return file
    file.parent.mkdir(parents=True, exist_ok=True)
    partial = file.with_name(file.name + ".part")
    request = urllib.request.Request(SERVER_URL, headers={"User-Agent": "Androidbox"})
    with urllib.request.urlopen(request, timeout=60) as response, open(partial, "wb") as out:
        shutil.copyfileobj(response, out)
    if partial.stat().st_size != SERVER_SIZE or checksum(partial) != SERVER_SHA256:
        partial.unlink(missing_ok=True)
        raise OSError("下载的 scrcpy 服务端校验和不匹配")
    partial.replace(file)
    return file


# Encoding the control messages. Everything is big-endian, as Java's DataInputStream reads it

def keycode_message(action, keycode, repeat=0, meta=0):
    return struct.pack(">BBiii", INJECT_KEYCODE, action, keycode, repeat, meta)


def text_messages(text):
    """Text in pieces the server takes (300 bytes of UTF-8 each), never splitting a character"""
    messages = []
    piece = b""
    for char in text:
        encoded = char.encode("utf-8")
        if len(piece) + len(encoded) > TEXT_LIMIT:
            messages.append(piece)
            piece = b""
        piece += encoded
    if piece:
        messages.append(piece)
    return [struct.pack(">BI", INJECT_TEXT, len(piece)) + piece for piece in messages]


def touch_message(action, pointer, x, y, width, height, pressure):
    fixed = 0xffff if pressure >= 1 else max(0, round(pressure * 0x10000))
    return struct.pack(">BBqiiHHHii", INJECT_TOUCH, action, pointer, round(x), round(y), width, height, fixed, 0, 0)


def set_clipboard_message(text, paste=False):
    data = text.encode("utf-8")
    return struct.pack(">BqBI", SET_CLIPBOARD, 0, int(paste), len(data)) + data


def display_power_message(on):
    return struct.pack(">BB", SET_DISPLAY_POWER, int(on))


def rotate_message():
    return bytes([ROTATE_DEVICE])


def read_exact(stream, size):
    data = bytearray()
    while len(data) < size:
        chunk = stream.read(size - len(data))
        if not chunk:
            return None
        data += chunk
    return bytes(data)


# What scrcpy puts ahead of every video and sound packet: its time and flags, then its length (Streamer.java). The
# flag marks the video's settings, which arrive as a packet of their own ahead of the picture they belong to
PACKET_HEADER = struct.Struct(">QI")
CONFIG_PACKET = 1 << 62


def read_packet(stream):
    """(is_config, data) for the next packet on the video or sound socket, or None once it closed"""
    head = read_exact(stream, PACKET_HEADER.size)
    if head is None:
        return None
    flags, size = PACKET_HEADER.unpack(head)
    data = read_exact(stream, size)
    return None if data is None else (bool(flags & CONFIG_PACKET), data)


def read_device_message(stream):
    """(kind, value) for one message the phone sent on the control socket, or None once it closed"""
    head = read_exact(stream, 1)
    if head is None:
        return None
    kind = head[0]
    if kind == DEVICE_CLIPBOARD:
        size = read_exact(stream, 4)
        if size is None:
            return None
        text = read_exact(stream, struct.unpack(">i", size)[0])
        return None if text is None else (kind, text.decode("utf-8", "replace"))
    if kind == DEVICE_ACK_CLIPBOARD:
        sequence = read_exact(stream, 8)
        return None if sequence is None else (kind, struct.unpack(">q", sequence)[0])
    if kind == DEVICE_UHID_OUTPUT:
        header = read_exact(stream, 4)
        if header is None:
            return None
        _, size = struct.unpack(">HH", header)
        data = read_exact(stream, size)
        return None if data is None else (kind, data)
    raise ValueError(f"手机发来了未知消息 {kind}")


def packed_rows(data, stride, width, height):
    """Pixel rows without the padding a decoder leaves at the end of each one"""
    # PyAV's planes can't be sliced themselves, only through a memoryview
    view = memoryview(data)
    if stride == width * 3:
        return bytes(view[:stride * height])
    return b"".join(view[line * stride:line * stride + width * 3] for line in range(height))


CONVERT_THREADS = min(4, os.cpu_count() or 1)


def rgb_frame(frame, width=None, height=None):
    """A decoded frame as packed RGB rows, resized to width by height on the way if they're given"""
    # Resized while still YUV, then converted. ffmpeg doing both in one pass has no fast path for it and costs about
    # five times as much, which adds up with a few phones at 60 frames a second
    if width and (width, height) != (frame.width, frame.height):
        frame = frame.reformat(width=width, height=height, format="yuv420p", interpolation="AREA", threads=1)
    # ffmpeg would spread one picture over every core, which costs about twice the processor time of a few
    rgb = frame.reformat(format="rgb24", threads=CONVERT_THREADS)
    plane = rgb.planes[0]
    return packed_rows(plane, plane.line_size, rgb.width, rgb.height), rgb.width, rgb.height


def fit(width, height, most_width, most_height):
    """The largest size with the frame's shape that fits inside most_width by most_height"""
    factor = min(most_width / width, most_height / height)
    return max(1, round(width * factor)), max(1, round(height * factor))


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def adb_command(serial, *args):
    return [str(paths.ADB), "-s", serial, *args]


class Speaker:
    """Plays the phone's sound on the PC through SDL, which Androidbox already brings for gamepads"""

    lock = gamepad.SDL_LOCK

    def __init__(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import sdl2
        self.sdl = sdl2
        with Speaker.lock:
            if sdl2.SDL_InitSubSystem(sdl2.SDL_INIT_AUDIO) != 0:
                raise OSError(f"SDL 无法启动声音 {sdl2.SDL_GetError().decode(errors='replace')}")
            wanted = sdl2.SDL_AudioSpec(AUDIO_RATE, sdl2.AUDIO_S16LSB, 2, 1024)
            self.device = sdl2.SDL_OpenAudioDevice(None, 0, wanted, None, 0)
        if not self.device:
            raise OSError(f"SDL 无法打开声音设备 {sdl2.SDL_GetError().decode(errors='replace')}")
        self.started = False
        self.level = VOLUME_STEPS

    def quieter(self, pcm):
        """pcm at the speaker's volume: SDL mixes it into silence at that fraction of its strength"""
        sdl = self.sdl
        pointer = ctypes.POINTER(ctypes.c_ubyte)
        source = ctypes.create_string_buffer(pcm, len(pcm))
        mixed = ctypes.create_string_buffer(len(pcm))
        sdl.SDL_MixAudioFormat(ctypes.cast(mixed, pointer), ctypes.cast(source, pointer), sdl.AUDIO_S16LSB,
                               len(pcm), round(sdl.SDL_MIX_MAXVOLUME * self.level / VOLUME_STEPS))
        return mixed.raw

    def play(self, pcm):
        sdl = self.sdl
        if self.level < VOLUME_STEPS:
            pcm = self.quieter(pcm)
        queued = sdl.SDL_GetQueuedAudioSize(self.device)
        if queued > AUDIO_MOST:
            sdl.SDL_ClearQueuedAudio(self.device)
            queued = 0
        sdl.SDL_QueueAudio(self.device, pcm, len(pcm))
        if not self.started and queued + len(pcm) >= AUDIO_START:
            self.started = True
            sdl.SDL_PauseAudioDevice(self.device, 0)

    def close(self):
        if self.device:
            self.sdl.SDL_CloseAudioDevice(self.device)
            self.device = 0


def open_speaker():
    try:
        return Speaker()
    except Exception:
        # No sound device or no SDL: the phone keeps its own sound
        return None


# Samsung's video encoder copies the server's command line into a 256-byte buffer when it starts, and aborts with
# "stack corruption" when the line is longer (scrcpy issue 7169). Kept well under that, with room for the padding
COMMAND_LINE_MOST = 240
COMMAND_PREFIX = "app_process / com.genymobile.scrcpy.Server " + SERVER_VERSION


def command_length(options):
    return len(COMMAND_PREFIX) + sum(1 + len(option) for option in options)


def server_options(scid, audio, screen):
    """The options for scrcpy's server, leaving out every one that already has the value we want (so the command line
    stays short enough for Samsung's encoder). screen is (width, height, density) for a separate screen, or None"""
    options = [f"scid={scid:08x}", "tunnel_forward=true", f"max_size={MAX_SIZE}", f"max_fps={MAX_FPS}",
               "send_device_meta=false", "send_stream_meta=false"]
    if screen:
        # The screen gets Android's taskbar by default, to open apps on it. Ending the session moves its apps back
        # to the phone's own screen rather than closing them
        width, height, density = screen
        options += [f"new_display={width}x{height}/{density}", "vd_destroy_content=false"]
    else:
        # Only when it shows the phone's own screen does that screen have to stay on (it is on to start with)
        options += ["stay_awake=true"]
    # Sound: scrcpy takes the phone's whole sound output, so it plays on the PC instead of the phone. On a separate
    # screen the phone is still in use, so its sound is copied and keeps playing there too
    sound = ["audio_codec=raw"]
    if screen:
        sound += ["audio_source=playback", "audio_dup=true"]
    # Every option below is for the logs and the cap on the frame rate, which give way before the line gets too long
    extras = ["log_level=info"]
    wanted = options + (sound if audio else ["audio=false"]) + extras
    for drop in ("log_level=info", f"max_fps={MAX_FPS}"):
        if command_length(wanted) > COMMAND_LINE_MOST and drop in wanted:
            wanted.remove(drop)
    if command_length(wanted) > COMMAND_LINE_MOST and audio:
        wanted = options + ["audio=false"]
    return wanted


# Phones whose server crashed when asked for their sound, by serial, so they start without it
NO_AUDIO = set()


class Session:
    """One run of scrcpy's server on the phone, with its video, audio and control sockets"""

    def __init__(self, serial, log=None, audio=False, screen=None):
        self.serial = serial
        self.log = log
        self.audio = audio
        # (width, height, density) to run on a separate virtual screen of that size instead of the phone's own
        self.screen = screen
        self.display = None
        self.display_ready = threading.Event()
        self.sound = None
        self.scid = random.randrange(1, 0x7fffffff)
        self.port = None
        self.server = None
        self.video = None
        self.control = None
        self.closed = False
        self.write_lock = threading.Lock()
        # The last lines the server printed, to say why it quit when it never came up
        self.tail = collections.deque(maxlen=4)

    def adb(self, *args, timeout=30):
        return emulator.run(adb_command(self.serial, *args), timeout)

    def start(self):
        """Starts the server. Some phones (a Samsung on Android 12 crashes with "stack corruption") can't capture their
        sound, which takes the whole server down, so a start that fails with sound on is tried again without it, and
        that phone is started without sound from then on"""
        if self.serial in NO_AUDIO:
            self.audio = False
        try:
            self.launch()
        except OSError:
            if not self.audio or self.closed:
                # Nothing that did start stays behind
                self.release()
                raise
            self.note("the server stopped with sound on; trying again without it")
            self.release()
            self.video = self.sound = self.control = self.server = self.port = None
            self.audio = False
            self.scid = random.randrange(1, 0x7fffffff)
            try:
                self.launch()
            except OSError:
                self.release()
                raise
            NO_AUDIO.add(self.serial)
        # close() may have run while the server was still starting, before there was anything for it to stop
        if self.closed:
            self.release()

    def launch(self):
        local = fetch_server()
        code, output = self.adb("push", str(local), REMOTE_SERVER, timeout=60)
        if code != 0:
            raise OSError(f"无法把 scrcpy 服务端复制到手机 {emulator.last_line(output)}")
        self.port = free_port()
        name = f"localabstract:scrcpy_{self.scid:08x}"
        code, output = self.adb("forward", f"tcp:{self.port}", name, timeout=10)
        if code != 0:
            raise OSError(f"adb 无法向手机转发端口 {emulator.last_line(output)}")
        options = server_options(self.scid, self.audio, self.screen)
        self.server = subprocess.Popen(
            adb_command(self.serial, "shell", f"CLASSPATH={REMOTE_SERVER}", "app_process", "/",
                        "com.genymobile.scrcpy.Server", SERVER_VERSION, *options),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=emulator.environment(),
            **native.quiet_options())
        threading.Thread(target=self.read_output, daemon=True).start()
        self.video = self.connect_video()
        # scrcpy takes its sockets in this order: video, audio, control
        if self.audio:
            self.sound = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            self.sound.settimeout(None)
        self.control = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        self.control.settimeout(None)
        self.control.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def read_output(self):
        """Copies the server's output to the log, picking out the id of the separate screen when it makes one"""
        log = open(self.log, "ab") if self.log else None
        try:
            for line in self.server.stdout:
                text = line.decode("utf-8", "replace").strip()
                if text:
                    self.tail.append(text)
                if log:
                    log.write(line)
                    log.flush()
                match = re.search(rb"New display: .*\(id=(\d+)\)", line)
                if match:
                    self.display = int(match.group(1))
                    self.display_ready.set()
        except (OSError, ValueError):
            pass
        finally:
            if log:
                log.close()
            self.display_ready.set()

    def connect_video(self):
        # adb accepts the connection before the server is listening and then drops it, so a connection only counts
        # once the server's first byte arrives
        deadline = time.monotonic() + CONNECT_WAIT
        while time.monotonic() < deadline and not self.closed:
            if self.server and self.server.poll() is not None:
                break
            connection = None
            try:
                connection = socket.create_connection(("127.0.0.1", self.port), timeout=2)
                if connection.recv(1) == b"\x00":
                    connection.settimeout(None)
                    return connection
            except OSError:
                pass
            if connection:
                connection.close()
            time.sleep(0.2)
        reason = " | ".join(self.tail)
        raise OSError("scrcpy 服务端没能在手机上启动 请解锁手机并确认仍然允许 USB 调试" + (f" 服务端说 {reason}" if reason else ""))

    def send(self, message):
        if self.closed or not self.control:
            return
        with self.write_lock:
            with contextlib.suppress(OSError):
                self.control.sendall(message)

    def stream(self, on_frame):
        """Decodes the video until the session ends, handing each decoded frame to on_frame. Each frame keeps the
        size the phone sent, so turning it sideways makes wider frames instead of squashed ones"""
        decoder = av.CodecContext.create("h264", "r")
        decoder.flags |= av.codec.context.Flags.low_delay
        received = frames = failures = 0
        settings = b""
        try:
            # Read by the packet lengths the phone sends, not with ffmpeg's parser, which only knows a picture has
            # ended once the next one starts
            stream = self.video.makefile("rb")
            while not self.closed:
                packet = read_packet(stream)
                if packet is None:
                    break
                is_config, data = packet
                received += len(data)
                if is_config:
                    settings = data
                    continue
                data, settings = settings + data, b""
                # A packet the decoder rejects is skipped, so one bad one doesn't end the picture
                try:
                    decoded = decoder.decode(av.Packet(data))
                except (ValueError, av.error.FFmpegError) as error:
                    failures += 1
                    self.note(f"decoder rejected a packet: {error}", failures)
                    continue
                for frame in decoded:
                    if not frames:
                        self.note(f"first frame {frame.width}x{frame.height}", 1)
                    frames += 1
                    on_frame(frame)
        except OSError:
            pass
        finally:
            self.note(f"stream ended after {received} bytes and {frames} frames", 1)

    def note(self, text, count=1):
        """Adds a line from Androidbox itself to the mirror log. Repeats of one problem stop being written"""
        if count > 5 or not self.log:
            return
        with contextlib.suppress(OSError):
            with open(self.log, "ab") as log:
                log.write(f"[androidbox] {text}\n".encode())

    def play(self, on_sound):
        """Hands the phone's sound to on_sound(pcm) as it arrives, in whole samples, until the session ends. A
        phone too old to share its sound (before Android 11) closes this socket straight away"""
        rest = b""
        try:
            stream = self.sound.makefile("rb")
            while not self.closed:
                packet = read_packet(stream)
                if packet is None:
                    break
                chunk = rest + packet[1]
                whole = len(chunk) - len(chunk) % AUDIO_FRAME
                rest = chunk[whole:]
                if whole:
                    on_sound(chunk[:whole])
        except OSError:
            pass

    def listen(self, on_message):
        stream = self.control.makefile("rb")
        try:
            while not self.closed:
                message = read_device_message(stream)
                if message is None:
                    break
                on_message(*message)
        except (OSError, ValueError):
            pass

    def close(self):
        self.closed = True
        self.release()

    def release(self):
        """Stops the server and lets go of its sockets and port, without ending the session: start() does this to
        try again, and mustn't take back a close() that arrives while it does"""
        for connection in (self.video, self.sound, self.control):
            if connection:
                with contextlib.suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)
                connection.close()
        if self.server and self.server.poll() is None:
            self.server.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.server.wait(timeout=3)
            if self.server.poll() is None:
                self.server.kill()
        if self.port:
            self.adb("forward", "--remove", f"tcp:{self.port}", timeout=5)


class StreamRecorder:
    """Writes the frames of a phone's stream to an mp4. Used for a separate screen, which the phone's own
    screenrecord can't record. Encoding runs on its own thread and skips frames when it falls behind"""
    FPS = 30

    def __init__(self, file):
        self.file = file
        self.frames = queue.Queue(maxsize=8)
        self.began = None
        self.last = None
        self.written = 0
        self.thread = threading.Thread(target=self.write, daemon=True)
        self.thread.start()

    def add(self, frame):
        now = time.monotonic()
        if self.last is not None and now - self.last < 1 / self.FPS:
            return
        self.last = now
        if self.began is None:
            self.began = now
        with contextlib.suppress(queue.Full):
            self.frames.put_nowait((frame, int((now - self.began) * 1000)))

    def write(self):
        container = None
        stream = None
        tick = -1
        try:
            while True:
                item = self.frames.get()
                if item is None:
                    break
                frame, stamp = item
                if container is None:
                    container = av.open(str(self.file), "w")
                    stream = container.add_stream("libx264", rate=self.FPS)
                    # The first frame fixes the size. Turning the phone later squeezes its frames into it
                    stream.width, stream.height = frame.width // 2 * 2, frame.height // 2 * 2
                    stream.pix_fmt = "yuv420p"
                    stream.options = {"preset": "veryfast", "crf": "23"}
                out = frame.reformat(stream.width, stream.height, "yuv420p")
                # In the encoder's own 1/30 s steps, each after the last: two frames a shade over a step apart can
                # round to the same one, which the mp4 writer refuses, losing the whole recording
                tick = max(tick + 1, round(stamp * self.FPS / 1000))
                out.pts = tick
                out.time_base = fractions.Fraction(1, self.FPS)
                for packet in stream.encode(out):
                    container.mux(packet)
                self.written += 1
            if stream:
                for packet in stream.encode():
                    container.mux(packet)
        except (OSError, ValueError, av.error.FFmpegError):
            self.written = 0
        finally:
            if container:
                container.close()

    def finish(self):
        # The writer stops on its own after an error, so never wait on a full queue for it
        with contextlib.suppress(queue.Full):
            self.frames.put(None, timeout=5)
        self.thread.join(15)
        return self.written > 0


class PhoneBridge:
    """What Bridge is to an emulator, for a real phone. The phone view, the controller, keymaps and macros talk to
    it the same way: input arrives as the emulator's own InputEvents, which also lets sync input and recorded
    macros work unchanged"""

    def __init__(self, instance, log=None, bring=None):
        self.instance = instance
        # The app to move onto the separate screen once it's up, when the instance uses one
        self.bring = bring
        self.outbox = queue.Queue()
        self.recording = None
        self.mirrors = []
        self.closed = False
        self.on_frame = None
        self.wanted = None
        self.target = None
        # A second viewer of the picture, apart from the window's, and the size it wants it at
        self.extra = None
        self.extra_size = None
        self.on_clipboard = None
        self.on_volume = None
        # The newest decoded frame, and the one waiting to be drawn. Frames are only converted for drawing on their
        # own thread, newest first, so a slow moment skips frames instead of falling further and further behind
        self.latest = None
        self.waiting = None
        self.arrived = threading.Event()
        self.frame_size = (instance.width, instance.height)
        self.held = {}
        self.meta = 0
        self.failure = None
        # Set once the stream stops on its own: the phone was unplugged or locked adb out, or the server quit
        self.ended = False
        self.speaker = None
        self.recorder = None
        screen = (instance.width, instance.height, instance.density) if instance.separate_screen else None
        self.session = Session(instance.serial, log, screen=screen)
        self.ready = threading.Event()
        threading.Thread(target=self.run, daemon=True).start()
        threading.Thread(target=self.deliver, daemon=True).start()
        threading.Thread(target=self.draw, daemon=True).start()

    def run(self):
        # Only ask the phone for its sound when the PC can play it, so a PC without a sound device leaves it there
        self.speaker = open_speaker()
        if self.speaker:
            self.speaker.level = min(max(self.instance.pc_volume, 0), VOLUME_STEPS)
        self.session.audio = self.speaker is not None and self.instance.serial not in NO_AUDIO
        self.session.note(f"asking the phone for its sound: {self.session.audio}")
        try:
            self.session.start()
        except Exception as error:
            self.failure = str(error)
            self.ended = True
            self.ready.set()
            return
        self.serve()
        # A server that came up and then died before any picture, while it was sending sound, is likely the sound
        # capture crashing it (a Samsung on Android 12 aborts with "stack corruption"). One more try without it
        if self.latest is None and self.session.audio and not self.closed:
            self.session.note("the server died with sound on before any picture; trying again without sound")
            NO_AUDIO.add(self.instance.serial)
            self.session.close()
            self.session = self.new_session()
            self.session.note("asking the phone for its sound: False")
            try:
                self.session.start()
            except Exception as error:
                self.failure = str(error)
                self.ended = True
                self.ready.set()
                return
            self.serve()
        self.ended = True

    def new_session(self):
        screen = (self.instance.width, self.instance.height, self.instance.density) \
            if self.instance.separate_screen else None
        return Session(self.instance.serial, self.session.log, screen=screen)

    def serve(self):
        """Runs the stream of the started session until it ends"""
        session = self.session
        if session.screen:
            session.display_ready.wait(DISPLAY_WAIT)
            if session.display is not None and not self.closed:
                SCREENS[self.instance.serial] = self
                if self.bring:
                    threading.Thread(target=lambda: launch_on(self.instance.serial, self.bring,
                                                              session.display), daemon=True).start()
        self.ready.set()
        threading.Thread(target=lambda: session.listen(self.message), daemon=True).start()
        if session.sound:
            threading.Thread(target=lambda: session.play(self.sound), daemon=True).start()
        session.stream(self.frame)

    def frame(self, frame):
        if self.recorder:
            self.recorder.add(frame)
        self.frame_size = (frame.width, frame.height)
        self.latest = frame
        self.waiting = frame
        self.arrived.set()

    def draw(self):
        while True:
            self.arrived.wait()
            self.arrived.clear()
            if self.closed:
                return
            frame, self.waiting = self.waiting, None
            if frame is not None:
                with contextlib.suppress(ValueError, av.error.FFmpegError):
                    self.show(frame)

    def watch_extra(self, width, height, on_frame):
        """A second viewer of the screen that doesn't disturb the window's. Returns a function that ends it"""
        self.extra_size = (width, height)
        self.extra = on_frame
        # A viewer that arrives while nothing moves still gets the picture that is there
        if self.latest is not None:
            self.waiting = self.latest
            self.arrived.set()

        def stop():
            if self.extra is on_frame:
                self.extra = None

        return stop

    def show(self, frame):
        on_frame, wanted, target = self.on_frame, self.wanted, self.target
        if on_frame and not (wanted and not wanted()):
            # The phone view draws a frame at the size it arrives, the way the emulator sends it: fitted to the view
            fitted = fit(frame.width, frame.height, *target) if target else (frame.width, frame.height)
            on_frame(*rgb_frame(frame, *fitted), 0, 3)
        # After the window's, which a second viewer's picture being encoded would otherwise hold up
        extra = self.extra
        if extra:
            extra(*rgb_frame(frame, *fit(frame.width, frame.height, *self.extra_size)), 0, 3)

    def sound(self, pcm):
        speaker = self.speaker
        # Muting the instance keeps the PC quiet; the phone stays quiet too, since its sound comes here
        if speaker and not self.instance.muted:
            speaker.play(pcm)

    def message(self, kind, value):
        if kind == DEVICE_CLIPBOARD and self.on_clipboard:
            self.on_clipboard(value)

    # Input, the way Bridge takes it

    def send(self, event, record=True):
        self.outbox.put(event)
        if record and self.recording is not None:
            self.recording.append((time.monotonic(), event.SerializeToString()))
        for mirror in self.mirrors:
            mirror.outbox.put(event)

    def replay(self, payload):
        event = pb.InputEvent()
        event.ParseFromString(payload)
        self.send(event, record=False)

    def touch(self, *touches):
        points = [pb.Touch(x=round(x), y=round(y), identifier=identifier, pressure=1 if down else 0)
                  for identifier, x, y, down in touches]
        self.send(pb.InputEvent(touch_event=pb.TouchEvent(touches=points)))

    def key(self, key, kind=pb.KeyboardEvent.keypress):
        self.send(pb.InputEvent(key_event=pb.KeyboardEvent(key=key, eventType=kind)))

    def text(self, text):
        self.send(pb.InputEvent(key_event=pb.KeyboardEvent(text=text, eventType=pb.KeyboardEvent.keypress)))

    def type(self, text):
        self.send(pb.InputEvent(key_event=pb.KeyboardEvent(text=text)))

    def deliver(self):
        self.ready.wait()
        while not self.closed:
            event = self.outbox.get()
            if event is None:
                return
            for message in self.translate(event):
                self.session.send(message)

    def translate(self, event):
        """The scrcpy control messages for one of the emulator's InputEvents"""
        kind = event.WhichOneof("type")
        if kind == "touch_event":
            return self.touch_messages(event.touch_event)
        if kind == "key_event":
            if self.volume_keys(event.key_event):
                return []
            return self.key_messages(event.key_event)
        return []

    def plays_on_pc(self):
        return bool(self.speaker and self.session.sound)

    def volume_keys(self, key):
        """True when a volume key was used up here. While the phone's sound plays on the PC, the keys change the PC's
        volume: the phone's own volume doesn't reach the sound it sends, so they'd do nothing the user can hear"""
        step = {"AudioVolumeUp": 1, "AudioVolumeDown": -1}.get(key.key)
        if not step or not self.plays_on_pc():
            return False
        if key.eventType in (pb.KeyboardEvent.keydown, pb.KeyboardEvent.keypress):
            self.set_pc_volume(self.speaker.level + step)
        return True

    def set_pc_volume(self, level):
        level = min(max(level, 0), VOLUME_STEPS)
        self.speaker.level = level
        self.instance.pc_volume = level
        if self.on_volume:
            self.on_volume(level)

    def touch_messages(self, touch):
        messages = []
        width, height = self.frame_size
        for point in touch.touches:
            # The phone view places touches in the instance's own size; the stream may be smaller or turned
            x = point.x / max(self.instance.width, 1) * width
            y = point.y / max(self.instance.height, 1) * height
            x, y = min(max(x, 0), width - 1), min(max(y, 0), height - 1)
            if point.pressure > 0:
                action = ACTION_MOVE if point.identifier in self.held else ACTION_DOWN
                self.held[point.identifier] = (x, y)
                messages.append(touch_message(action, point.identifier, x, y, width, height, 1.0))
            elif point.identifier in self.held:
                last = self.held.pop(point.identifier)
                # A release reported at 0,0 (the mouse letting go) lifts the finger where it was
                if point.x == 0 and point.y == 0:
                    x, y = last
                messages.append(touch_message(ACTION_UP, point.identifier, x, y, width, height, 0.0))
        return messages

    def key_messages(self, key):
        if key.text and not key.key:
            return text_messages(key.text)
        code = KEYCODES.get(key.key) or KEYCODES.get(key.key.lower() if len(key.key) == 1 else "")
        if code is None:
            return text_messages(key.key) if len(key.key) == 1 and key.eventType != pb.KeyboardEvent.keyup else []
        messages = []
        if key.eventType in (pb.KeyboardEvent.keydown, pb.KeyboardEvent.keypress):
            if key.key in META:
                self.meta |= META[key.key]
            messages.append(keycode_message(ACTION_DOWN, code, meta=self.meta))
        if key.eventType in (pb.KeyboardEvent.keyup, pb.KeyboardEvent.keypress):
            if key.key in META:
                self.meta &= ~META[key.key]
            messages.append(keycode_message(ACTION_UP, code, meta=self.meta))
        return messages

    # The screen

    def watch(self, width, height, on_frame, wanted=None):
        # One stream runs for as long as the phone is connected. A new viewer just starts receiving it, beginning
        # with the last frame so a still screen isn't blank
        self.target = (width, height)
        self.wanted = wanted
        self.on_frame = on_frame
        if self.latest is not None:
            self.waiting = self.latest
            self.arrived.set()

    def unwatch(self):
        self.on_frame = None
        self.wanted = None
        self.target = None

    def screencap(self, timeout=20):
        if self.session.display is not None:
            # screencap only knows the phone's real screens, so a separate one is pictured from its stream
            return self.frame_png()
        result = subprocess.run(adb_command(self.instance.serial, "exec-out", "screencap", "-p"),
                                capture_output=True, timeout=timeout, env=emulator.environment(),
                                **native.quiet_options())
        if result.returncode != 0 or not result.stdout.startswith(b"\x89PNG"):
            raise OSError("手机没有发来截图")
        return result.stdout

    def screenshot(self):
        return self.screencap()

    def start_recording(self, file):
        self.stop_recording()
        self.recorder = StreamRecorder(file)

    def stop_recording(self):
        """Finishes the recording from the stream, True when it saved at least one frame"""
        recorder, self.recorder = self.recorder, None
        return recorder.finish() if recorder else False

    def frame_png(self):
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QImage
        latest = self.latest
        if latest is None:
            raise OSError("手机还没有发来画面")
        data, width, height = rgb_frame(latest)
        image = QImage(data, width, height, width * 3, QImage.Format.Format_RGB888)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        return bytes(buffer.data())

    def scaled(self, width, height):
        """The last streamed frame, scaled to fit width by height, as a QImage"""
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage
        latest = self.latest
        if latest is None:
            image = QImage()
            image.loadFromData(self.screencap(8))
        else:
            data, frame_width, frame_height = rgb_frame(latest)
            image = QImage(data, frame_width, frame_height, frame_width * 3, QImage.Format.Format_RGB888).copy()
        return image.scaled(width, height, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)

    def thumbnail(self, width, height):
        from PySide6.QtCore import QBuffer, QIODevice
        from PySide6.QtGui import QImage
        latest = self.latest
        if latest is None:
            image = self.scaled(width, height)
        else:
            # Converted straight to this size: going through a full size picture costs some twenty times as much
            data, out_width, out_height = rgb_frame(latest, *fit(latest.width, latest.height, width, height))
            image = QImage(data, out_width, out_height, out_width * 3, QImage.Format.Format_RGB888)
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        return bytes(buffer.data())

    def pixels(self, width, height):
        from PySide6.QtGui import QImage
        image = self.scaled(width, height).convertToFormat(QImage.Format.Format_RGB888)
        rows = b"".join(bytes(image.constScanLine(line))[:image.width() * 3] for line in range(image.height()))
        return rows, image.width(), image.height()

    # The rest of what Bridge offers

    def rotate(self, degrees):
        self.session.send(rotate_message())

    def rotation(self):
        width, height = self.frame_size
        return 90 if width > height else 0

    def tilt(self, pitch, turn, base):
        # A real phone has its own motion sensors; there is nothing to fake
        pass

    def shake(self):
        pass

    def locate(self, latitude, longitude, speed=0.0, bearing=0.0):
        # A real phone has its own GPS
        pass

    def set_clipboard(self, text):
        self.session.send(set_clipboard_message(text))

    def watch_clipboard(self, on_text):
        self.on_clipboard = on_text

    def screen_off(self):
        """Turns the phone's own screen off while it keeps streaming"""
        self.session.send(display_power_message(False))

    def close(self):
        self.closed = True
        if SCREENS.get(self.instance.serial) is self:
            del SCREENS[self.instance.serial]
        self.stop_recording()
        self.unwatch()
        self.outbox.put(None)
        self.arrived.set()

        def finish():
            self.session.close()
            if self.speaker:
                self.speaker.close()
        threading.Thread(target=finish, daemon=True).start()


# Finding phones

def devices():
    """[(serial, description)] for every phone adb can use, emulators left out"""
    code, output = emulator.run([str(paths.ADB), "devices", "-l"], 15)
    if code != 0:
        return []
    found = []
    for line in output.splitlines():
        parts = line.split()
        # adb also prints a heading and, when its server wasn't running, lines about starting it
        if len(parts) < 2 or line.startswith(("*", "List of")) or parts[0].startswith("emulator-"):
            continue
        serial, state = parts[0], parts[1]
        details = dict(part.split(":", 1) for part in parts[2:] if ":" in part)
        name = details.get("model", serial).replace("_", " ")
        found.append((serial, state, name))
    return found


def connect(address):
    """(ok, message) for adb connecting to a phone over Wi-Fi at host:port"""
    address = address.strip()
    if ":" not in address:
        address += ":5555"
    code, output = emulator.run([str(paths.ADB), "connect", address], 20)
    ok = code == 0 and ("connected to" in output) and "failed" not in output and "cannot" not in output
    return ok, emulator.last_line(output)


def announced():
    """[(serial, host:port)] for every phone on this network announcing Wi-Fi debugging, which adb finds by mDNS.
    The serial comes from the service's name, adb-<serial>-<random>, and is the phone's own (ro.serialno)"""
    code, output = emulator.run([str(paths.ADB), "mdns", "services"], 10)
    if code != 0:
        return []
    found = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[1].startswith("_adb-tls-connect") and ":" in parts[-1]:
            name = re.match(r"adb-(.+)-[^-]+$", parts[0])
            found.append((name.group(1) if name else "", parts[-1]))
    return found


def wireless_phones():
    """[host:port] for every phone on this network announcing Wi-Fi debugging"""
    return [address for _, address in announced()]


def moved_to(address, serial=""):
    """Where a phone saved at host:port went, or None. Android picks a new port each time Wi-Fi debugging is turned
    on, and the router can give the phone a new address too, so a saved one goes stale. With the phone's serial it
    is found by that. Without it (phones saved before the serial was kept): the one phone on the same host, or else
    the only phone on the network. adb only connects to a phone paired with this PC, so that can't be a stranger's"""
    phones = announced()
    # Still announced there, so the connection failed for some other reason. Unless another phone now has it
    if any(found == address and (not serial or found_serial == serial) for found_serial, found in phones):
        return None
    if serial:
        matches = {found for found_serial, found in phones if found_serial == serial}
    else:
        host = address.rpartition(":")[0]
        matches = {found for _, found in phones if found.rpartition(":")[0] == host}
        if not matches and len(phones) == 1:
            matches = {phones[0][1]}
    return matches.pop() if len(matches) == 1 else None


def phone_serial(address):
    code, output = emulator.run(adb_command(address, "shell", "getprop", "ro.serialno"), 10)
    return output.strip() if code == 0 else ""


def pair(address, code):
    """(ok, message) for Android 11+'s wireless debugging pairing, with the six-digit code the phone shows"""
    result, output = emulator.run([str(paths.ADB), "pair", address.strip(), code.strip()], 30)
    return result == 0 and "Successfully paired" in output, emulator.last_line(output)


def screen_size(serial):
    """(width, height, density) of the phone in its natural (portrait) orientation"""
    code, output = emulator.run(adb_command(serial, "shell", "wm size && wm density"), 15)
    if code != 0:
        return None
    sizes = [line.split(":")[-1].strip() for line in output.splitlines() if "size" in line.lower()]
    densities = [line.split(":")[-1].strip() for line in output.splitlines() if "density" in line.lower()]
    if not sizes:
        return None
    # An "Override size" line comes after the physical one and is what the screen really uses
    width, _, height = sizes[-1].partition("x")
    density = densities[-1] if densities else "420"
    try:
        width, height, density = int(width), int(height), int(density)
    except ValueError:
        return None
    return min(width, height), max(width, height), density


def top_app(serial, display):
    """The package in front on one of the phone's screens, by display id"""
    code, output = emulator.run(adb_command(serial, "shell", "dumpsys", "activity", "activities"), 10)
    if code != 0:
        return None
    return top_app_in(output, display)


def top_app_in(dump, display):
    section = None
    for line in dump.splitlines():
        heading = re.match(r"\s*Display #(\d+)", line)
        if heading:
            section = int(heading.group(1))
            continue
        if section == display and ("ResumedActivity" in line):
            match = re.search(r"ActivityRecord\{\S+ u\d+ ([^/\s]+)/", line)
            if match:
                return match.group(1)
    return None


def launch_on(serial, package, display):
    """Opens an app on one of the phone's screens. An app already running moves there as it is"""
    code, output = emulator.run(adb_command(serial, "shell", "cmd", "package", "resolve-activity", "--brief",
                                            "-a", "android.intent.action.MAIN", "-c",
                                            "android.intent.category.LAUNCHER", package), 15)
    component = output.split()[-1] if code == 0 and output.split() else ""
    if "/" not in component:
        return False
    code, _ = emulator.run(adb_command(serial, "shell", "am", "start", "--display", str(display), "-a",
                                       "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER",
                                       "-n", component), 20)
    return code == 0


def android_version(serial):
    code, output = emulator.run(adb_command(serial, "shell", "getprop", "ro.build.version.release"), 10)
    return output.strip() if code == 0 else ""


class RealPhone(emulator.Emulator):
    """The part of Emulator a real phone can do. Everything that goes through adb works as it is; what needs the
    emulator's console or its process (snapshots, network shaping, ad blocking by DNS, eco mode) does nothing"""
    REMOTE_RECORDING = "/sdcard/androidbox-recording.mp4"

    def __init__(self, instance):
        super().__init__(instance)
        self.active = False
        self.recorder = None
        # The recording of a separate screen. Kept here, as the bridge it takes frames from can be replaced
        self.stream_recorder = None
        # Set when the phone was found at a new address or its serial was learned, for whoever keeps the saved
        # instances to save it
        self.moved = False
        # True while a Wi-Fi phone is being connected to, which counts as starting rather than off
        self.connecting = False

    @property
    def wireless(self):
        return ":" in self.instance.device

    def start(self, wipe=False, fresh=False):
        self.active = True
        self.started = time.monotonic()
        if self.wireless:
            self.connecting = True
            threading.Thread(target=self.reconnect, daemon=True).start()

    def reconnect(self):
        try:
            address = self.reachable()
            if not address:
                return
            if address != self.instance.device:
                self.instance.device = address
                self.moved = True
            self.learn_serial()
        finally:
            self.connecting = False

    def reachable(self):
        """The address the phone answers on, now connected, or None"""
        saved, serial = self.instance.device, self.instance.phone_serial
        # With the serial, adb's mDNS list says at once where the phone is now, so a stale address isn't waited on
        if serial:
            address = moved_to(saved, serial)
            if address and connect(address)[0]:
                return address
        if connect(saved)[0]:
            return saved
        if not serial:
            address = moved_to(saved)
            if address and connect(address)[0]:
                return address
        return None

    def learn_serial(self):
        if not self.instance.phone_serial:
            serial = phone_serial(self.instance.device)
            if serial:
                self.instance.phone_serial = serial
                self.moved = True

    def stop(self):
        self.active = False
        self.stop_screen_recorder()
        if self.wireless:
            emulator.run([str(paths.ADB), "disconnect", self.instance.device], 10)

    def running(self):
        if not self.active:
            return False
        if self.connecting:
            # Not booted yet, so the instance shows as starting instead of off
            return True
        code, output = self.adb("get-state", timeout=5)
        return code == 0 and output.strip() == "device"

    def booted(self):
        if self.connecting:
            return False
        code, output = self.adb("shell", "getprop", "sys.boot_completed", timeout=5)
        return code == 0 and output.strip() == "1"

    def fully_stopped(self):
        return not self.active

    def crashed(self):
        return False

    def stuck(self):
        return False

    def hung(self):
        return False

    def grpc_token(self):
        # No stream until the phone is connected
        return "phone" if self.active and not self.connecting else None

    def usage(self):
        return None

    def set_priority(self, eco):
        pass

    def set_network(self, profile):
        return False

    def block_ads(self, enabled):
        # Ad blocking changes the phone's private DNS, which is the owner's own setting on a real phone
        pass

    def map_gamepad(self):
        pass

    def set_music_muted(self, muted):
        # The phone's sound plays on the PC, which muting the instance silences there (PhoneBridge.sound). Muting
        # the phone itself would also turn on Do Not Disturb, which is the owner's own setting
        pass

    def set_frame_rate(self, fps):
        # The phone's refresh rate is its owner's setting too
        pass

    def keep_awake(self):
        # With a separate screen the phone's own screen is its owner's to turn off
        if self.display is None:
            self.adb("shell", "input", "keyevent", "KEYCODE_WAKEUP", timeout=10)

    @property
    def screen(self):
        return SCREENS.get(self.instance.serial)

    @property
    def display(self):
        screen = self.screen
        return screen.session.display if screen else None

    def launch(self, package):
        display = self.display
        if display is None or not launch_on(self.instance.serial, package, display):
            super().launch(package)

    def open_url(self, url):
        display = self.display
        if display is None:
            return super().open_url(url)
        return self.adb("shell", "am", "start", "--display", str(display), "-a", "android.intent.action.VIEW",
                        "-d", f"'{url}'", timeout=20)

    def foreground_app(self):
        display = self.display
        return super().foreground_app() if display is None else top_app(self.instance.serial, display)

    def snapshots(self):
        return []

    def save_snapshot(self, name):
        return False

    def load_snapshot(self, name):
        return False

    def delete_snapshot(self, name):
        return False

    def kill(self):
        pass

    def qemu_pid(self):
        return None

    @property
    def recording(self):
        return paths.DATA / f"{self.instance.id}.mp4"

    def start_recording(self):
        self.stop_screen_recorder()
        screen = self.screen
        if screen:
            self.recording.unlink(missing_ok=True)
            screen.start_recording(self.recording)
            self.stream_recorder = screen.recorder
            return True
        self.adb("shell", "rm", "-f", self.REMOTE_RECORDING, timeout=10)
        display = [] if self.display is None else ["--display-id", str(self.display)]
        self.recorder = subprocess.Popen(
            adb_command(self.instance.serial, "shell", "screenrecord", *display, "--time-limit", "180",
                        self.REMOTE_RECORDING),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=emulator.environment(), **native.quiet_options())
        time.sleep(1)
        return self.recorder.poll() in (None, 0)

    def stop_screen_recorder(self):
        recorder, self.recorder = self.recorder, None
        if recorder and recorder.poll() is None:
            # screenrecord only finishes the file when it is interrupted, not when adb is killed
            self.adb("shell", "pkill", "-INT", "screenrecord", timeout=10)
            with contextlib.suppress(subprocess.TimeoutExpired):
                recorder.wait(timeout=10)
            if recorder.poll() is None:
                recorder.kill()

    def stop_recording(self, destination):
        recorder, self.stream_recorder = self.stream_recorder, None
        if recorder:
            screen = self.screen
            if screen and screen.recorder is recorder:
                screen.recorder = None
            # The bridge may have finished it already, when it closed; finishing again only waits for that
            if not recorder.finish():
                return False
            shutil.move(self.recording, destination)
            return destination.exists()
        self.stop_screen_recorder()
        time.sleep(0.5)
        ok, _ = self.pull(self.REMOTE_RECORDING, destination)
        self.adb("shell", "rm", "-f", self.REMOTE_RECORDING, timeout=10)
        return ok and destination.exists()
