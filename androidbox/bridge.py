import contextlib
import mmap
import queue
import threading
import time

import grpc
from google.protobuf import empty_pb2

from .proto import emulator_controller_pb2 as pb
from .proto import emulator_controller_pb2_grpc as rpc

KEYDOWN = pb.KeyboardEvent.keydown
KEYUP = pb.KeyboardEvent.keyup
KEYPRESS = pb.KeyboardEvent.keypress
# Seconds to wait for the first shared-memory frame before falling back to plain images
SHARED_FRAME_WAIT = 5


def booted(port, token):
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            status = rpc.EmulatorControllerStub(channel).getStatus(
                empty_pb2.Empty(), metadata=[("authorization", f"Bearer {token}")], timeout=3)
    except grpc.RpcError:
        return False
    return status.booted


class Bridge:
    def __init__(self, port, token, frames=None):
        self.channel = grpc.insecure_channel(f"127.0.0.1:{port}",
                                             options=[("grpc.max_receive_message_length", 256 << 20)])
        self.stub = rpc.EmulatorControllerStub(self.channel)
        self.metadata = [("authorization", f"Bearer {token}")]
        self.frames = frames
        # Set once the emulator has refused a shared-memory screen, so later streams go straight to plain images
        self.copy_frames = False
        self.fallback = threading.RLock()
        self.outbox = queue.Queue()
        self.screen = None
        self.recording = None
        self.mirrors = []
        self.closed = False
        # Older emulators (the one Android 4.1 runs on) have no input stream, only one call per event
        self.one_by_one = False
        threading.Thread(target=self.deliver, daemon=True).start()

    def deliver(self):
        while not self.closed:
            live = threading.Event()
            live.set()
            try:
                if self.one_by_one:
                    self.deliver_one_by_one()
                else:
                    self.stub.streamInputEvent(self.pending(live), metadata=self.metadata)
            except grpc.RpcError as error:
                if error.code() == grpc.StatusCode.UNIMPLEMENTED and not self.one_by_one:
                    self.one_by_one = True
                else:
                    time.sleep(0.5)
            except ValueError:
                # gRPC's way of saying the channel was closed between the check above and the call
                if self.closed:
                    return
                raise
            finally:
                live.clear()

    def pending(self, live):
        """The events for one go at the input stream. gRPC reads them on a thread of its own that outlives a
        stream which failed, and left waiting on the outbox it would swallow the next tap or key. So it only
        waits a moment at a time, stops once its stream is over, and hands back an event it took too late"""
        while live.is_set() and not self.closed:
            try:
                event = self.outbox.get(timeout=0.5)
            except queue.Empty:
                continue
            if event is None:
                return
            if not live.is_set():
                # Back at the front, so a press can't end up after its own release
                with self.outbox.mutex:
                    self.outbox.queue.appendleft(event)
                    self.outbox.not_empty.notify()
                return
            yield event

    def deliver_one_by_one(self):
        calls = {"key_event": self.stub.sendKey, "touch_event": self.stub.sendTouch,
                 "mouse_event": self.stub.sendMouse, "wheel_event": self.stub.injectWheel}
        while not self.closed:
            event = self.outbox.get()
            kind = event.WhichOneof("type") if event is not None else None
            if kind in calls:
                calls[kind](getattr(event, kind), metadata=self.metadata, timeout=10)

    def request(self, method, message=None, timeout=10):
        return getattr(self.stub, method)(message or empty_pb2.Empty(), metadata=self.metadata, timeout=timeout)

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

    def key(self, key, kind=KEYPRESS):
        self.send(pb.InputEvent(key_event=pb.KeyboardEvent(key=key, eventType=kind)))

    def text(self, text):
        # The character itself, so the emulator doesn't map it through a US keyboard layout
        self.send(pb.InputEvent(key_event=pb.KeyboardEvent(text=text, eventType=KEYPRESS)))

    def type(self, text):
        self.send(pb.InputEvent(key_event=pb.KeyboardEvent(text=text)))

    def shared_frames(self, width, height):
        if not self.frames or self.copy_frames:
            return None, None
        size = width * height * 4
        path = self.frames.with_name(f"{self.frames.stem}-{size}.frame")
        for stale in self.frames.parent.glob(f"{self.frames.stem}-*.frame"):
            if stale != path:
                with contextlib.suppress(OSError):
                    stale.unlink()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists() or path.stat().st_size < size:
                path.write_bytes(bytes(size))
            with open(path, "r+b") as file:
                view = mmap.mmap(file.fileno(), size)
        except (OSError, ValueError):
            return None, None
        return view, pb.ImageTransport(channel=pb.ImageTransport.MMAP, handle="file:///" + path.as_posix())

    def watch(self, width, height, on_frame, wanted=None):
        """Streams the screen to on_frame. wanted() is asked before each frame is copied out of shared memory,
        so a frame the caller would only throw away (eco mode drops most of them) costs nothing"""
        self.unwatch()
        view, transport = self.shared_frames(width, height)
        if view:
            request = pb.ImageFormat(format=pb.ImageFormat.RGBA8888, width=width, height=height, transport=transport)
        else:
            request = pb.ImageFormat(format=pb.ImageFormat.RGB888, width=width, height=height)
        self.screen = call = self.stub.streamScreenshot(request, metadata=self.metadata)
        arrived = threading.Event()

        def pump():
            try:
                for image in call:
                    arrived.set()
                    if wanted and not wanted():
                        continue
                    shape = image.format
                    if image.image:
                        depth = len(image.image) // max(shape.width * shape.height, 1)
                        on_frame(image.image, shape.width, shape.height, shape.rotation.rotation, depth)
                    elif view:
                        pixels = view[:shape.width * shape.height * 4]
                        on_frame(pixels, shape.width, shape.height, shape.rotation.rotation, 4)
            except grpc.RpcError:
                pass
            finally:
                if view:
                    view.close()
                    give_up()

        def give_up():
            # An emulator that rejects the shared memory file ("Rejected shared memory handle") sends nothing
            # or ends the stream, which left the screen blank. Ask again for plain images instead
            with self.fallback:
                if arrived.is_set() or self.screen is not call or self.closed:
                    return
                self.copy_frames = True
                with contextlib.suppress(ValueError, grpc.RpcError):
                    self.watch(width, height, on_frame, wanted)

        if view:
            timer = threading.Timer(SHARED_FRAME_WAIT, give_up)
            timer.daemon = True
            timer.start()
        threading.Thread(target=pump, daemon=True).start()

    def watch_extra(self, width, height, on_frame):
        """A second screen stream, alongside the window's, that anything else can use without disturbing it. It asks
        for plain images, since shared memory is the window's. Returns a function that ends it"""
        request = pb.ImageFormat(format=pb.ImageFormat.RGB888, width=width, height=height)
        call = self.stub.streamScreenshot(request, metadata=self.metadata)

        def pump():
            try:
                for image in call:
                    shape = image.format
                    if image.image:
                        on_frame(image.image, shape.width, shape.height, shape.rotation.rotation, 3)
            except grpc.RpcError:
                pass

        threading.Thread(target=pump, daemon=True).start()
        return call.cancel

    def unwatch(self):
        if self.screen:
            self.screen.cancel()
            self.screen = None

    def rotate(self, degrees):
        self.request("setPhysicalModel", pb.PhysicalModelValue(
            target=pb.PhysicalModelValue.ROTATION, value=pb.ParameterValue(data=[0, 0, degrees])))

    def rotation(self):
        model = self.request("getPhysicalModel", pb.PhysicalModelValue(target=pb.PhysicalModelValue.ROTATION))
        return round(model.value.data[2]) if len(model.value.data) > 2 else 0

    def tilt(self, pitch, turn, base):
        # Tips the device forward by pitch degrees and turns it in its own plane, like a steering wheel
        self.request("setPhysicalModel", pb.PhysicalModelValue(
            target=pb.PhysicalModelValue.ROTATION, value=pb.ParameterValue(data=[pitch, 0, base + turn])), timeout=3)

    def shake(self):
        for amplitude in (3.0, 0.0):
            self.request("setPhysicalModel", pb.PhysicalModelValue(
                target=pb.PhysicalModelValue.AMBIENT_MOTION, value=pb.ParameterValue(data=[amplitude])))
            time.sleep(1.2)

    def locate(self, latitude, longitude):
        self.request("setGps", pb.GpsState(passiveUpdate=True, latitude=latitude, longitude=longitude,
                                           altitude=10, satellites=12))

    def screenshot(self):
        return self.request("getScreenshot", pb.ImageFormat(format=pb.ImageFormat.PNG), timeout=20).image

    def pixels(self, width, height):
        # A small raw picture of the screen for macro wait steps: (bytes, width, height), no PNG to decode
        reply = self.request("getScreenshot", pb.ImageFormat(format=pb.ImageFormat.RGB888, width=width, height=height),
                             timeout=8)
        return reply.image, reply.format.width or width, reply.format.height or height

    def thumbnail(self, width, height):
        # A small picture of the screen, scaled by the emulator, for the instance cards
        return self.request("getScreenshot", pb.ImageFormat(format=pb.ImageFormat.PNG, width=width, height=height),
                            timeout=8).image

    def set_clipboard(self, text):
        self.request("setClipboard", pb.ClipData(text=text))

    def watch_clipboard(self, on_text):
        def pump():
            try:
                for clip in self.stub.streamClipboard(empty_pb2.Empty(), metadata=self.metadata):
                    on_text(clip.text)
            except grpc.RpcError:
                pass

        threading.Thread(target=pump, daemon=True).start()

    def close(self):
        self.closed = True
        self.unwatch()
        self.outbox.put(None)
        self.channel.close()
