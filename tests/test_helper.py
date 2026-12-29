"""The Androidbox helper's Python side, with adb replaced by a fake. Run from the repo root: python -m unittest discover tests"""
import base64
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("ANDROIDBOX_HOME", tempfile.mkdtemp(prefix="androidbox-test-"))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp(prefix="androidbox-local-"))

from androidbox import helper, instances  # noqa: E402


class FakeAdb:
    """Records every call, and answers from a table keyed by the start of the command"""

    def __init__(self, answers=None, typed_after=0):
        self.calls = []
        self.answers = answers or {}
        self.broadcasts = 0
        self.typed_after = typed_after

    def __call__(self, *args, timeout=None):
        self.calls.append(args)
        text = " ".join(args)
        if "am broadcast" in text:
            self.broadcasts += 1
            return 0, "Broadcast completed: result=" + ("1" if self.broadcasts > self.typed_after else "0")
        for start, answer in self.answers.items():
            if text.startswith(start):
                return answer
        return 0, ""

    def commands(self):
        return [" ".join(call) for call in self.calls]


def no_wait(_):
    pass


class KeyboardSwitch(unittest.TestCase):
    def test_switches_types_and_switches_back(self):
        adb = FakeAdb({"shell settings get": (0, "com.google.android.inputmethod.latin/.LatinIME\n"),
                       "shell ime list": (0, "com.google.android.inputmethod.latin/.LatinIME\n" + helper.IME)})
        self.assertEqual(helper.type_text(adb, "سلام 😀", no_wait), (True, ""))
        commands = adb.commands()
        enable = commands.index(f"shell ime enable {helper.IME}")
        set_helper = commands.index(f"shell ime set {helper.IME}")
        typed = next(i for i, command in enumerate(commands) if "am broadcast" in command)
        back = commands.index("shell ime set com.google.android.inputmethod.latin/.LatinIME")
        self.assertTrue(enable < set_helper < typed < back)
        # It was already enabled before, so it is left enabled
        self.assertNotIn(f"shell ime disable {helper.IME}", commands)

    def test_disables_the_keyboard_it_enabled_itself(self):
        adb = FakeAdb({"shell settings get": (0, "a.b/.C\n"), "shell ime list": (0, "a.b/.C\n")})
        helper.type_text(adb, "é", no_wait)
        self.assertEqual(adb.commands()[-1], f"shell ime disable {helper.IME}")

    def test_unknown_previous_keyboard_is_reset(self):
        adb = FakeAdb({"shell settings get": (0, "null\n")})
        helper.type_text(adb, "é", no_wait)
        self.assertIn("shell ime reset", adb.commands())

    def test_refused_switch_says_so_and_types_nothing(self):
        adb = FakeAdb({"shell ime set": (1, "java.lang.SecurityException: denied\n")})
        ok, message = helper.type_text(adb, "é", no_wait)
        self.assertFalse(ok)
        self.assertIn("wouldn't switch", message)
        self.assertFalse(any("am broadcast" in command for command in adb.commands()))

    def test_retries_until_the_keyboard_is_bound(self):
        adb = FakeAdb(typed_after=3)
        self.assertTrue(helper.type_text(adb, "é", no_wait)[0])
        self.assertEqual(adb.broadcasts, 4)

    def test_gives_up_after_the_attempts_and_still_restores(self):
        adb = FakeAdb(typed_after=99)
        ok, message = helper.type_text(adb, "é", no_wait)
        self.assertFalse(ok)
        self.assertEqual(adb.broadcasts, helper.ATTEMPTS)
        self.assertIn("text field", message)
        self.assertIn("shell ime reset", adb.commands())


class Broadcast(unittest.TestCase):
    def test_text_goes_as_base64_utf8(self):
        args = helper.broadcast("سلام 😀 'quoted' $x")
        self.assertEqual(args[:4], ["shell", "am", "broadcast", "-n"])
        self.assertIn(helper.ACTION, args)
        encoded = args[args.index("--es") + 2]
        self.assertEqual(base64.b64decode(encoded).decode("utf-8"), "سلام 😀 'quoted' $x")
        self.assertTrue(encoded.isascii())

    def test_long_text_goes_in_pieces_that_join_back(self):
        text = "ب" * (helper.CHUNK * 2 + 5)
        pieces = helper.chunks(text)
        self.assertEqual(len(pieces), 3)
        self.assertEqual("".join(pieces), text)
        adb = FakeAdb()
        helper.type_text(adb, text, no_wait)
        self.assertEqual(adb.broadcasts, 3)

    def test_only_non_ascii_needs_the_helper(self):
        self.assertTrue(helper.needs_helper("hi 😀"))
        self.assertFalse(helper.needs_helper("hello world"))


class Notifications(unittest.TestCase):
    LINE = ('I/AndroidboxNotify( 1234): {"package":"com.chat","app":"Chat","title":"Sara","text":"سلام",'
            '"time":"1700000000"}')

    def test_parses_a_log_line(self):
        found = helper.parse_notification(self.LINE)
        self.assertEqual(found["app"], "Chat")
        self.assertEqual(found["title"], "Sara")
        self.assertEqual(found["text"], "سلام")

    def test_ignores_everything_else(self):
        for line in ("--------- beginning of main", "", "I/Other( 1): {\"title\":\"x\"}",
                     "I/AndroidboxNotify( 1): {not json", "I/AndroidboxNotify( 1): no braces",
                     'I/AndroidboxNotify( 1): {"package":"a","title":"","text":""}'):
            self.assertIsNone(helper.parse_notification(line), line)

    def test_logcat_starts_from_now_and_only_our_tag(self):
        command = helper.logcat_command("adb", "emulator-5554")
        self.assertIn("-T", command)
        self.assertEqual(command[-2:], ["-s", f"{helper.LOG_TAG}:I"])

    def test_refused_grant_explains_how_to_allow_it(self):
        ok, message = helper.grant_listener(FakeAdb({"shell cmd notification": (1, "Exception occurred")}))
        self.assertFalse(ok)
        self.assertIn("Notification access", message)
        self.assertEqual(helper.grant_listener(FakeAdb()), (True, ""))


class Meminfo(unittest.TestCase):
    NEW = """Applications Memory Usage (in Kilobytes):

Total PSS by process:
    190,436K: com.android.systemui (pid 1500 / activities)
    120,000K: com.example.game (pid 2000)
     30,000K: com.example.game:service (pid 2100)

Total PSS by OOM adjustment:
     90,000K: Native
"""
    OLD = """Total PSS by process:
     12345 kB: com.old.app (pid 10)
      1000 kB: system (pid 3)

Total PSS by OOM adjustment:
"""

    def test_parses_comma_format_and_sums_services_into_the_app(self):
        used = helper.parse_meminfo(self.NEW)
        self.assertEqual(used["com.example.game"], 150000)
        self.assertEqual(used["com.android.systemui"], 190436)
        self.assertNotIn("Native", used)

    def test_parses_plain_kb_format(self):
        self.assertEqual(helper.parse_meminfo(self.OLD)["com.old.app"], 12345)

    def test_nothing_useful_gives_nothing(self):
        self.assertEqual(helper.parse_meminfo("Error: could not get service"), {})
        self.assertEqual(helper.memory(FakeAdb({"shell dumpsys": (1, "")})), {})


class Install(unittest.TestCase):
    def test_signature_clash_uninstalls_and_retries(self):
        results = [(False, "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: signatures do not match]"), (True, "")]
        installs, removed = [], []

        def install_apk(path):
            installs.append(path)
            return results.pop(0)

        self.assertEqual(helper.install(FakeAdb(), install_apk, removed.append), (True, ""))
        self.assertEqual(removed, [helper.PACKAGE])
        self.assertEqual(len(installs), 2)

    def test_other_failures_are_not_retried(self):
        removed = []
        ok, _ = helper.install(FakeAdb(), lambda path: (False, "Failure [INSTALL_FAILED_NO_SPACE]"), removed.append)
        self.assertFalse(ok)
        self.assertEqual(removed, [])

    def test_clean_install_is_one_call(self):
        calls = []
        helper.install(FakeAdb(), lambda path: calls.append(path) or (True, ""), lambda package: None)
        self.assertEqual(len(calls), 1)

    def test_the_shipped_apk_is_there(self):
        self.assertTrue(helper.APK.exists())

    def test_installed_looks_for_the_exact_package(self):
        yes = FakeAdb({"shell pm list": (0, f"package:{helper.PACKAGE}\n")})
        self.assertTrue(helper.installed(yes))
        self.assertFalse(helper.installed(FakeAdb({"shell pm list": (0, f"package:{helper.PACKAGE}.other\n")})))
        self.assertFalse(helper.installed(FakeAdb()))

    def test_remove_revokes_then_uninstalls(self):
        adb, removed = FakeAdb(), []
        helper.remove(adb, lambda package: removed.append(package) or True)
        self.assertIn("disallow_listener", adb.commands()[0])
        self.assertEqual(removed, [helper.PACKAGE])


class Gating(unittest.TestCase):
    def test_android_4_is_gated_off_and_the_rest_are_not(self):
        self.assertFalse(helper.supported("16"))
        for api in ("30", "35", "36", "real", ""):
            self.assertTrue(helper.supported(api), api)

    def test_an_instance_saved_before_the_option_loads_with_it_off(self):
        instance = instances.from_dict({"id": "old", "name": "Old", "slot": 1})
        self.assertFalse(instance.helper_notifications)


if __name__ == "__main__":
    unittest.main()
