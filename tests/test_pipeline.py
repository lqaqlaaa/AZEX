"""Exercise full orchestration with deterministic worker and CDN boundaries."""
import argparse
import concurrent.futures
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from azex import extraction, pipeline


class InlineExecutor:
    def __init__(self, **kwargs): pass
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def submit(self, fn, *args):
        future = concurrent.futures.Future()
        try: future.set_result(fn(*args))
        except BaseException as error: future.set_exception(error)
        return future


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.args = argparse.Namespace(server="CN", output=str(self.root / "out"),
            cache=str(self.root / "cache"), work=str(self.root / "work"), limit=0,
            workers=2, uabdec="uabdec", bcdec="bcdec", luajit="luajit")
        self.records = [{"name": "a.lua", "data": b"input a"}, {"name": "b.lua", "data": b"input b"}]
        self.assets = [{"path": "scripts32", "size": 123, "md5": "1" * 32}]
        self.version = "1"
        self.bad_worker = False
        self.source = self.root / "asset.bin"
        self.source.write_bytes(b"raw resource")
        self.worker_calls = 0

    def worker(self, source, target, *args):
        self.worker_calls += 1
        if self.bad_worker: return {"ok": False, "error": "deliberate worker failure"}
        Path(target).write_bytes(b"return 1\n")
        return {"ok": True}

    def invoke(self):
        current = {"version": self.version, "cdn": "https://example.invalid/", "assets": self.assets}
        with patch.object(pipeline, "snapshot", return_value=current), \
             patch.object(pipeline, "download", return_value=self.source), \
             patch.object(pipeline, "tool_fingerprint", return_value="tool"), \
             patch.object(extraction, "extract_bundle", return_value=self.records.copy()), \
             patch.object(pipeline, "_process", side_effect=self.worker), \
             patch.object(concurrent.futures, "ProcessPoolExecutor", InlineExecutor):
            return pipeline.run(self.args)

    def state(self):
        return json.loads((self.root / "out/.azex/CN.json").read_text())

    def test_full_replay_verifies_files_without_changing_checkpoint(self):
        self.assertEqual(self.invoke(), 0)
        before = {str(p): (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in (self.root / "out").rglob("*") if p.is_file()}
        self.assertTrue(self.state()["complete"])
        self.assertEqual(self.worker_calls, 2)
        self.assertEqual(self.invoke(), 0)
        after = {str(p): (p.read_bytes(), p.stat().st_mtime_ns)
                 for p in (self.root / "out").rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(self.worker_calls, 2)
        report = json.loads((self.root / "work/reports/CN.json").read_text())
        self.assertEqual((report["cached"], report["written"], report["deleted"]), (2, 0, 0))

    def test_failed_update_keeps_valid_files_version_and_reproduction_inputs(self):
        self.assertEqual(self.invoke(), 0)
        self.version = "2"
        self.assets[0] = dict(self.assets[0], md5="2" * 32)
        self.records = [dict(record, data=b"changed raw") for record in self.records]
        self.bad_worker = True
        self.assertEqual(self.invoke(), 2)
        state = self.state()
        self.assertFalse(state["complete"])
        self.assertFalse(state["assets"]["scripts32"]["complete"])
        self.assertEqual(state["version"], "1")
        self.assertEqual((self.root / "out/versions/CN.txt").read_text(), "1\n")
        self.assertEqual((self.root / "out/CN/a.lua").read_bytes(), b"return 1\n")
        self.assertTrue(list((self.root / "work/CN/jobs").glob("*/input/a.lua")))

    def test_removed_resource_is_retired_after_complete_pass(self):
        self.assets.append({"path": "sharecfgdata/test", "size": 123, "md5": "3" * 32})
        self.assertEqual(self.invoke(), 0)
        stale = self.root / "out/CN/sharecfgdata/test.lua"
        self.assertTrue(stale.exists())
        self.assets.pop()
        self.version = "2"
        self.assertEqual(self.invoke(), 0)
        self.assertNotIn("sharecfgdata/test", self.state()["assets"])
        self.assertFalse(stale.exists())
        self.assertTrue(self.state()["complete"])

    def test_changed_output_hash_requires_regeneration(self):
        self.assertEqual(self.invoke(), 0)
        (self.root / "out/CN/a.lua").write_bytes(b"tampered")
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.worker_calls, 3)
        self.assertEqual((self.root / "out/CN/a.lua").read_bytes(), b"return 1\n")


if __name__ == "__main__": unittest.main()
