import tempfile
import unittest
from pathlib import Path
from azex.state import apply_bundle, reusable, safe_relative, sha256

class StateTests(unittest.TestCase):
    def test_cached_output_must_still_match_its_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "a.lua"
            path.write_bytes(b"return 1\n")
            entry = {"input_sha256": "input", "tool_sha256": "tool", "output_sha256": sha256(path.read_bytes())}
            self.assertTrue(reusable(entry, "input", path, "tool"))
            path.write_bytes(b"return 2\n")
            self.assertFalse(reusable(entry, "input", path, "tool"))
            self.assertFalse(reusable(entry, "input", path, "new-tool"))

    def test_partial_bundle_keeps_previous_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old.lua"
            path.write_bytes(b"return 1\n")
            old = {"files": {"old.lua": {"output_sha256": sha256(path.read_bytes())}}}
            files, written, deleted = apply_bundle(directory, old, {}, complete=False)
            self.assertTrue(path.exists())
            self.assertIn("old.lua", files)
            self.assertEqual(deleted, 0)
            files, written, deleted = apply_bundle(directory, old, {}, complete=True)
            self.assertFalse(path.exists())
            self.assertEqual(deleted, 1)

    def test_manual_edits_survive_source_removal(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old.lua"
            path.write_bytes(b"edited")
            old = {"files": {"old.lua": {"output_sha256": sha256(b"generated")}}}
            _, _, deleted = apply_bundle(directory, old, {}, complete=True)
            self.assertEqual(deleted, 0)
            self.assertEqual(path.read_bytes(), b"edited")

    def test_untrusted_paths_cannot_escape_output(self):
        for name in ["../bad.lua", "/bad.lua", "x/../../bad.lua", "bad\\file.lua", "a.bin"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                safe_relative(name)

if __name__ == "__main__": unittest.main()
