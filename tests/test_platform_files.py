"""Store safety on every host OS: cross-process locking, and files another program has open."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
WORKER = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("core", sys.argv[1]); core = importlib.util.module_from_spec(spec)
spec.loader.exec_module(core)
for i in range(int(sys.argv[3])):
    with core.locked():
        folders = core.load_folders()
        core.save_folders(folders + [{"id": f"{sys.argv[2]}-{i}", "name": "x"}])
"""


def load_core():
    spec = importlib.util.spec_from_file_location("hermes_notes_core_platform_test", ROOT / "notes_core.py")
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    return core


class PlatformFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"HERMES_NOTES_DIR": self.tmp.name})
        self.env.start()
        self.core = load_core()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_processes_never_lose_each_others_writes(self):
        procs = [subprocess.Popen([sys.executable, "-c", WORKER, str(ROOT / "notes_core.py"), f"p{n}", "40"],
                                  stderr=subprocess.PIPE) for n in range(4)]
        for p in procs:
            err = p.communicate(timeout=120)[1]
            self.assertEqual(p.returncode, 0, err.decode(errors="replace"))
        self.assertEqual(len({f["id"] for f in self.core.load_folders()}), 160)

    def test_a_busy_store_times_out_and_then_recovers(self):
        self.core.LOCK_TIMEOUT_S = 0.2
        fd = os.open(str(self.core.store_dir() / ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            self.assertTrue(self.core.try_lock_fd(fd))
            with self.assertRaises(self.core.NotesError) as ctx, self.core.locked():
                pass
            self.assertEqual(ctx.exception.status, 503)
            self.core.unlock_fd(fd)
            with self.core.locked():
                pass
        finally:
            os.close(fd)

    def test_replace_and_remove_wait_for_another_reader(self):
        """Windows refuses both while a file is open elsewhere; the other platforms allow it."""
        target = Path(self.tmp.name) / "folders.json"
        for action in (lambda: self.core.save_folders([{"id": "b"}]), lambda: self.core.remove_file(target)):
            self.core.save_folders([{"id": "a"}])
            reader = open(target, "rb")
            timer = threading.Timer(0.4, reader.close)
            timer.start()
            action()
            timer.join()
            if target.exists():
                self.assertEqual(self.core.load_folders(), [{"id": "b"}])
        self.assertFalse(target.exists())

    def test_unreadable_file_is_an_error_not_an_empty_list(self):
        self.core.save_folders([{"id": "a"}])
        self.core.WINDOWS_RETRY_S = 0.1
        with patch.object(Path, "read_bytes", side_effect=PermissionError("in use")):
            with self.assertRaises(self.core.NotesError) as ctx:
                self.core.load_folders()
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(self.core.load_folders(), [{"id": "a"}])

    def test_undeletable_attachment_keeps_its_record_for_a_later_try(self):
        d = self.core.att_dir()
        (d / "att1.bin").write_bytes(b"x")
        (d / "att1.json").write_text(json.dumps({"id": "att1", "note_id": "gone"}), encoding="utf-8")
        with patch.object(self.core, "remove_file", side_effect=PermissionError("in use")):
            self.core.remove_att("att1")
        self.assertIsNotNone(self.core.load_att("att1"))
        self.core.remove_att("att1")
        self.assertEqual(list(d.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
