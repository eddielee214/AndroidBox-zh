"""Moving Androidbox's folder: run from the repo root: python -m unittest discover tests"""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("ANDROIDBOX_HOME", tempfile.mkdtemp(prefix="androidbox-test-"))
os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp(prefix="androidbox-local-"))

from androidbox import paths, relocate  # noqa: E402


@unittest.skipIf(os.name == "nt", "file modes and symlinks are what Linux needs")
class MoveKeepsModes(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="androidbox-move-"))
        self.source = self.tmp / "old" / "Androidbox"
        emulator = self.source / "sdk" / "emulator"
        (emulator / "lib64").mkdir(parents=True)
        program = emulator / "emulator"
        program.write_bytes(b"\x7fELF program")
        program.chmod(0o755)
        (emulator / "lib64" / "libfoo.so.1").write_bytes(b"\x7fELF library")
        os.symlink("libfoo.so.1", emulator / "lib64" / "libfoo.so")
        os.symlink("lib64", emulator / "libs")
        (self.source / "data").mkdir()
        (self.source / "data" / "settings.json").write_text("{}")
        default = self.tmp / "default"
        for patch in (mock.patch.object(paths, "HOME", self.source),
                      mock.patch.object(paths, "DEFAULT_HOME", default),
                      mock.patch.object(paths, "LOCATION", default / "location.txt"),
                      mock.patch.object(paths, "CLEANUP", default / "cleanup.txt")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_programs_stay_executable_and_links_stay_links(self):
        (self.tmp / "new").mkdir()
        target = relocate.move(self.tmp / "new", lambda done, total: None)
        emulator = target / "sdk" / "emulator"
        self.assertTrue(os.access(emulator / "emulator", os.X_OK))
        self.assertEqual(stat.S_IMODE((target / "data" / "settings.json").stat().st_mode) & 0o111, 0)
        self.assertEqual(os.readlink(emulator / "lib64" / "libfoo.so"), "libfoo.so.1")
        self.assertEqual(os.readlink(emulator / "libs"), "lib64")
        self.assertEqual((emulator / "libs" / "libfoo.so").read_bytes(), b"\x7fELF library")

    def test_free_space_is_checked_on_the_drive_the_new_folder_goes_on(self):
        # The folder doesn't exist yet: its nearest existing parent says which drive, not "/"
        # (on an image-based system "/" is read-only with no free space at all)
        checked = []
        real = relocate.shutil.disk_usage

        def usage(path):
            checked.append(Path(path))
            return real(path)
        with mock.patch.object(relocate.shutil, "disk_usage", side_effect=usage):
            relocate.move(self.tmp / "new" / "deeper", lambda done, total: None)
        self.assertEqual(checked, [self.tmp])


if __name__ == "__main__":
    unittest.main()
