import fractions
import io
import os
import struct
import tempfile
import unittest
from unittest import mock

# Before androidbox is imported, so a run that starts with this file never touches the real data folder
os.environ.setdefault("ANDROIDBOX_HOME", tempfile.mkdtemp(prefix="androidbox-test-"))

from androidbox import instances, mirror
from androidbox.proto import emulator_controller_pb2 as pb


class Encoding(unittest.TestCase):
    def test_keycode(self):
        message = mirror.keycode_message(mirror.ACTION_DOWN, 66, meta=0x41)
        self.assertEqual(len(message), 14)
        self.assertEqual(struct.unpack(">BBiii", message), (0, 0, 66, 0, 0x41))

    def test_touch_is_32_bytes(self):
        message = mirror.touch_message(mirror.ACTION_MOVE, 3, 10.4, 20.6, 1080, 1920, 1.0)
        self.assertEqual(len(message), 32)
        kind, action, pointer, x, y, width, height, pressure, button, buttons = struct.unpack(">BBqiiHHHii", message)
        self.assertEqual((kind, action, pointer, x, y, width, height, pressure), (2, 2, 3, 10, 21, 1080, 1920, 0xffff))

    def test_text_split_without_breaking_characters(self):
        messages = mirror.text_messages("é" * 200)
        joined = b""
        for message in messages:
            kind, size = struct.unpack(">BI", message[:5])
            self.assertEqual(kind, mirror.INJECT_TEXT)
            self.assertLessEqual(size, mirror.TEXT_LIMIT)
            self.assertEqual(size, len(message) - 5)
            message[5:].decode("utf-8")
            joined += message[5:]
        self.assertEqual(joined.decode("utf-8"), "é" * 200)

    def test_clipboard(self):
        message = mirror.set_clipboard_message("hi")
        self.assertEqual(message, struct.pack(">BqBI", 9, 0, 0, 2) + b"hi")


class Reading(unittest.TestCase):
    def test_device_clipboard(self):
        stream = io.BytesIO(bytes([0]) + struct.pack(">i", 5) + b"hello" + bytes([1]) + struct.pack(">q", 7))
        self.assertEqual(mirror.read_device_message(stream), (0, "hello"))
        self.assertEqual(mirror.read_device_message(stream), (1, 7))
        self.assertIsNone(mirror.read_device_message(stream))

    def test_padding_left_off_rows(self):
        padded = bytes([1] * 6 + [0] * 2 + [2] * 6 + [0] * 2)
        self.assertEqual(mirror.packed_rows(padded, 8, 2, 2), bytes([1] * 6 + [2] * 6))
        self.assertEqual(mirror.packed_rows(bytes(12), 6, 2, 2), bytes(12))

    def test_decoded_frames_become_rgb_at_any_width(self):
        # 64 pixels wide has no row padding, 62 does: both must come out as packed rows, resized when asked
        for width in (64, 62):
            frame = mirror.av.VideoFrame(width, 32, "yuv420p")
            data, out_width, out_height = mirror.rgb_frame(frame)
            self.assertEqual((len(data), out_width, out_height), (width * 32 * 3, width, 32))
            data, out_width, out_height = mirror.rgb_frame(frame, 30, 16)
            self.assertEqual((len(data), out_width, out_height), (30 * 16 * 3, 30, 16))

    def test_sound_arrives_in_whole_samples(self):
        session = mirror.Session("serial")
        session.sound = socket_sending(packet(b"\x01\x02\x03") + packet(b"\x04\x05\x06\x07\x08\x09"))
        heard = []
        session.play(heard.append)
        self.assertEqual(b"".join(heard), b"\x01\x02\x03\x04\x05\x06\x07\x08")
        self.assertTrue(all(len(piece) % 4 == 0 for piece in heard))

    def test_a_picture_shows_without_waiting_for_the_next_one(self):
        # The phone sends nothing while its screen is still, so a frame held back for the next one is seen late
        encoder = mirror.av.CodecContext.create("libx264", "w")
        encoder.width, encoder.height, encoder.pix_fmt = 64, 32, "yuv420p"
        encoder.time_base = fractions.Fraction(1, 60)
        encoder.options = {"tune": "zerolatency"}
        data = bytes(encoder.encode(mirror.av.VideoFrame(64, 32, "yuv420p"))[0])
        # The phone sends the stream's settings as a packet of their own, ahead of the first picture
        picture = data.index(b"\x00\x00\x01\x65") - 1 if b"\x00\x00\x00\x01\x65" in data else data.index(b"\x00\x00\x01\x65")
        sent = io.BytesIO(packet(data[:picture], config=True) + packet(data[picture:]))
        session = mirror.Session("serial")
        session.video = mock.Mock()
        shown, shown_before_more_arrived = [], []

        def read(size):
            chunk = sent.read(size)
            if not chunk:
                shown_before_more_arrived.append(len(shown))
            return chunk

        session.video.makefile.return_value.read = read
        session.video.recv = read
        session.stream(shown.append)
        self.assertEqual(shown_before_more_arrived, [1])

    def test_a_resized_picture_keeps_its_colors(self):
        source = mirror.av.VideoFrame(64, 32, "rgb24")
        plane = source.planes[0]
        plane.update((bytes([200, 40, 90]) * 64).ljust(plane.line_size, b"\0") * 32)
        data, width, height = mirror.rgb_frame(source.reformat(format="yuv420p"), 30, 16)
        self.assertEqual((width, height), (30, 16))
        for got, wanted in zip(data[:3], (200, 40, 90)):
            self.assertAlmostEqual(got, wanted, delta=6)

    def test_closing_while_the_server_starts_still_stops_it(self):
        for fails in (False, True):
            session = mirror.Session("serial")
            server = mock.Mock()
            server.poll.return_value = None

            def launch():
                # The window moved on while the server was being copied to the phone
                session.close()
                session.server, session.port = server, 1234
                if fails:
                    raise OSError("closed")

            session.launch = launch
            with mock.patch.object(session, "adb") as adb:
                if fails:
                    self.assertRaises(OSError, session.start)
                else:
                    session.start()
            server.terminate.assert_called_once_with()
            adb.assert_any_call("forward", "--remove", "tcp:1234", timeout=5)

    def test_closing_while_a_failed_start_is_cleared_up_is_not_forgotten(self):
        session = mirror.Session("slow", audio=True)
        tried = []

        def launch():
            tried.append(session.audio)
            if session.audio:
                raise OSError("crashed")

        session.launch = launch
        with mock.patch.object(session, "release", side_effect=lambda: setattr(session, "closed", True)):
            session.start()
        mirror.NO_AUDIO.discard("slow")
        self.assertTrue(session.closed)

    def test_server_crashing_on_sound_starts_again_without_it(self):
        session = mirror.Session("crashy", audio=True)
        tried = []

        def launch():
            tried.append(session.audio)
            if session.audio:
                raise OSError("scrcpy's server didn't start")

        session.launch = launch
        session.close = mock.Mock()
        try:
            session.start()
            self.assertEqual(tried, [True, False])
            self.assertIn("crashy", mirror.NO_AUDIO)
            # Next time that phone goes straight to no sound
            session.audio = True
            session.start()
            self.assertEqual(tried, [True, False, False])
        finally:
            mirror.NO_AUDIO.discard("crashy")

    def test_server_failing_without_sound_still_fails(self):
        session = mirror.Session("broken", audio=False)
        session.launch = mock.Mock(side_effect=OSError("no"))
        with self.assertRaises(OSError):
            session.start()

    def test_volume_keys_change_the_pc_volume_while_sound_plays_there(self):
        phone = bridge()
        phone.speaker = mock.Mock(level=15)
        phone.session.sound = object()
        heard = []
        phone.on_volume = heard.append
        down = pb.InputEvent(key_event=pb.KeyboardEvent(key="AudioVolumeDown", eventType=pb.KeyboardEvent.keypress))
        self.assertEqual(phone.translate(down), [])
        self.assertEqual((phone.speaker.level, phone.instance.pc_volume, heard), (14, 14, [14]))
        up = pb.InputEvent(key_event=pb.KeyboardEvent(key="AudioVolumeUp", eventType=pb.KeyboardEvent.keypress))
        phone.translate(up)
        phone.translate(up)
        self.assertEqual(phone.speaker.level, 15)
        # Holding the key down and letting go counts once, and 0 is as low as it goes
        phone.speaker.level = 0
        phone.translate(down)
        self.assertEqual(phone.speaker.level, 0)

    def test_volume_keys_reach_the_phone_when_its_sound_stays_there(self):
        phone = bridge()
        phone.speaker = None
        down = pb.InputEvent(key_event=pb.KeyboardEvent(key="AudioVolumeDown", eventType=pb.KeyboardEvent.keypress))
        self.assertEqual(len(phone.translate(down)), 2)

    def test_speaker_volume_scales_the_sound(self):
        speaker = mirror.Speaker.__new__(mirror.Speaker)
        import sdl2
        speaker.sdl = sdl2
        loud = struct.pack("<hh", 10000, -10000) * 4
        speaker.level = mirror.VOLUME_STEPS // 3
        quiet = struct.unpack("<8h", speaker.quieter(loud))
        self.assertTrue(all(0 < abs(sample) < 10000 for sample in quiet))
        speaker.level = 0
        self.assertEqual(speaker.quieter(loud), bytes(len(loud)))

    def test_a_server_that_dies_with_sound_on_before_any_picture_is_started_again_without_sound(self):
        phone = bridge()
        phone.instance.device = "crashy-serial"
        first, second = mock.Mock(audio=False), mock.Mock(audio=False)
        phone.session = first
        phone.new_session = lambda: second
        phone.serve = mock.Mock()
        try:
            with mock.patch.object(mirror, "open_speaker", return_value=mock.Mock(level=15)):
                phone.run()
            self.assertTrue(first.audio)
            self.assertFalse(second.audio)
            first.close.assert_called_once()
            second.start.assert_called_once()
            self.assertEqual(phone.serve.call_count, 2)
            self.assertTrue(phone.ended)
            self.assertIn(phone.instance.serial, mirror.NO_AUDIO)
        finally:
            mirror.NO_AUDIO.discard(phone.instance.serial)

    def test_a_server_that_streamed_a_picture_is_not_restarted(self):
        phone = bridge()
        phone.session = mock.Mock(audio=False)
        phone.latest = object()
        phone.serve = mock.Mock()
        with mock.patch.object(mirror, "open_speaker", return_value=mock.Mock(level=15)):
            phone.run()
        self.assertEqual(phone.serve.call_count, 1)
        mirror.NO_AUDIO.discard(phone.instance.serial)

    def test_the_server_command_line_stays_short_for_samsungs_encoder(self):
        # A line over 256 bytes makes the encoder abort with "stack corruption" (scrcpy issue 7169)
        for audio in (False, True):
            for screen in (None, (1080, 2340, 420), (1440, 3200, 560)):
                options = mirror.server_options(0x7fffffff, audio, screen)
                self.assertLessEqual(mirror.command_length(options), mirror.COMMAND_LINE_MOST, (audio, screen))
                # What the phone view relies on in the stream is always asked for
                for needed in ("tunnel_forward=true", "send_device_meta=false", "send_stream_meta=false"):
                    self.assertIn(needed, options)
                # Each packet's length is what lets a picture be decoded the moment it has arrived
                self.assertNotIn("send_frame_meta=false", options)
        self.assertIn("audio_codec=raw", mirror.server_options(1, True, None))
        self.assertIn("audio=false", mirror.server_options(1, False, None))
        self.assertIn("stay_awake=true", mirror.server_options(1, False, None))
        self.assertTrue(any(o.startswith("new_display=") for o in mirror.server_options(1, False, (1, 2, 3))))

    def test_fit(self):
        self.assertEqual(mirror.fit(1080, 2400, 500, 500), (225, 500))
        self.assertEqual(mirror.fit(2400, 1080, 1000, 2000), (1000, 450))


def packet(data, config=False):
    return struct.pack(">QI", 1 << 62 if config else 0, len(data)) + data


def socket_sending(data):
    connection = mock.Mock()
    connection.makefile.return_value = io.BytesIO(data)
    return connection


def bridge(width=1080, height=2400):
    phone = instances.Instance(id="phone", name="Pixel", slot=0, width=width, height=height, device="ABC123")
    with mock.patch("threading.Thread"):
        return mirror.PhoneBridge(phone)


class Translating(unittest.TestCase):
    def test_instance(self):
        phone = instances.Instance(id="phone", name="Pixel", slot=0, device="10.0.0.2:5555")
        self.assertTrue(phone.real)
        self.assertEqual(phone.serial, "10.0.0.2:5555")
        self.assertFalse(instances.Instance(id="box", name="A", slot=0).real)

    def test_touch_down_move_up_in_stream_size(self):
        phone = bridge()
        phone.frame_size = (864, 1920)

        def touch(x, y, pressure):
            event = pb.InputEvent(touch_event=pb.TouchEvent(
                touches=[pb.Touch(x=x, y=y, identifier=1, pressure=pressure)]))
            return [struct.unpack(">BBqiiHHHii", message) for message in phone.translate(event)]

        down = touch(540, 1200, 1)
        self.assertEqual(down[0][1:7], (mirror.ACTION_DOWN, 1, 432, 960, 864, 1920))
        self.assertEqual(touch(1080, 2400, 1)[0][1:5], (mirror.ACTION_MOVE, 1, 863, 1919))
        up = touch(0, 0, 0)
        self.assertEqual(up[0][1:5], (mirror.ACTION_UP, 1, 863, 1919))
        self.assertEqual(touch(0, 0, 0), [])

    def test_keys(self):
        phone = bridge()

        def key(name, kind):
            event = pb.InputEvent(key_event=pb.KeyboardEvent(key=name, eventType=kind))
            return phone.translate(event)

        press = key("GoBack", pb.KeyboardEvent.keypress)
        self.assertEqual([struct.unpack(">BBiii", m)[1:3] for m in press], [(0, 4), (1, 4)])
        key("Shift", pb.KeyboardEvent.keydown)
        held = key("a", pb.KeyboardEvent.keydown)
        self.assertEqual(struct.unpack(">BBiii", held[0])[2:], (29, 0, 0x41))
        key("Shift", pb.KeyboardEvent.keyup)
        self.assertEqual(phone.meta, 0)
        typed = phone.translate(pb.InputEvent(key_event=pb.KeyboardEvent(text="ok")))
        self.assertEqual(typed, mirror.text_messages("ok"))

    def test_devices_leave_emulators_out(self):
        listing = ("List of devices attached\n"
                   "emulator-5580 device product:sdk model:sdk_gphone64 device:emu64x transport_id:1\n"
                   "2A281FDH300ABC device usb:1-2 product:husky model:Pixel_8_Pro device:husky transport_id:2\n"
                   "192.168.1.20:41235 unauthorized transport_id:3\n")
        with mock.patch.object(mirror.emulator, "run", return_value=(0, listing)):
            self.assertEqual(mirror.devices(), [("2A281FDH300ABC", "device", "Pixel 8 Pro"),
                                                ("192.168.1.20:41235", "unauthorized", "192.168.1.20:41235")])

    def test_screen_size_uses_override(self):
        output = "Physical size: 1344x2992\nOverride size: 1008x2244\nPhysical density: 480\nOverride density: 360"
        with mock.patch.object(mirror.emulator, "run", return_value=(0, output)):
            self.assertEqual(mirror.screen_size("x"), (1008, 2244, 360))




class SeparateScreen(unittest.TestCase):
    DUMP = """Display #110 (activities from top to bottom):
      topResumedActivity=ActivityRecord{147286872 u0 com.nianticlabs.pokemongo/com.nianticproject.Unity t21102}
Display #0 (activities from top to bottom):
    topResumedActivity=ActivityRecord{145231283 u0 com.android.chrome/org.chromium.Main t21090}
"""

    def test_top_app_per_display(self):
        self.assertEqual(mirror.top_app_in(self.DUMP, 110), "com.nianticlabs.pokemongo")
        self.assertEqual(mirror.top_app_in(self.DUMP, 0), "com.android.chrome")
        self.assertIsNone(mirror.top_app_in(self.DUMP, 5))

    def test_recording_from_the_stream(self):
        import tempfile, time, av
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "clip.mp4"
            recorder = mirror.StreamRecorder(file)
            for _ in range(12):
                recorder.add(av.VideoFrame(321, 240, "yuv420p"))
                time.sleep(0.04)
            self.assertTrue(recorder.finish())
            with av.open(str(file)) as clip:
                video = clip.streams.video[0]
                self.assertEqual((video.width, video.height), (320, 240))
                self.assertGreater(video.frames, 5)


if __name__ == "__main__":
    unittest.main()


MDNS = """List of discovered mdns services
adb-38091FDJG0085Q-52gJe0	_adb-tls-connect._tcp	192.168.0.197:39283
adb-38091FDJG0085Q-52gJe0	_adb-tls-pairing._tcp	192.168.0.197:37001
adb-OTHERPHONE-aaaaaa	_adb-tls-connect._tcp	192.168.0.50:41000
"""


class NewPort(unittest.TestCase):
    def test_finds_the_new_port_on_the_same_host(self):
        with mock.patch.object(mirror.emulator, "run", return_value=(0, MDNS)):
            self.assertEqual(mirror.moved_to("192.168.0.197:40845"), "192.168.0.197:39283")

    def test_pairing_service_and_other_phones_left_out(self):
        with mock.patch.object(mirror.emulator, "run", return_value=(0, MDNS)):
            self.assertEqual(mirror.wireless_phones(), ["192.168.0.197:39283", "192.168.0.50:41000"])

    def test_nothing_when_unknown_or_unchanged(self):
        with mock.patch.object(mirror.emulator, "run", return_value=(0, MDNS)):
            self.assertIsNone(mirror.moved_to("192.168.0.197:39283"))
            self.assertIsNone(mirror.moved_to("192.168.0.9:5555"))
        with mock.patch.object(mirror.emulator, "run", return_value=(1, "")):
            self.assertIsNone(mirror.moved_to("192.168.0.197:40845"))

    def test_start_moves_the_phone_to_the_new_port(self):
        phone = mirror.RealPhone(instances.Instance(id="box1", name="Phone", slot=1, device="192.168.0.197:40845"))
        tried = []

        def connect(address):
            tried.append(address)
            return address.endswith(":39283"), ""
        with mock.patch.object(mirror, "connect", side_effect=connect), \
                mock.patch.object(mirror, "moved_to", return_value="192.168.0.197:39283"), \
                mock.patch.object(mirror, "phone_serial", return_value="38091FDJG0085Q"):
            phone.reconnect()
        self.assertEqual(tried, ["192.168.0.197:40845", "192.168.0.197:39283"])
        self.assertEqual(phone.instance.device, "192.168.0.197:39283")
        self.assertEqual(phone.instance.phone_serial, "38091FDJG0085Q")
        self.assertTrue(phone.moved)

    def test_found_by_serial_at_a_new_address(self):
        with mock.patch.object(mirror.emulator, "run", return_value=(0, MDNS)):
            self.assertEqual(mirror.moved_to("192.168.0.50:41000", "38091FDJG0085Q"), "192.168.0.197:39283")
            self.assertIsNone(mirror.moved_to("192.168.0.9:5555", "SOMEONEELSE"))

    def test_only_phone_on_the_network_when_the_serial_is_unknown(self):
        one = "adb-38091FDJG0085Q-52gJe0\t_adb-tls-connect._tcp\t192.168.0.200:42263\n"
        with mock.patch.object(mirror.emulator, "run", return_value=(0, one)):
            self.assertEqual(mirror.moved_to("192.168.0.197:43939"), "192.168.0.200:42263")
            self.assertEqual(mirror.announced(), [("38091FDJG0085Q", "192.168.0.200:42263")])
        # Two phones and nothing to tell them apart: neither is picked
        with mock.patch.object(mirror.emulator, "run", return_value=(0, MDNS)):
            self.assertIsNone(mirror.moved_to("192.168.0.9:5555"))

    def test_serial_learned_on_a_plain_connect(self):
        phone = mirror.RealPhone(instances.Instance(id="box1", name="Phone", slot=1, device="192.168.0.197:40845"))
        with mock.patch.object(mirror, "connect", return_value=(True, "")), \
                mock.patch.object(mirror, "moved_to", return_value=None), \
                mock.patch.object(mirror, "phone_serial", return_value="38091FDJG0085Q") as asked:
            phone.reconnect()
            self.assertEqual(phone.instance.phone_serial, "38091FDJG0085Q")
            self.assertTrue(phone.moved)
            phone.moved = False
            phone.reconnect()
        self.assertEqual(asked.call_count, 1)
        self.assertFalse(phone.moved)

    def test_known_serial_skips_the_stale_address(self):
        phone = mirror.RealPhone(instances.Instance(id="box1", name="Phone", slot=1, device="192.168.0.197:43939",
                                                    phone_serial="38091FDJG0085Q"))
        tried = []

        def connect(address):
            tried.append(address)
            return address == "192.168.0.200:42263", ""
        with mock.patch.object(mirror, "connect", side_effect=connect), \
                mock.patch.object(mirror, "moved_to", return_value="192.168.0.200:42263"):
            phone.reconnect()
        self.assertEqual(tried, ["192.168.0.200:42263"])
        self.assertEqual(phone.instance.device, "192.168.0.200:42263")
        self.assertTrue(phone.moved)

    def test_starting_while_connecting(self):
        phone = mirror.RealPhone(instances.Instance(id="box1", name="Phone", slot=1, device="192.168.0.197:43939"))
        with mock.patch.object(mirror.threading, "Thread"):
            phone.start()
        self.assertTrue(phone.connecting)
        with mock.patch.object(phone, "adb", side_effect=AssertionError("no adb while connecting")):
            self.assertTrue(phone.running())
            self.assertFalse(phone.booted())
        self.assertIsNone(phone.grpc_token())
        with mock.patch.object(mirror, "connect", return_value=(False, "")), \
                mock.patch.object(mirror, "moved_to", return_value=None):
            phone.reconnect()
        self.assertFalse(phone.connecting)
        with mock.patch.object(phone, "adb", return_value=(1, "")):
            self.assertFalse(phone.running())
