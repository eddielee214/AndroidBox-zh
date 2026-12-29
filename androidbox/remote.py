"""Remote play: a small web server that shows a running instance in a browser on another device and takes taps, keys
and text from it. This file is the part that doesn't need Qt: the HTTP server, the key check, validating what the
browser sends and the MJPEG framing. androidbox/ui/remote.py connects it to the windows and instances"""
import hmac
import http.server
import json
import math
import os
import secrets
import socket
import threading
import time
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, unquote, urlsplit

DEFAULT_PORT = 5190
BOUNDARY = "androidboxframe"
COOKIE = "androidbox_key"
# A batch of events is a few hundred bytes. Anything much bigger than this isn't one
MAX_BODY = 64 * 1024
MAX_EVENTS = 200
MAX_TEXT = 500
# Fingers at once: a phone's screen can't tell the browser about more than this many
TOUCH_SLOTS = 5
# The keys a browser may press, and the key names the emulator and the phone bridge know them by
KEYS = {"BACK": "GoBack", "HOME": "GoHome", "APP_SWITCH": "AppSwitch", "ENTER": "Enter", "BACKSPACE": "Backspace"}
TOUCHES = ("下", "move", "上")
# A browser that hasn't asked for anything in this long has gone, for the "connected" count
CLIENT_SECONDS = 10
# A browser that comes back after this long is announced again
CLIENT_RETURN_SECONDS = 30
STREAM_WAIT = 1.0
# How much of a stream may wait in the PC's send buffer. Kept to about two pictures, so on a slow connection the
# browser gets the newest picture late instead of every old one later and later
STREAM_BUFFER = 128 * 1024


class BadRequest(ValueError):
    pass


def new_key():
    return secrets.token_urlsafe(16)


def key_matches(expected, given):
    """Compares in constant time, so how long it takes says nothing about how much of a guess was right"""
    if not expected or not given:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), given.encode("utf-8", "replace"))


def number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise BadRequest(f"{name} must be a number")
    return float(value)


def parse_event(item):
    if not isinstance(item, dict):
        raise BadRequest("An event must be an object")
    kind = item.get("t")
    if kind in TOUCHES:
        slot = item.get("id", 0)
        if isinstance(slot, bool) or not isinstance(slot, int) or not 0 <= slot < TOUCH_SLOTS:
            raise BadRequest(f"id must be a whole number from 0 to {TOUCH_SLOTS - 1}")
        x, y = number(item.get("x"), "x"), number(item.get("y"), "y")
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise BadRequest("x and y must be between 0 and 1")
        return {"t": kind, "id": slot, "x": x, "y": y}
    if kind == "key":
        name = item.get("name")
        if name not in KEYS:
            raise BadRequest("Unknown key")
        return {"t": "key", "name": name}
    if kind == "text":
        text = item.get("text")
        if not isinstance(text, str) or not text or len(text) > MAX_TEXT:
            raise BadRequest(f"text must be 1 to {MAX_TEXT} characters")
        if not all(character.isprintable() for character in text):
            raise BadRequest("text can't hold control characters")
        return {"t": "text", "text": text}
    raise BadRequest("Unknown kind of event")


def parse_events(body):
    """The events in a request body: {"events": [...]}, each checked. Raises BadRequest for anything else"""
    if len(body) > MAX_BODY:
        raise BadRequest("Too much at once")
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise BadRequest("The body isn't JSON") from None
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list) or len(events) > MAX_EVENTS:
        raise BadRequest(f"events must be a list of at most {MAX_EVENTS}")
    return [parse_event(item) for item in events]


def device_point(u, v, rotation, width, height):
    """Where a point of the picture on screen (as fractions) is on the device's own, unturned screen"""
    if rotation == 1:
        return (1 - v) * width, u * height
    if rotation == 2:
        return (1 - u) * width, (1 - v) * height
    if rotation == 3:
        return v * width, (1 - u) * height
    return u * width, v * height


def frame_part(jpeg):
    """One picture of an MJPEG stream, with the headers the browser needs to cut it out"""
    head = f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n"
    return head.encode("ascii") + jpeg + b"\r\n"


def local_address():
    """This PC's address on the network, as the others see it. Connecting a UDP socket sends nothing: it only makes
    the system pick the way out"""
    for target in ("10.255.255.255", "192.168.255.255"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect((target, 9))
                address = probe.getsockname()[0]
            if address and not address.startswith("127."):
                return address
        except OSError:
            continue
    return "127.0.0.1"


def link(address, port, key):
    # The key is after the #, which the browser never sends, so it stays out of logs and referrers
    return f"http://{address}:{port}/#k={key}"


class Frames:
    """The newest picture of one instance's screen, for any number of streams to wait on"""

    def __init__(self):
        self.condition = threading.Condition()
        self.sequence = 0
        self.jpeg = None
        self.rotation = 0
        self.viewers = 0
        self.closed = False

    def publish(self, jpeg, rotation=0):
        with self.condition:
            self.sequence += 1
            self.jpeg = jpeg
            self.rotation = rotation
            self.condition.notify_all()

    def wait(self, seen, timeout):
        """The next picture after the one numbered seen, as (number, jpeg), or (seen, None) if none came in time"""
        with self.condition:
            if self.sequence == seen and not self.closed:
                self.condition.wait(timeout)
            if self.sequence == seen:
                return seen, None
            return self.sequence, self.jpeg

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Androidbox"
    # A reply is written as headers and then body, and Nagle's algorithm holds the body until the browser has
    # acknowledged the headers, which added some 40 ms to every touch
    disable_nagle_algorithm = True
    # An idle or stalled connection is dropped after this, which also ends a stream to a browser that went away
    timeout = 30

    def log_message(self, *args):
        # Never: the request line can hold the key
        pass

    def end_headers(self):
        for name, value in (("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                            ("Referrer-Policy", "no-referrer"),
                            ("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; "
                                                        "style-src 'unsafe-inline'; img-src 'self'; "
                                                        "frame-ancestors 'none'")):
            self.send_header(name, value)
        super().end_headers()

    def reply(self, status, body=b"", kind="text/plain; charset=utf-8", headers=()):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def reply_json(self, status, value):
        self.reply(status, json.dumps(value), "application/json")

    def refuse(self):
        # The page's own script looks for a #k= in the address and comes back with it, the one way a link that
        # carries the key after the # can get it to the server without it showing in a log
        self.close_connection = True
        self.reply(403, self.server.remote.refusal, "text/html; charset=utf-8")

    def given_key(self):
        key = self.headers.get("X-Key")
        if key:
            return key
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        morsel = cookies.get(COOKIE)
        return morsel.value if morsel else None

    def authorized(self):
        return key_matches(self.server.remote.key, self.given_key())

    def do_GET(self):
        remote = self.server.remote
        parts = urlsplit(self.path)
        path = parts.path
        if path == "/" and "k" in parse_qs(parts.query):
            return self.accept_link(parse_qs(parts.query)["k"][0])
        if not self.authorized():
            return self.refuse()
        remote.touch(self.client_address[0])
        if path == "/":
            return self.reply(200, remote.page, "text/html; charset=utf-8")
        if path == "/api/instances":
            return self.reply_json(200, {"instances": remote.backend.instances()})
        if path.startswith("/screen/"):
            return self.stream(unquote(path[len("/screen/"):]))
        self.reply(404, "Not found")

    def accept_link(self, key):
        # The key from a link becomes a cookie, and the address goes back to a plain one
        if not key_matches(self.server.remote.key, key):
            return self.refuse()
        cookie = f"{COOKIE}={key}; Path=/; HttpOnly; SameSite=Strict"
        self.reply(302, headers=(("Location", "/"), ("Set-Cookie", cookie)))

    def do_POST(self):
        if not self.authorized():
            self.refuse()
            return
        remote = self.server.remote
        path = urlsplit(self.path).path
        if not path.startswith("/input/"):
            self.close_connection = True
            return self.reply(404, "Not found")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            size = -1
        if not 0 <= size <= MAX_BODY:
            # The body isn't read, so this connection can't be used again
            self.close_connection = True
            return self.reply_json(413 if size > MAX_BODY else 400, {"error": "Send a body of a sensible size"})
        body = self.rfile.read(size)
        try:
            events = parse_events(body)
        except BadRequest as error:
            return self.reply_json(400, {"error": str(error)})
        remote.touch(self.client_address[0])
        if not remote.backend.send(unquote(path[len("/input/"):]), events):
            return self.reply_json(404, {"error": "那个实例没有在运行"})
        self.reply_json(200, {"ok": True})

    def stream(self, instance):
        remote = self.server.remote
        frames = remote.backend.watch(instance)
        if frames is None:
            return self.reply(404, "那个实例没有在运行")
        generation = remote.generation
        self.close_connection = True
        try:
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, STREAM_BUFFER)
        except OSError:
            pass
        try:
            self.send_response(200)
            self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
            self.end_headers()
            seen = 0
            while remote.running and remote.generation == generation and not frames.closed:
                seen, jpeg = frames.wait(seen, STREAM_WAIT)
                remote.touch(self.client_address[0])
                if jpeg is not None:
                    self.wfile.write(frame_part(jpeg))
                    self.wfile.flush()
        except OSError:
            pass
        finally:
            remote.backend.unwatch(instance, frames)


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    # Windows lets a second program take over a port that is in use when this is on
    allow_reuse_address = os.name != "nt"


class Remote:
    """The server and what it knows about who is using it. The backend is what it serves: instances() lists the
    ones to offer as dicts, watch(id) returns the Frames of one (or None) and unwatch(id, frames) lets go of it,
    send(id, events) gives it input and returns whether it was taken, and arrived(address) is told when a browser
    shows up that wasn't there a moment ago"""

    def __init__(self, backend, key, port=DEFAULT_PORT, host="0.0.0.0"):
        from .remote_page import PAGE, REFUSAL
        self.backend = backend
        self.key = key
        self.port = port
        self.host = host
        self.page = PAGE
        self.refusal = REFUSAL
        self.running = False
        # Raised whenever the key changes, so streams that were opened with the old one end
        self.generation = 0
        self.server = None
        self.thread = None
        self.clients = {}
        self.lock = threading.Lock()

    def start(self):
        """Starts listening. Raises OSError when the port can't be had, for instance when something else has it"""
        if self.running:
            return
        self.server = Server((self.host, self.port), Handler)
        self.server.remote = self
        self.port = self.server.server_address[1]
        self.running = True
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        self.thread.start()

    def stop(self):
        if not self.running:
            return
        self.running = False
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self.clients = {}

    def set_key(self, key):
        self.key = key
        self.generation += 1

    def touch(self, address):
        now = time.monotonic()
        with self.lock:
            before = self.clients.get(address)
            self.clients[address] = now
        if before is None or now - before > CLIENT_RETURN_SECONDS:
            self.backend.arrived(address)

    def connected(self):
        """The addresses that asked for something lately"""
        now = time.monotonic()
        with self.lock:
            return sorted(address for address, seen in self.clients.items() if now - seen < CLIENT_SECONDS)
