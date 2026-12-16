"""Real native checks for GitHub Actions; generated Lua is compiled, never run.

AZEX_REQUIRE_NATIVE=1 makes a missing LuaJIT/LJD a failure instead of a skip.
Real CDN fixtures are optional unless AZEX_REQUIRE_FIXTURES=1 is set as well.
"""
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from azex import extraction as ex


class NativeTests(unittest.TestCase):
    def native(self):
        luajit = os.environ.get("LUAJIT_PATH", "luajit")
        if not shutil.which(luajit) or not importlib.util.find_spec("ljd"):
            if os.environ.get("AZEX_REQUIRE_NATIVE") == "1":
                self.fail("Install the project requirements and stock LuaJIT for native validation")
            self.skipTest("Stock LuaJIT and installed pinned LJD required; run in GitHub Actions")
        return luajit

    def fixtures(self, *names):
        values = [os.environ.get(name) for name in names]
        if not all(values):
            if os.environ.get("AZEX_REQUIRE_FIXTURES") == "1":
                self.fail("Missing native fixture environment: " + ", ".join(names))
            self.skipTest("Set " + ", ".join(names) + " for real CDN/native decoder checks")
        return values

    def test_literal_bytes_survive_native_compile_without_execution(self):
        luajit = self.native()
        from ljd import tools
        from ljd.rawdump import parser
        cases = [
            "", "]", "]]", "\n\n\n]", "\n\n\n]]", "]=[\n]=]\n]\n",
            "中文 日本語 한글 🌊\nsecond\nthird\nfourth]",
            'quotes " \\ \r\n\t',
            "".join(chr(i) + "123" for i in range(32)) + "\x7f\u0080\u009f\u2028",
        ]
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            for number, value in enumerate(cases):
                with self.subTest(value=repr(value)):
                    source = work / f"constant-{number}.lua"
                    compiled = work / f"constant-{number}.lj"
                    source.write_text("return " + ex.lua_string_literal(value) + "\n", encoding="utf-8")
                    ex._run([ex._executable(luajit), "-b", str(source), str(compiled)], cwd=work, timeout=30)
                    dump = ex._read_output(compiled, "stock LuaJIT", ex.LUAJIT_MAGIC)
                    ex._select_ljd_version(dump[3])
                    header, prototype = parser.parse(str(compiled))
                    self.assertIsNotNone(header)
                    self.assertIsNotNone(prototype)
                    self.assertIn(value, prototype.constants.complex_constants)
                    # The LJD-generated source must compile back to the same constant.
                    decompiled = work / "ljd.lua"
                    decompiled.write_text(ex._decompile(dump), encoding="utf-8")
                    checked = work / "ljd.lj"
                    ex._run([ex._executable(luajit), "-b", str(decompiled), str(checked)], cwd=work, timeout=30)
                    _, roundtrip = parser.parse(str(checked))
                    self.assertIsNotNone(roundtrip)
                    self.assertIn(value, roundtrip.constants.complex_constants)
            # Executing this candidate would raise. Compilation must still succeed.
            candidate = work / "never-execute.lua"
            candidate.write_text('error("AZEX must never execute generated source")\n', encoding="utf-8")
            ex._run([ex._executable(luajit), "-b", str(candidate), str(work / "never-execute.lj")], cwd=work, timeout=30)

    def test_real_bundle_reader_container_and_hash(self):
        bundle, uabdec = self.fixtures("AZEX_BUNDLE", "UABDEC_PATH")
        with tempfile.TemporaryDirectory() as temporary:
            records = ex.extract_bundle(bundle, uabdec, temporary)
            self.assertTrue(records)
            self.assertEqual(len(records), len({r["relative_path"].casefold() for r in records}))
            for record in records:
                self.assertEqual(record["raw_sha256"], hashlib.sha256(record["raw_bytes"]).hexdigest())
                self.assertFalse(Path(record["relative_path"]).is_absolute())
                self.assertNotIn("..", Path(record["relative_path"]).parts)
            self.assertEqual(list(Path(temporary).iterdir()), [])

    def test_real_bcdec51_ljd_compile_and_incremental_skip(self):
        luajit = self.native()
        bytecode, bcdec = self.fixtures("AZEX_RAW_BYTECODE", "BCDEC_PATH")
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "output.lua"
            result = ex.process_script(bytecode, target, bcdec, luajit)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["raw_sha256"], hashlib.sha256(Path(bytecode).read_bytes()).hexdigest())
            result2 = ex.process_script(bytecode, target, "deliberately-missing-bcdec", luajit, previous=result)
            self.assertEqual(result2["status"], "skipped", result2)


if __name__ == "__main__":
    unittest.main()
