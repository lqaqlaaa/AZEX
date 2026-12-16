"""Portable regressions; run with python -m unittest discover -s tests -v."""
from concurrent.futures import ProcessPoolExecutor
import hashlib
import importlib.util
import json
import multiprocessing
import pickle
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from azex import extraction as ex

DUMP = b"\x1bLJ\x02\x02\x00"


def string_dump(value, version=2):
    """Build a stripped KSTR/RET1 dump from the documented LuaJIT format."""
    def uleb(number):
        result = bytearray()
        while number >= 128:
            result.append((number & 127) | 128)
            number >>= 7
        result.append(number)
        return bytes(result)
    text = value.encode("utf-8")
    kstr, ret1 = (0x27, 0x4C) if version == 2 else (0x25, 0x48)
    prototype = (b"\x02\x00\x01\x00\x01\x00\x02"
                 + struct.pack("<II", kstr, ret1 | (2 << 16))
                 + uleb(5 + len(text)) + text)
    return b"\x1bLJ" + bytes([version, 2]) + uleb(len(prototype)) + prototype + b"\0"


def tool(directory, name, body):
    path = directory / name
    path.write_text("#!" + sys.executable + "\n" + body)
    path.chmod(0o700)
    return path


def reader(name="main", raw=DUMP, container=None, path_id=1, kind="TextAsset"):
    asset = SimpleNamespace(m_Name=name, m_Script=raw)
    return SimpleNamespace(type=SimpleNamespace(name=kind), path_id=path_id,
                           container=container, read=lambda: asset)


class PathTests(unittest.TestCase):
    def test_public_repository_examples(self):
        examples = [
            ("Skill_1", "Assets/Lua/GameCfg/Skill/skill_1.lua.bytes", "gamecfg/skill/skill_1.lua"),
            ("ailunsamuna1", "Assets/AssetBundles/Lua/GameCfg/Story/ailunsamuna1.lua", "gamecfg/story/ailunsamuna1.lua"),
            ("AssistantInfo", "Assets/Lua/GameCfg/AssistantInfo.lua", "gamecfg/assistantinfo.lua"),
            ("ship_data_statistics", "Assets/Lua/ShareCfg/ship_data_statistics.lua.bytes", "sharecfg/ship_data_statistics.lua"),
            ("Main", "Assets/Resources/Lua/Main.lua.bytes", "main.lua"),
            ("foo", "Assets/Lua/CN/GameCfg/Skill/skill_1.lua.bytes", "gamecfg/skill/skill_1.lua"),
            ("CN/GameCfg/Skill/skill_1.lua", None, "gamecfg/skill/skill_1.lua"),
            ("GameCfg.Skill.skill_1.lua.bytes", None, "gamecfg/skill/skill_1.lua"),
            ("main.lua.bin", None, "main.lua"),
            ("main.lua.bytes.bin", None, "main.lua"),
            ("foo", "Assets/Lua/GameCfg/Story/EN/foo.lua", "gamecfg/story/en/foo.lua"),
            ("Assets\\Lua\\GameCfg\\Skill\\skill_1.lua", None, "gamecfg/skill/skill_1.lua"),
        ]
        for name, container, expected in examples:
            with self.subTest(name=name, container=container):
                self.assertEqual(ex.script_relative_path(name, container), expected)

    def test_rejects_unsafe_paths_before_stripping_prefix(self):
        for value in ("../main", "Assets/../Lua/main", "/main", "C:/main", "\\main", "a//b", "a/./b", "bad\x00name", "bad\nname", "Assets/Lua/..", "main:", ".lua"):
            with self.subTest(value=value), self.assertRaises(ex.ExtractionError):
                ex.script_relative_path(value)

    def test_container_wins_over_flat_name(self):
        self.assertEqual(ex.script_relative_path("foo", "Assets/Lua/GameCfg/Story/foo.lua.bytes"), "gamecfg/story/foo.lua")

    def test_unknown_container_retains_subdirectories(self):
        self.assertEqual(ex.script_relative_path("foo", "custom/nested/foo.lua.bytes"), "custom/nested/foo.lua")


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "scripts32"
        self.source.write_bytes(ex.UNITYFS_MAGIC + b"fixture")
        self.temporary = self.root / "scratch"

    def extract(self, objects):
        fake = SimpleNamespace(load=lambda path: SimpleNamespace(objects=objects))
        with patch.dict(sys.modules, {"UnityPy": fake}):
            return ex.extract_bundle(self.source, None, self.temporary)

    def test_exact_binary_surrogateescape_and_hash(self):
        raw = bytes(range(256)) + b"\0\xff\x1bLJ"
        result = self.extract([reader(raw=raw.decode("utf-8", "surrogateescape"))])[0]
        self.assertEqual(result["raw_bytes"], raw)
        self.assertEqual(result["data"], raw)
        self.assertEqual(result["name"], "main.lua")
        self.assertEqual(result["asset_name"], "main")
        self.assertIs(result["data"], result["raw_bytes"])
        self.assertEqual(result["raw_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(list(self.temporary.iterdir()), [])

    def test_standard_bundle_does_not_run_uabdec(self):
        with patch.object(ex, "_run", side_effect=AssertionError("must not decode standard bundle")):
            self.assertEqual(self.extract([reader()])[0]["relative_path"], "main.lua")

    def test_modified_bundle_runs_decoder_and_loads_its_output(self):
        self.source.write_bytes(b"modified Unity bundle")
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            Path(command[2]).write_bytes(ex.UNITYFS_MAGIC + b"decoded")
        def load(path):
            self.assertEqual(Path(path).read_bytes(), ex.UNITYFS_MAGIC + b"decoded")
            return SimpleNamespace(objects=[reader()])
        with patch.object(ex, "_run", side_effect=run), patch.dict(sys.modules, {"UnityPy": SimpleNamespace(load=load)}):
            result = ex.extract_bundle(self.source, "uabdec", self.temporary, timeout=2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result[0]["raw_bytes"], DUMP)
        self.assertEqual(list(self.temporary.iterdir()), [])

    def test_modified_bundle_cannot_skip_decoder(self):
        self.source.write_bytes(b"modified")
        with self.assertRaisesRegex(ex.ExtractionError, "requires uabdec"):
            ex.extract_bundle(self.source, None, self.temporary)

    def test_missing_and_wrong_decoder_outputs(self):
        self.source.write_bytes(b"modified")
        for raw in (None, b"", b"garbage", b"UnityFSx"):
            def run(command, **kwargs):
                if raw is not None:
                    Path(command[2]).write_bytes(raw)
            with self.subTest(raw=raw), patch.object(ex, "_run", side_effect=run), self.assertRaises(ex.ExtractionError):
                ex.extract_bundle(self.source, "uabdec", self.temporary)
            self.assertEqual(list(self.temporary.iterdir()), [])

    def test_no_textasset_empty_asset_and_parse_failure(self):
        for objects in ([], [reader(kind="Texture2D")], [reader(raw=b"")], [reader(raw=object())]):
            with self.subTest(objects=objects), self.assertRaises(ex.ExtractionError):
                self.extract(objects)
        fake = SimpleNamespace(load=lambda path: (_ for _ in ()).throw(ValueError("invalid bundle")))
        with patch.dict(sys.modules, {"UnityPy": fake}), self.assertRaisesRegex(ex.ExtractionError, "invalid bundle"):
            ex.extract_bundle(self.source, None, self.temporary)

    def test_container_sorting_and_distinct_leaf_names(self):
        objects = [reader("same", container="Assets/Lua/GameCfg/Story/same.lua", path_id=2),
                   reader("same", container="Assets/Lua/GameCfg/Skill/same.lua", path_id=1)]
        result = self.extract(objects)
        self.assertEqual([r["relative_path"] for r in result], ["gamecfg/skill/same.lua", "gamecfg/story/same.lua"])
        self.assertEqual([r["name"] for r in result], ["gamecfg/skill/same.lua", "gamecfg/story/same.lua"])
        self.assertTrue(all(isinstance(r["data"], bytes) for r in result))

    def test_case_collisions_fail_without_partial_result(self):
        with self.assertRaisesRegex(ex.ExtractionError, "Duplicate resource"):
            self.extract([reader("Main"), reader("main", path_id=2)])

    def test_missing_bundle(self):
        with self.assertRaisesRegex(ex.ExtractionError, "not a file"):
            ex.extract_bundle(self.root / "missing", None, self.temporary)


class LiteralTests(unittest.TestCase):
    def test_unicode_long_brackets_newlines_and_controls(self):
        value = '中文\nline]]\nline\nend]"\\\r\t\x001\x011\x7f\u0080'
        quoted = ex.lua_string_literal(value)
        self.assertTrue(quoted.startswith('"') and quoted.endswith('"'))
        self.assertIn("中文", quoted)
        self.assertNotIn("\n", quoted)
        self.assertIn("\\0001", quoted)
        self.assertIn("\\0011", quoted)
        self.assertIn("\\194\\128", quoted)
        self.assertIn("line]]", quoted)
        self.assertIn("end]", quoted)

    def test_surrogateescaped_raw_byte(self):
        self.assertEqual(ex.lua_string_literal("\udcff"), '"\\255"')
        with self.assertRaises(ValueError):
            ex.lua_string_literal("\ud800")

    @unittest.skipUnless(importlib.util.find_spec("ljd"), "install pinned LJD or supply its source via PYTHONPATH")
    def test_actual_ljd_pipeline_and_non_string_delegation(self):
        from ljd.lua import writer
        from ljd.ast import nodes
        ex.install_ljd_string_patch()
        patched = writer.Visitor.visit_constant
        ex.install_ljd_string_patch()
        self.assertIs(writer.Visitor.visit_constant, patched)
        for version in (2, 1, 2, 1):
            for value in ("中文\nline]]\nline\nend]", "\n\n\n]", "\x00\x011", "", '"\\'):
                with self.subTest(version=version, value=value):
                    self.assertEqual(ex._decompile(string_dump(value, version)).strip(), "return " + ex.lua_string_literal(value))
        visitor = writer.Visitor()
        node = nodes.Constant()
        node.type, node.value = nodes.Constant.T_INTEGER, 123
        visitor.visit_constant(node)
        self.assertEqual(visitor.print_queue[-1][:2], (writer.CMD_WRITE, 123))


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "raw input.lua.bytes"
        self.source.write_bytes(DUMP)
        self.target = self.root / "output" / "main.lua"
        self.target.parent.mkdir()
        self.target.write_text("return 'previous valid file'\n")
        self.old = self.target.read_bytes()

    def run_tool(self, command, **kwargs):
        self.assertGreater(kwargs["timeout"], 0)
        if command[0] == "bcdec51":
            self.assertEqual(Path(command[1]).read_bytes(), DUMP)
            (Path(command[2]) / "input.lj").write_bytes(DUMP)
        else:
            self.assertEqual(command[:2], ["luajit", "-b"])
            self.assertTrue(Path(command[2]).is_file())
            Path(command[3]).write_bytes(DUMP)

    def process(self, run=None, decompile="return 'new'\n", **kwargs):
        with patch.object(ex, "_run", side_effect=run or self.run_tool), patch.object(ex, "_decompile", return_value=decompile):
            return ex.process_script(self.source, self.target, "bcdec51", **kwargs)

    def assert_preserved(self, result, stage):
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["stage"], stage)
        self.assertTrue(result["error"])
        self.assertEqual(self.target.read_bytes(), self.old)
        self.assertEqual([p.name for p in self.target.parent.iterdir()], ["main.lua"])
        json.dumps(result)

    def test_success_always_decodes_lj_signature_and_atomic_publish(self):
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            self.assertEqual(self.target.read_bytes(), self.old)
            self.run_tool(command, **kwargs)
        result = self.process(run=run)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "success")
        self.assertEqual([c[0] for c in calls], ["bcdec51", "luajit"])
        self.assertEqual(self.target.read_text(), "return 'new'\n")
        self.assertEqual(result["raw_sha256"], hashlib.sha256(DUMP).hexdigest())
        self.assertEqual(result["output_sha256"], hashlib.sha256(self.target.read_bytes()).hexdigest())
        json.dumps(result)

    def test_headerless_sharecfgdata_splits_in_order_and_compiles_once(self):
        raw = bytes.fromhex("b002030300000105084eff000051ff01")
        self.source.write_bytes(raw)
        calls = []
        def run(command, **kwargs):
            calls.append(command)
            if command[0] == "bcdec51":
                self.assertEqual(command[1], "--split")
                self.assertEqual(Path(command[2]).read_bytes(), raw)
                for i in range(2):
                    (Path(command[3]) / f"{i:06d}.lj").write_bytes(DUMP)
            else:
                self.assertEqual(command[:2], ["luajit", "-b"])
                source = Path(command[2]).read_text()
                self.assertLess(source.index("return 41"), source.index("return 42"))
                self.assertEqual(source.count("(function()"), 3)
                Path(command[3]).write_bytes(DUMP)
        with patch.object(ex, "_run", side_effect=run), patch.object(ex, "_decompile", side_effect=["return 41\n", "return 42\n"]):
            result = ex.process_script(self.source, self.target, "bcdec51")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["segments"], 2)
        self.assertEqual(result["raw_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(len(calls), 2)

    def test_missing_split_segment_preserves_previous_output(self):
        self.source.write_bytes(b"raw stream")
        def run(command, **kwargs):
            (Path(command[3]) / "000001.lj").write_bytes(DUMP)
        self.assert_preserved(self.process(run=run), "bcdec")

    def test_later_split_failure_preserves_previous_output(self):
        self.source.write_bytes(b"raw stream")
        def run(command, **kwargs):
            for i in range(2):
                (Path(command[3]) / f"{i:06d}.lj").write_bytes(DUMP)
        with patch.object(ex, "_run", side_effect=run), patch.object(ex, "_decompile", side_effect=["return 41\n", ValueError("bad second root")]):
            result = ex.process_script(self.source, self.target, "bcdec51")
        self.assert_preserved(result, "ljd")

    def test_raw_sha_skip_validates_previous_output(self):
        result = self.process()
        with patch.object(ex, "_run", side_effect=AssertionError("unchanged must skip")):
            skipped = ex.process_script(self.source, self.target, "bcdec51", previous=result)
        self.assertEqual(skipped["status"], "skipped")
        self.target.write_text("corrupted output")
        self.assertFalse(ex.can_skip(result["raw_sha256"], self.target, result))
        self.target.unlink()
        self.assertFalse(ex.can_skip(result["raw_sha256"], self.target, result))

    def test_failed_previous_and_pipeline_change_must_not_skip(self):
        result = self.process()
        for changed in ({**result, "ok": False}, {**result, "pipeline": "old"}, {**result, "raw_sha256": "different"}):
            self.assertFalse(ex.can_skip(result["raw_sha256"], self.target, changed))

    def test_decoder_nonzero_and_timeout_preserve_previous_file(self):
        for error in (ex.CommandError("exit 7"), ex.CommandError("timed out")):
            def run(*args, **kwargs):
                raise error
            self.assert_preserved(self.process(run=run), "bcdec")

    def test_decoder_missing_empty_bad_magic_version_flags(self):
        for payload in (None, b"", b"nonsense", b"\x1bLJ\x80\x02\0", b"\x1bLJ\x02\x80\0"):
            def run(command, **kwargs):
                if payload is not None:
                    (Path(command[2]) / "input.lj").write_bytes(payload)
            with self.subTest(payload=payload):
                self.assert_preserved(self.process(run=run), "bcdec")

    def test_ljd_error_and_empty_source(self):
        with patch.object(ex, "_run", side_effect=self.run_tool), patch.object(ex, "_decompile", side_effect=ValueError("AST failure")):
            result = ex.process_script(self.source, self.target, "bcdec51")
        self.assert_preserved(result, "ljd")

    def test_compile_failure_and_missing_output_preserve_previous_file(self):
        for mode in ("nonzero", "missing", "badmagic"):
            def run(command, **kwargs):
                if command[0] == "bcdec51":
                    self.run_tool(command, **kwargs)
                elif mode == "nonzero":
                    raise ex.CommandError("Lua syntax error")
                elif mode == "badmagic":
                    Path(command[3]).write_bytes(b"invalid")
            with self.subTest(mode=mode):
                self.assert_preserved(self.process(run=run), "compile")

    def test_input_empty_missing_same_path_and_output_symlink(self):
        self.source.write_bytes(b"")
        self.assert_preserved(self.process(), "input")
        self.source.unlink()
        self.assert_preserved(self.process(), "input")
        same = ex.process_script(self.target, self.target, "bcdec51")
        self.assertFalse(same["ok"])
        self.assertEqual(self.target.read_bytes(), self.old)
        self.source.write_bytes(DUMP)
        linked = self.root / "link.lua"
        linked.symlink_to(self.target)
        result = ex.process_script(self.source, linked, "bcdec51")
        self.assertFalse(result["ok"])
        self.assertEqual(self.target.read_bytes(), self.old)

    def test_invalid_timeout_returns_clear_failure(self):
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.subTest(timeout=timeout):
                self.assert_preserved(self.process(timeout=timeout), "input")

    def test_worker_is_pickleable(self):
        self.assertIs(pickle.loads(pickle.dumps(ex.process_script)), ex.process_script)

    @unittest.skipUnless(importlib.util.find_spec("ljd"), "requires pinned LJD")
    def test_real_subprocess_contract(self):
        raw = string_dump("中文\n]]\nline\nend]")
        bcdec = tool(self.root, "fake bcdec", "from pathlib import Path\nimport sys\n(Path(sys.argv[2])/'input.lj').write_bytes(" + repr(raw) + ")\n")
        compiler = tool(self.root, "fake luajit", "from pathlib import Path\nimport sys\nassert sys.argv[1] == '-b'\nPath(sys.argv[3]).write_bytes(" + repr(DUMP) + ")\n")
        result = ex.process_script(self.source, self.target, bcdec, compiler)
        self.assertTrue(result["ok"], result)
        self.assertIn('中文\\n]]', self.target.read_text())

    @unittest.skipUnless(importlib.util.find_spec("ljd"), "requires pinned LJD")
    def test_process_pool_spawn(self):
        context = multiprocessing.get_context("spawn")
        try:
            lock = context.Lock()
            del lock
        except (FileNotFoundError, NotImplementedError) as error:
            self.skipTest(f"Host does not provide multiprocessing semaphores: {error}")
        raw = string_dump("中文\n]]\nline\nend]")
        bcdec = tool(self.root, "fake bcdec", "from pathlib import Path\nimport sys\n(Path(sys.argv[2])/'input.lj').write_bytes(" + repr(raw) + ")\n")
        compiler = tool(self.root, "fake luajit", "from pathlib import Path\nimport sys\nassert sys.argv[1] == '-b'\nPath(sys.argv[3]).write_bytes(" + repr(DUMP) + ")\n")
        with ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn")) as pool:
            futures = [pool.submit(ex.process_script, self.source, self.root / f"worker-{i}.lua", bcdec, compiler) for i in range(2)]
            results = [f.result(timeout=30) for f in futures]
        self.assertTrue(all(r["ok"] for r in results), results)
        self.assertEqual((self.root / "worker-0.lua").read_text(), (self.root / "worker-1.lua").read_text())


class CommandTests(unittest.TestCase):
    def test_real_nonzero_reports_exit_code_and_tail(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ex.CommandError, "code 7.*diagnostic"):
                ex._run([sys.executable, "-c", "import sys; print('diagnostic'); sys.exit(7)"], cwd=Path(temporary), timeout=5)

    def test_real_timeout(self):
        with tempfile.TemporaryDirectory() as temporary, self.assertRaisesRegex(ex.CommandError, "timed out"):
            ex._run([sys.executable, "-c", "while True: pass"], cwd=Path(temporary), timeout=0.1)

    def test_missing_executable(self):
        with tempfile.TemporaryDirectory() as temporary, self.assertRaisesRegex(ex.CommandError, "Cannot start"):
            ex._run(["azex-deliberately-nonexistent-tool"], cwd=Path(temporary), timeout=1)


if __name__ == "__main__":
    unittest.main()
