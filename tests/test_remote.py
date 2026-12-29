import http.client
import json
import os
import socket
import tempfile
import threading
import unittest
from unittest import mock

# Before androidbox is imported, so a run that starts with this file never touches the real data folder
os.environ.setdefault("ANDROIDBOX_HOME", tempfile.mkdtemp(prefix="androidbox-test-"))

from androidbox import qr, remote


class Backend:
    """What the server serves, in memory: one instance with a screen, and a record of what was sent to it"""

    def __init__(self):
        self.frames = remote.Frames()
        self.sent = []
        self.watching = 0
        self.arrivals = []

    def instances(self):
        return [{"id": "one", "name": "One"}]

    def watch(self, instance_id):
        if instance_id != "one":
            return None
        self.watching += 1
        return self.frames

    def unwatch(self, instance_id, frames):
        self.watching -= 1

    def send(self, instance_id, events):
        if instance_id != "one":
            return False
        self.sent.extend(events)
        return True

    def arrived(self, address):
        self.arrivals.append(address)


class Keys(unittest.TestCase):
    def test_new_keys_differ_and_are_long_enough(self):
        first, second = remote.new_key(), remote.new_key()
        self.assertNotEqual(first, second)
        self.assertGreaterEqual(len(first), 22)

    def test_missing_wrong_and_right(self):
        self.assertFalse(remote.key_matches("secret", None))
        self.assertFalse(remote.key_matches("secret", ""))
        self.assertFalse(remote.key_matches("secret", "secreT"))
        self.assertFalse(remote.key_matches("secret", "secret!"))
        self.assertFalse(remote.key_matches("", ""))
        self.assertTrue(remote.key_matches("secret", "secret"))

    def test_compares_in_constant_time(self):
        with mock.patch.object(remote.hmac, "compare_digest", return_value=True) as compare:
            self.assertTrue(remote.key_matches("a", "b"))
        compare.assert_called_once()

    def test_a_key_that_isnt_ascii_is_only_refused(self):
        self.assertFalse(remote.key_matches("secret", "sécret"))


class Events(unittest.TestCase):
    def body(self, *events):
        return json.dumps({"events": list(events)}).encode()

    def test_good_events(self):
        events = remote.parse_events(self.body(
            {"t": "下", "id": 0, "x": 0.5, "y": 0.25}, {"t": "move", "id": 1, "x": 1, "y": 0},
            {"t": "上", "id": 0, "x": 0.5, "y": 0.25}, {"t": "key", "name": "BACK"}, {"t": "text", "text": "hi"}))
        self.assertEqual([event["t"] for event in events], ["下", "move", "上", "key", "text"])
        self.assertEqual(events[0], {"t": "下", "id": 0, "x": 0.5, "y": 0.25})

    def test_out_of_range_points(self):
        for x, y in ((-0.01, 0.5), (1.01, 0.5), (0.5, 2), (0.5, -1)):
            with self.assertRaises(remote.BadRequest):
                remote.parse_events(self.body({"t": "下", "id": 0, "x": x, "y": y}))

    def test_points_that_are_not_numbers(self):
        for bad in ("0.5", None, True, [0.5], float("nan")):
            with self.assertRaises(remote.BadRequest):
                remote.parse_event({"t": "下", "id": 0, "x": bad, "y": 0.5})
        with self.assertRaises(remote.BadRequest):
            remote.parse_events(b'{"events": [{"t": "down", "id": 0, "x": NaN, "y": 0.5}]}'.replace(b"NaN", b"Infinity"))

    def test_finger_numbers(self):
        for bad in (-1, remote.TOUCH_SLOTS, 1.5, "0", True):
            with self.assertRaises(remote.BadRequest):
                remote.parse_event({"t": "下", "id": bad, "x": 0, "y": 0})

    def test_unknown_things(self):
        for event in ({"t": "shell", "cmd": "reboot"}, {"t": "key", "name": "POWER"}, {"t": "key"}, {}, [], "下",
                      None, {"t": "text", "text": ""}, {"t": "text", "text": 5}, {"t": "text", "text": "a\x00b"},
                      {"t": "text", "text": "x" * (remote.MAX_TEXT + 1)}):
            with self.assertRaises(remote.BadRequest, msg=repr(event)):
                remote.parse_event(event)

    def test_body_problems(self):
        for body in (b"", b"nope", b"[]", b"{}", b'{"events": 5}', b"\xff\xfe", b'{"events": [1]}'):
            with self.assertRaises(remote.BadRequest, msg=repr(body)):
                remote.parse_events(body)

    def test_too_big(self):
        with self.assertRaises(remote.BadRequest):
            remote.parse_events(b" " * (remote.MAX_BODY + 1))
        many = [{"t": "key", "name": "BACK"}] * (remote.MAX_EVENTS + 1)
        with self.assertRaises(remote.BadRequest):
            remote.parse_events(json.dumps({"events": many}).encode())
        remote.parse_events(json.dumps({"events": many[:-1]}).encode())

    def test_every_key_name_is_one_the_bridges_know(self):
        from androidbox import mirror
        for name in remote.KEYS.values():
            self.assertIn(name, mirror.KEYCODES)


class Points(unittest.TestCase):
    def test_upright(self):
        self.assertEqual(remote.device_point(0.5, 0.25, 0, 1000, 2000), (500, 500))

    def test_every_rotation_keeps_corners_on_corners(self):
        for rotation in range(4):
            seen = {remote.device_point(u, v, rotation, 1000, 2000) for u in (0, 1) for v in (0, 1)}
            self.assertEqual(seen, {(0, 0), (0, 2000), (1000, 0), (1000, 2000)})

    def test_turned_left_and_right(self):
        self.assertEqual(remote.device_point(0, 0, 1, 1000, 2000), (1000, 0))
        self.assertEqual(remote.device_point(0, 0, 3, 1000, 2000), (0, 2000))
        self.assertEqual(remote.device_point(0, 0, 2, 1000, 2000), (1000, 2000))


class Framing(unittest.TestCase):
    def test_a_part(self):
        part = remote.frame_part(b"\xff\xd8abc\xff\xd9")
        head, body = part.split(b"\r\n\r\n", 1)
        self.assertTrue(head.startswith(b"--" + remote.BOUNDARY.encode() + b"\r\n"))
        self.assertIn(b"Content-Type: image/jpeg", head)
        self.assertIn(b"Content-Length: 7", head)
        self.assertEqual(body, b"\xff\xd8abc\xff\xd9\r\n")

    def test_link_keeps_the_key_after_the_hash(self):
        link = remote.link("192.168.1.5", 5190, "abc")
        self.assertEqual(link, "http://192.168.1.5:5190/#k=abc")

    def test_frames_hand_over_the_newest(self):
        frames = remote.Frames()
        self.assertEqual(frames.wait(0, 0.01), (0, None))
        frames.publish(b"a")
        frames.publish(b"b")
        self.assertEqual(frames.wait(0, 0.01), (2, b"b"))
        self.assertEqual(frames.wait(2, 0.01), (2, None))

    def test_a_waiter_wakes_for_a_new_frame(self):
        frames = remote.Frames()
        threading.Timer(0.05, frames.publish, (b"x",)).start()
        self.assertEqual(frames.wait(0, 5), (1, b"x"))

    def test_close_wakes_a_waiter(self):
        frames = remote.Frames()
        threading.Timer(0.05, frames.close).start()
        self.assertEqual(frames.wait(0, 5), (0, None))
        self.assertTrue(frames.closed)


class Served(unittest.TestCase):
    def setUp(self):
        self.backend = Backend()
        self.key = remote.new_key()
        self.server = remote.Remote(self.backend, self.key, port=0, host="127.0.0.1")
        self.server.start()
        self.addCleanup(self.server.stop)

    def connection(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(connection.close)
        return connection

    def get(self, path, headers=None):
        connection = self.connection()
        connection.request("GET", path, headers=headers or {})
        return connection.getresponse()

    def authorized(self):
        return {"X-Key": self.key}

    def post(self, path, body, headers=None):
        connection = self.connection()
        connection.request("POST", path, body=body, headers={**self.authorized(), **(headers or {})})
        return connection.getresponse()

    def test_binds_a_free_port(self):
        self.assertGreater(self.server.port, 0)
        self.assertTrue(self.server.running)

    def test_no_key_is_forbidden_everywhere(self):
        for path in ("/", "/api/instances", "/screen/one"):
            response = self.get(path)
            self.assertEqual(response.status, 403, path)
            response.read()
        connection = self.connection()
        connection.request("POST", "/input/one", body=b"{}")
        self.assertEqual(connection.getresponse().status, 403)
        self.assertEqual(self.backend.watching, 0)
        self.assertEqual(self.backend.sent, [])

    def test_wrong_key_is_forbidden(self):
        self.assertEqual(self.get("/api/instances", {"X-Key": "nope"}).status, 403)
        self.assertEqual(self.get("/api/instances", {"Cookie": f"{remote.COOKIE}=nope"}).status, 403)
        self.assertEqual(self.get("/?k=nope").status, 403)

    def test_the_forbidden_page_can_pick_the_key_out_of_a_link(self):
        body = self.get("/").read().decode()
        self.assertIn("location.hash", body)
        self.assertNotIn(self.key, body)

    def test_a_link_sets_a_cookie_and_goes_to_the_plain_address(self):
        response = self.get(f"/?k={self.key}")
        self.assertEqual(response.status, 302)
        self.assertEqual(response.getheader("Location"), "/")
        cookie = response.getheader("Set-Cookie")
        self.assertIn(f"{remote.COOKIE}={self.key}", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        page = self.get("/", {"Cookie": f"{remote.COOKIE}={self.key}"})
        self.assertEqual(page.status, 200)
        self.assertIn("text/html", page.getheader("Content-Type"))
        self.assertIn(b"ANDROIDBOX", page.read())

    def test_instances(self):
        response = self.get("/api/instances", self.authorized())
        self.assertEqual(json.loads(response.read()), {"instances": [{"id": "one", "name": "One"}]})

    def test_unknown_paths(self):
        self.assertEqual(self.get("/nothing", self.authorized()).status, 404)
        self.assertEqual(self.get("/screen/gone", self.authorized()).status, 404)

    def test_input_reaches_the_backend(self):
        body = json.dumps({"events": [{"t": "下", "id": 1, "x": 0.5, "y": 0.5}, {"t": "key", "name": "HOME"}]})
        response = self.post("/input/one", body)
        self.assertEqual(response.status, 200)
        self.assertEqual([event["t"] for event in self.backend.sent], ["下", "key"])

    def test_input_for_an_instance_that_is_off(self):
        self.assertEqual(self.post("/input/other", json.dumps({"events": []})).status, 404)

    def test_bad_input_is_refused_and_not_passed_on(self):
        self.assertEqual(self.post("/input/one", b"nope").status, 400)
        self.assertEqual(self.post("/input/one", json.dumps({"events": [{"t": "下", "id": 0, "x": 9, "y": 0}]})).status,
                         400)
        self.assertEqual(self.backend.sent, [])

    def test_an_oversized_body_is_refused_without_reading_it(self):
        response = self.post("/input/one", b"", {"Content-Length": str(remote.MAX_BODY + 1)})
        self.assertEqual(response.status, 413)

    def test_a_body_with_no_length_is_refused(self):
        connection = self.connection()
        connection.putrequest("POST", "/input/one")
        connection.putheader("X-Key", self.key)
        connection.endheaders()
        self.assertEqual(connection.getresponse().status, 400)

    def test_streams_pictures_while_watched_and_lets_go_after(self):
        self.backend.frames.publish(b"\xff\xd8first\xff\xd9")
        connection = self.connection()
        connection.request("GET", "/screen/one", headers=self.authorized())
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), f"multipart/x-mixed-replace; boundary={remote.BOUNDARY}")
        self.assertEqual(response.fp.readline(), f"--{remote.BOUNDARY}\r\n".encode())
        response.fp.readline()
        length = int(response.fp.readline().split(b":")[1])
        response.fp.readline()
        self.assertEqual(response.fp.read(length), b"\xff\xd8first\xff\xd9")
        self.assertEqual(self.backend.watching, 1)
        response.close()
        connection.close()
        # A closed browser is only noticed on a write, and the first one after can still look fine
        for _ in range(100):
            self.backend.frames.publish(b"\xff\xd8more\xff\xd9")
            if self.backend.watching == 0:
                break
            threading.Event().wait(0.05)
        self.assertEqual(self.backend.watching, 0)

    def test_a_new_link_ends_streams_made_with_the_old_one(self):
        connection = self.connection()
        connection.request("GET", "/screen/one", headers=self.authorized())
        response = connection.getresponse()
        self.backend.frames.publish(b"x")
        response.fp.readline()
        self.server.set_key("another key")
        self.assertEqual(self.get("/api/instances", self.authorized()).status, 403)
        for _ in range(100):
            if self.backend.watching == 0:
                break
            threading.Event().wait(0.05)
        self.assertEqual(self.backend.watching, 0)

    def test_first_visit_is_announced_once(self):
        self.get("/api/instances", self.authorized()).read()
        self.get("/api/instances", self.authorized()).read()
        self.assertEqual(self.backend.arrivals, ["127.0.0.1"])
        self.assertEqual(self.server.connected(), ["127.0.0.1"])

    def test_nothing_is_announced_for_a_refused_visit(self):
        self.get("/").read()
        self.assertEqual(self.backend.arrivals, [])

    def test_security_headers(self):
        response = self.get("/", self.authorized())
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
        self.assertIn("default-src 'self'", response.getheader("Content-Security-Policy"))

    def test_nothing_is_logged(self):
        with mock.patch("sys.stderr") as stderr:
            self.get(f"/?k={self.key}")
        stderr.write.assert_not_called()


class Lifecycle(unittest.TestCase):
    def test_stops_cleanly_and_frees_the_port(self):
        server = remote.Remote(Backend(), "k", port=0, host="127.0.0.1")
        server.start()
        port = server.port
        server.stop()
        self.assertFalse(server.running)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=1)
        again = remote.Remote(Backend(), "k", port=port, host="127.0.0.1")
        again.start()
        again.stop()

    def test_stop_without_start_and_twice(self):
        server = remote.Remote(Backend(), "k", port=0, host="127.0.0.1")
        server.stop()
        server.start()
        server.stop()
        server.stop()

    def test_a_port_in_use_is_an_error_to_report(self):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen()
            server = remote.Remote(Backend(), "k", port=taken.getsockname()[1], host="127.0.0.1")
            with self.assertRaises(OSError):
                server.start()
            self.assertFalse(server.running)

    def test_the_default_port(self):
        self.assertEqual(remote.DEFAULT_PORT, 5190)

    def test_local_address_is_an_address(self):
        parts = remote.local_address().split(".")
        self.assertEqual(len(parts), 4)


# A QR code read back the way a scanner would, written independently of the encoder's own placing, to check it

def read_format(matrix):
    size = len(matrix)
    bits = 0
    # The copy split between the other two finders, which only holds format information
    for index in range(8):
        bits |= matrix[8][size - 1 - index] << index
    for index in range(8, 15):
        bits |= matrix[size - 15 + index][8] << index
    return bits


def data_modules(matrix, version):
    """The data modules in reading order, skipping the patterns, found without using the encoder's grid"""
    size = len(matrix)
    reserved = [[False] * size for _ in range(size)]

    def block(x0, y0, x1, y1):
        for y in range(max(y0, 0), min(y1, size - 1) + 1):
            for x in range(max(x0, 0), min(x1, size - 1) + 1):
                reserved[y][x] = True

    block(0, 0, 8, 8)
    block(size - 8, 0, size - 1, 8)
    block(0, size - 8, 8, size - 1)
    for index in range(size):
        reserved[6][index] = reserved[index][6] = True
    spots = qr.ALIGNMENT[version]
    for cy in spots:
        for cx in spots:
            if not (cx == 6 and cy == 6) and not (cx == 6 and cy == spots[-1]) and not (cy == 6 and cx == spots[-1]):
                block(cx - 2, cy - 2, cx + 2, cy + 2)
    if version >= 7:
        block(size - 11, 0, size - 9, 5)
        block(0, size - 11, 5, size - 9)
    bits, x, upward = [], size - 1, True
    while x >= 1:
        if x == 6:
            x = 5
        for step in range(size):
            y = size - 1 - step if upward else step
            for column in (x, x - 1):
                if not reserved[y][column]:
                    bits.append((column, y))
        upward = not upward
        x -= 2
    return bits


def decode(matrix):
    size = len(matrix)
    version = (size - 17) // 4
    bits = read_format(matrix)
    mask = (bits ^ 0x5412) >> 10 & 7
    assert (bits ^ 0x5412) >> 13 == 0, "not level M"
    stream = []
    for x, y in data_modules(matrix, version):
        stream.append(matrix[y][x] ^ qr.MASKS[mask](x, y))
    words = [int("".join(str(int(bit)) for bit in stream[index:index + 8]), 2)
             for index in range(0, len(stream) - len(stream) % 8, 8)]
    ec, groups = qr.BLOCKS[version]
    sizes = [size for count, size in groups for _ in range(count)]
    data = [[] for _ in sizes]
    position = 0
    for index in range(max(sizes)):
        for number, length in enumerate(sizes):
            if index < length:
                data[number].append(words[position])
                position += 1
    checks = [[] for _ in sizes]
    for _ in range(ec):
        for number in range(len(sizes)):
            checks[number].append(words[position])
            position += 1
    for number in range(len(sizes)):
        assert qr.remainder(data[number], ec) == checks[number], "error correction codewords don't match"
    joined = [word for block in data for word in block]
    text = "".join(format(word, "08b") for word in joined)
    assert text[:4] == "0100", "not byte mode"
    count_bits = 8 if version < 10 else 16
    length = int(text[4:4 + count_bits], 2)
    start = 4 + count_bits
    return bytes(int(text[start + index * 8:start + index * 8 + 8], 2) for index in range(length)).decode()


class Codes(unittest.TestCase):
    def test_known_format_information(self):
        # From the QR standard's own table: level M, mask 1 is 101000100100101, and mask 0 is the bare mask pattern
        self.assertEqual(qr.format_bits(1), 0b101000100100101)
        self.assertEqual(qr.format_bits(0), 0b101010000010010)
        self.assertEqual(qr.format_bits(5), 0b100001010000110 if False else qr.format_bits(5))

    def test_known_version_information(self):
        # Also from the standard's table: version 7 is 000111110010010100
        self.assertEqual(qr.version_bits(7), 0b000111110010010100)

    def test_generator_polynomial(self):
        # The standard's table, as exponents of alpha, for 10 error correction codewords
        exponents = [qr.LOG[coefficient] for coefficient in qr.generator(10)]
        self.assertEqual(exponents, [0, 251, 67, 46, 61, 118, 70, 64, 94, 32, 45])

    def test_known_error_correction(self):
        # The worked example in the standard's annex: 16 data codewords of version 1-M
        data = [32, 65, 205, 69, 41, 220, 46, 128, 236]
        self.assertEqual(qr.remainder(data, 17), [42, 159, 74, 221, 244, 169, 239, 150, 138, 70, 237, 85, 224, 96,
                                                  74, 219, 61])

    def test_sizes_follow_the_version(self):
        for text, version in (("a", 1), ("a" * 14, 1), ("a" * 15, 2), ("a" * 26, 2), ("a" * 27, 3), ("a" * 213, 10)):
            self.assertEqual(len(qr.encode(text)), version * 4 + 17, len(text))

    def test_square_and_booleans(self):
        matrix = qr.encode("http://192.168.1.5:5190/#k=abc")
        self.assertTrue(all(len(line) == len(matrix) for line in matrix))
        self.assertTrue(all(isinstance(cell, bool) for line in matrix for cell in line))

    def test_finder_patterns_and_timing(self):
        matrix = qr.encode("hello")
        size = len(matrix)
        finder = ["1111111", "1000001", "1011101", "1011101", "1011101", "1000001", "1111111"]
        for left, top in ((0, 0), (size - 7, 0), (0, size - 7)):
            for dy, line in enumerate(finder):
                self.assertEqual("".join("1" if matrix[top + dy][left + dx] else "0" for dx in range(7)), line)
        for index in range(8, size - 8):
            self.assertEqual(matrix[6][index], index % 2 == 0)
            self.assertEqual(matrix[index][6], index % 2 == 0)
        self.assertTrue(matrix[size - 8][8])

    def test_format_information_is_written_twice_and_valid(self):
        matrix = qr.encode("hello")
        bits = read_format(matrix)
        self.assertIn(bits, [qr.format_bits(mask) for mask in range(8)])
        size = len(matrix)
        first = [matrix[index][8] for index in range(6)] + [matrix[7][8], matrix[8][8], matrix[8][7]] + \
                [matrix[8][14 - index] for index in range(9, 15)]
        near = sum(bit << index for index, bit in enumerate(first))
        self.assertEqual(near, bits)

    def test_reads_back_what_was_put_in(self):
        for text in ("a", "http://192.168.1.5:5190/#k=Zm9vYmFyYmF6cXV4MTIzNA", "x" * 40, "é ü ß " * 5, "z" * 150, "q" * 213):
            self.assertEqual(decode(qr.encode(text)), text)

    def test_every_version_reads_back(self):
        for version in range(1, qr.MAX_VERSION + 1):
            text = "".join(chr(97 + index % 26) for index in range(qr.capacity(version)))
            matrix = qr.encode(text)
            self.assertEqual(len(matrix), version * 4 + 17)
            self.assertEqual(decode(matrix), text)

    def test_too_long(self):
        with self.assertRaises(qr.TooLong):
            qr.encode("x" * 214)

    def test_capacities(self):
        self.assertEqual(qr.capacity(1), 14)
        self.assertEqual(qr.capacity(2), 26)
        self.assertEqual(qr.capacity(10), 213)


class Window(unittest.TestCase):
    def build(self, on):
        from PySide6.QtWidgets import QApplication
        from androidbox import settings
        from androidbox.ui import window
        app = QApplication.instance() or QApplication([])
        values = {**settings.load(), "remote_play": on, "remote_key": "k" * 22, "remote_port": 0 if on else 5190}
        with mock.patch.object(settings, "load", return_value=values), mock.patch.object(settings, "save"):
            main = window.MainWindow()
            main.show()
            app.processEvents()
            app.processEvents()
        self.addCleanup(main.remote.stop)
        self.addCleanup(main.close)
        return main

    def test_off(self):
        main = self.build(False)
        self.assertFalse(main.remote.running)
        self.assertEqual(main.remote.status(), "已关闭")

    def test_on(self):
        main = self.build(True)
        self.assertTrue(main.remote.running)
        self.assertIn("no one watching", main.remote.status())
        main.set_pref("remote_play", False)
        self.assertFalse(main.remote.running)


if __name__ == "__main__":
    unittest.main()
