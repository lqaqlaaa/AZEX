"""Independent Unity TextAsset extraction and checked Lua generation.

Dependencies are pinned in requirements.txt. LJD keeps its upstream GPL-3.0-or-later
and MIT notices (see THIRD_PARTY_NOTICES.md); no upstream source is vendored here.
The entry points are top-level/pickleable for ProcessPoolExecutor workers.
"""
from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import tempfile
from typing import Any, Mapping, TypedDict

LJD_COMMIT = "5c6537d215638611fe66c94ec0d3f8091570b7b3"
PIPELINE_VERSION = "azex-processor-v2:" + LJD_COMMIT
COMMAND_TIMEOUT = 120.0
UNITYFS_MAGIC = b"UnityFS\x00"
LUAJIT_MAGIC = b"\x1bLJ"
# Names verified against AzurLaneTools/AzurLaneLuaScripts/CN; lower case is
# deliberate (e.g. require("GameCfg/AssistantInfo") -> gamecfg/assistantinfo.lua).
SCRIPT_ROOTS = frozenset({
    "controller", "fixed", "framework", "gamecfg", "mgr", "mod", "model",
    "net", "nodecanvas", "rouge", "sharecfg", "sharecfgdata", "support", "view",
})
REGIONS = frozenset({"CN", "EN", "JP", "KR", "TW"})
WRAPPERS = frozenset({
    "assets", "assetbundles", "bundles", "luabundle", "luabundles", "lua",
    "luas", "scripts", "scripts32", "scripts64", "resources", "textassets",
})


class ScriptRecord(TypedDict):
    name: str
    data: bytes
    asset_name: str
    relative_path: str
    raw_bytes: bytes
    raw_sha256: str
    container: str | None
    path_id: int


class ExtractionError(RuntimeError):
    """A bundle cannot be decoded/extracted without loss or path ambiguity."""


class CommandError(RuntimeError):
    """External tool failed, timed out, or did not produce its promised output."""


def _timeout(value: float) -> float:
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("timeout must be a positive finite number")
    return value


def _executable(path: str | os.PathLike[str]) -> str:
    text = os.fspath(path)
    if not text:
        raise ValueError("executable path is empty")
    # Preserve bare PATH lookups, but resolve ./bin/tool before changing cwd.
    if isinstance(path, os.PathLike) or "/" in text or "\\" in text:
        return str(Path(text).absolute())
    return text


def _run(command: list[str], *, cwd: Path, timeout: float) -> None:
    # File-backed output avoids holding arbitrarily large native diagnostics in RAM.
    with tempfile.TemporaryFile() as log:
        try:
            result = subprocess.run(
                command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, timeout=timeout, check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise CommandError(f"{command[0]} timed out after {timeout:g}s") from error
        except OSError as error:
            raise CommandError(f"Cannot start {command[0]}: {error}") from error
        if result.returncode != 0:
            log.seek(0, os.SEEK_END)
            size = log.tell()
            log.seek(max(0, size - 8192))
            diagnostic = log.read().decode("utf-8", "replace").strip()
            raise CommandError(
                f"{command[0]} exited with code {result.returncode}"
                + (f": {diagnostic}" if diagnostic else "")
            )


def _read_output(path: Path, label: str, magic: bytes) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise CommandError(f"{label} did not create a regular output file: {path.name}")
    data = path.read_bytes()
    if not data.startswith(magic):
        raise CommandError(f"{label} output has an invalid header: {data[:12].hex() or 'empty'}")
    return data


def _check_luajit(data: bytes, label: str) -> None:
    if len(data) < 6 or not data.startswith(LUAJIT_MAGIC) or data[3] not in (1, 2):
        raise CommandError(f"{label} is not supported LuaJIT bytecode (dump version 1/2)")
    # Flags are a ULEB128 field. Current standard flags all fit in one byte.
    if data[4] & ~0x0F:
        raise CommandError(f"{label} contains unsupported LuaJIT flags: {data[4]:#x}")


def _strip_extensions(name: str) -> str:
    # Unity TextAssets may be named *.lua.bytes or *.lua.bin; never split a
    # legitimate basename at its first dot (the original bcdec CLI does that).
    while True:
        extension = next((suffix for suffix in (".bytes", ".bin", ".lj", ".luac", ".lua")
                          if name.lower().endswith(suffix)), None)
        if extension is None:
            return name
        name = name[:-len(extension)]


def _safe_parts(text: str) -> list[str]:
    if not isinstance(text, str) or not text or any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise ExtractionError(f"Invalid resource path: {text!r}")
    text = text.replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        raise ExtractionError(f"Absolute resource path: {text!r}")
    parts = text.split("/")
    if any(p in ("", ".", "..") or ":" in p for p in parts):
        raise ExtractionError(f"Unsafe resource path: {text!r}")
    return parts


def script_relative_path(name: str, container: str | None = None) -> str:
    """Return repository-style path relative to the caller's server directory.

    Prefer reader.container, retaining directories instead of flattening m_Name.
    Assets/.../Lua/GameCfg/Story/Foo.lua.bytes -> gamecfg/story/foo.lua.
    A flat m_Name with a dotted module name is also supported.
    """
    source = container or name
    parts = _safe_parts(source)
    parts[-1] = _strip_extensions(parts[-1])
    # A dotted module name is meaningful only in the m_Name fallback.
    if not container and len(parts) == 1:
        parts = parts[0].split(".")
    for i, part in enumerate(parts[:-1]):
        # A language-named child of gamecfg/etc is not a server prefix.
        if part.lower() in SCRIPT_ROOTS:
            break
        if part.upper() in REGIONS and all(p.lower() in WRAPPERS for p in parts[:i]):
            parts = parts[i + 1:]
            break
    script_root = next((i for i, part in enumerate(parts[:-1]) if part.lower() in SCRIPT_ROOTS), None)
    if script_root is not None:
        parts = parts[script_root:]
    else:
        # For root files (main.lua, include.lua), strip known Unity/Lua prefixes.
        indices = [i for i, part in enumerate(parts[:-1]) if part.lower() in WRAPPERS]
        if indices:
            parts = parts[indices[-1] + 1:]
    if not parts or any(not p or p in (".", "..") for p in parts):
        raise ExtractionError(f"Empty resource module: {source!r}")
    result = PurePosixPath(*(p.lower() for p in parts)).as_posix() + ".lua"
    return result


def _raw_script(value: Any) -> bytes:
    if isinstance(value, str):
        # UnityPy 1.25.4 uses surrogateescape for the binary TextAsset string.
        # Never use replacement encoding: it destroys raw bytecode and rawSHA.
        return value.encode("utf-8", "surrogateescape")
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    raise ExtractionError(f"Unsupported TextAsset.m_Script type: {type(value).__name__}")


def extract_bundle(
    input_path: str | os.PathLike[str],
    uabdec_path: str | os.PathLike[str] | None,
    temporary_dir: str | os.PathLike[str],
    *, timeout: float = COMMAND_TIMEOUT,
) -> list[ScriptRecord]:
    """Extract exact raw TextAsset bytes; caller decides how to persist/queue them.

    Standard UnityFS is parsed directly. All other input requires uabdec INPUT
    OUTPUT_FILE. Errors raise ExtractionError; no partial result is returned.
    Each invocation owns and cleans a unique child of temporary_dir.
    """
    try:
        timeout = _timeout(timeout)
        source = Path(input_path).absolute()
        if not source.is_file():
            raise ExtractionError(f"Bundle is not a file: {source}")
        with source.open("rb") as stream:
            standard = stream.read(len(UNITYFS_MAGIC)) == UNITYFS_MAGIC
        parent = Path(temporary_dir).absolute()
        parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="azex-bundle-", dir=parent) as temporary:
            work = Path(temporary)
            bundle = source
            if not standard:
                if uabdec_path is None:
                    raise ExtractionError("Modified bundle requires uabdec_path")
                bundle = work / "decoded.bundle"
                _run([_executable(uabdec_path), str(source), str(bundle)], cwd=work, timeout=timeout)
                _read_output(bundle, "uabdec", UNITYFS_MAGIC)
            import UnityPy  # Lazy import keeps the worker's other helpers importable.
            environment = UnityPy.load(str(bundle))
            records: list[ScriptRecord] = []
            destinations: dict[str, str] = {}
            for reader in environment.objects:
                if reader.type.name != "TextAsset":
                    continue
                asset = reader.read()
                name = asset.m_Name
                container = reader.container or None
                relative = script_relative_path(name, container)
                if relative.casefold() in destinations:
                    raise ExtractionError(
                        f"Duplicate resource path {relative!r}: {destinations[relative.casefold()]!r} and {name!r}"
                    )
                raw = _raw_script(asset.m_Script)
                if not raw:
                    raise ExtractionError(f"Empty TextAsset: {name!r}")
                destinations[relative.casefold()] = name
                records.append({
                    "name": relative, "data": raw, "asset_name": name,
                    "relative_path": relative, "raw_bytes": raw,
                    "raw_sha256": hashlib.sha256(raw).hexdigest(),
                    "container": container, "path_id": reader.path_id,
                })
            if not records:
                raise ExtractionError("Bundle contains no TextAsset scripts")
            return sorted(records, key=lambda record: record["relative_path"])
    except ExtractionError:
        raise
    except Exception as error:
        raise ExtractionError(f"Cannot extract {input_path}: {type(error).__name__}: {error}") from error


def lua_string_literal(value: str) -> str:
    """Quote Lua 5.1/LuaJIT strings, retaining Unicode and exact control values.

    Decimal escapes have exactly three digits, so a following digit cannot be
    consumed. Quoted strings also avoid long-bracket closure/newline semantics.
    """
    if not isinstance(value, str):
        raise TypeError("Lua string constant must be str")
    escaped = []
    replacements = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}
    for character in value:
        code = ord(character)
        if character in replacements:
            escaped.append(replacements[character])
        elif code < 32 or 127 <= code <= 159:
            # U+0080..009F are Unicode, not raw single-byte Lua escapes.
            escaped.extend(f"\\{byte:03d}" for byte in character.encode("utf-8"))
        elif 0xDC80 <= code <= 0xDCFF:
            escaped.append(f"\\{code - 0xDC00:03d}")
        elif 0xD800 <= code <= 0xDFFF:
            raise ValueError("Unpaired surrogate in Lua string")
        else:
            escaped.append(character)
    return '"' + "".join(escaped) + '"'


def install_ljd_string_patch() -> None:
    """Idempotent patch; non-string constants delegate to the upstream method."""
    from ljd.ast import nodes
    from ljd.lua import writer
    original = writer.Visitor.visit_constant
    if getattr(original, "_azex_safe_strings", False):
        return

    def visit_constant(self: Any, node: Any) -> None:
        if node.type == nodes.Constant.T_STRING:
            self._write(lua_string_literal(node.value))
        else:
            original(self, node)

    visit_constant._azex_safe_strings = True
    visit_constant.__wrapped__ = original
    writer.Visitor.visit_constant = visit_constant


def install_ljd_statement_patch() -> None:
    """End AST statements explicitly for LuaJIT parsers that reject newline calls."""
    from ljd.lua import writer
    original = writer.Visitor._end_statement
    if getattr(original, "_azex_separators", False):
        return

    def end_statement(self: Any, statement: Any) -> None:
        if statement in (writer.STATEMENT_ASSIGNMENT, writer.STATEMENT_FUNCTION_CALL):
            self._write(";")
        original(self, statement)

    end_statement._azex_separators = True
    end_statement.__wrapped__ = original
    writer.Visitor._end_statement = end_statement


def _write_split_lua(parts: list[Path], candidate: Path, timeout: float) -> None:
    """Preserve independent chunk calls and isolate locals/constants per root.

    The extra group every 256 roots also bounds the number of child prototypes
    in the outer chunk (current CN has more than 53,000 roots in one resource).
    """
    with candidate.open("wb") as stream:
        stream.write(b"-- Generated from independent sharecfgdata bytecode roots.\n")
        for index, path in enumerate(parts):
            decoded = _read_output(path, "bcdec51 segment", LUAJIT_MAGIC)
            _check_luajit(decoded, "bcdec51 segment")
            lua = _decompile_with_deadline(decoded, timeout)
            if index % 256 == 0:
                stream.write(b"(function()\n")
            stream.write(b"(function()\n")
            stream.write(lua.encode("utf-8"))
            stream.write(b"\nend)();\n")
            if index % 256 == 255 or index == len(parts) - 1:
                stream.write(b"end)();\n")


def _select_ljd_version(dump_version: int) -> None:
    import ljd
    from ljd import tools
    if dump_version == 2:
        tools.set_luajit_version(21)
    elif dump_version == 1:
        # This fixed fork's tools takes 20, but its builder/writer/pseudoasm
        # still compare CURRENT_VERSION against float 2.0. Using integer 20
        # wrongly enables 2.1-only opcodes and can make bisect compare functions.
        # Initialise the same three modules with the correct legacy guard.
        if ljd.CURRENT_VERSION != 2.0:
            from ljd.rawdump.opcode.v20 import _OPCODES
            ljd.CURRENT_VERSION = 2.0
            ljd.rawdump.code._MAP[:] = [None] * 256
            ljd.rawdump.code.init(_OPCODES)
            ljd.ast.builder.init()
            ljd.pseudoasm.instructions.init()
    else:
        raise ValueError(f"Unsupported LuaJIT dump version: {dump_version}")


def _decompile(data: bytes) -> str:
    from ljd import tools
    install_ljd_string_patch()
    install_ljd_statement_patch()
    _select_ljd_version(data[3])
    result = tools.process_bytes(data)
    if not isinstance(result, str) or not result.strip():
        raise RuntimeError("LJD returned empty or non-text Lua source")
    return result


def _decompile_with_deadline(data: bytes, timeout: float) -> str:
    """Bound Python LJD work in the Linux process worker as well as native tools."""
    if not hasattr(signal, "setitimer"):
        return _decompile(data)
    def expired(signum, frame):
        raise TimeoutError(f"LJD exceeded {timeout:g} seconds")
    old_handler = signal.signal(signal.SIGALRM, expired)
    old_timer = signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        return _decompile(data)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old_handler)
        if old_timer[0]:
            signal.setitimer(signal.ITIMER_REAL, *old_timer)


def can_skip(raw_sha256: str, output_path: str | os.PathLike[str], previous: Mapping[str, Any] | None) -> bool:
    """Skip only a previously successful result whose raw AND output hashes match.

    Store the returned worker dictionary in the caller's manifest; failures must
    not replace a previous successful manifest entry. Discard previous entries
    after changing a decoder or other caller-controlled dependency.
    """
    if not previous or previous.get("ok") is not True:
        return False
    if previous.get("raw_sha256") != raw_sha256 or previous.get("pipeline") != PIPELINE_VERSION:
        return False
    path = Path(output_path)
    try:
        return (not path.is_symlink() and path.is_file()
                and previous.get("output_sha256") == hashlib.sha256(path.read_bytes()).hexdigest())
    except OSError:
        return False


def process_script(
    input_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str],
    bcdec_path: str | os.PathLike[str],
    luajit_path: str | os.PathLike[str] = "luajit",
    *, previous: Mapping[str, Any] | None = None, timeout: float = COMMAND_TIMEOUT,
) -> dict[str, Any]:
    """Decode with bcdec51 INPUT OUTPUT_DIR, LJD, and compile-check atomically.

    Always run bcdec, including when the raw input already starts with ESC LJ.
    No generated Lua is executed. Failure returns JSON-safe diagnostics and leaves
    an existing valid output intact. Use in process workers, not parallel threads
    (LJD's opcode selection and writer are process-global).
    """
    result: dict[str, Any] = {
        "ok": False, "status": "failed", "input_path": os.fspath(input_path),
        "output_path": os.fspath(output_path), "raw_sha256": None,
        "output_sha256": None, "pipeline": PIPELINE_VERSION,
        "stage": "input", "error": None, "error_type": None,
    }
    try:
        timeout = _timeout(timeout)
        source = Path(input_path).absolute()
        # Do not resolve the last component: replacing a symlink target could
        # silently overwrite a different valid file.
        target = Path(output_path).absolute()
        if source.resolve() == target.resolve():
            raise ValueError("Input and output paths must differ")
        if target.is_symlink():
            raise ValueError("Output path must not be a symlink")
        raw = source.read_bytes()
        if not raw:
            raise ValueError("Raw bytecode is empty")
        result["raw_sha256"] = hashlib.sha256(raw).hexdigest()
        if can_skip(result["raw_sha256"], target, previous):
            result.update(ok=True, status="skipped", stage="complete", output_sha256=previous["output_sha256"])
            return result
        target.parent.mkdir(parents=True, exist_ok=True)
        # Temporary source, native output and candidate all isolated, on the
        # destination filesystem so the final os.replace is atomic.
        with tempfile.TemporaryDirectory(prefix=".azex-script-", dir=target.parent) as temporary:
            work = Path(temporary)
            staged_input = work / "input.bytes"
            staged_input.write_bytes(raw)
            decoded_dir = work / "decoded"
            decoded_dir.mkdir()
            result["stage"] = "bcdec"
            candidate = work / "candidate.lua"
            if not raw.startswith(LUAJIT_MAGIC):
                _run([_executable(bcdec_path), "--split", str(staged_input), str(decoded_dir)],
                     cwd=work, timeout=timeout)
                parts = sorted(decoded_dir.iterdir())
                if not parts or any(path.name != f"{index:06d}.lj" or path.is_symlink()
                                    or not path.is_file() for index, path in enumerate(parts)):
                    raise CommandError("bcdec51 did not create a complete ordered segment set")
                result["segments"] = len(parts)
                result["stage"] = "ljd"
                _write_split_lua(parts, candidate, timeout)
            else:
                _run([_executable(bcdec_path), str(staged_input), str(decoded_dir)], cwd=work, timeout=timeout)
                decoded_path = decoded_dir / "input.lj"
                decoded = _read_output(decoded_path, "bcdec51", LUAJIT_MAGIC)
                _check_luajit(decoded, "bcdec51 output")
                result["stage"] = "ljd"
                lua = _decompile_with_deadline(decoded, timeout)
                candidate.write_bytes(lua.encode("utf-8"))
            result["stage"] = "compile"
            checked = work / "checked.lj"
            _run([_executable(luajit_path), "-b", str(candidate), str(checked)], cwd=work, timeout=timeout)
            compiled = _read_output(checked, "luajit -b", LUAJIT_MAGIC)
            _check_luajit(compiled, "luajit -b output")
            result["output_sha256"] = hashlib.sha256(candidate.read_bytes()).hexdigest()
            result["stage"] = "publish"
            if target.is_symlink():
                raise ValueError("Output path became a symlink")
            os.replace(candidate, target)
        result.update(ok=True, status="success", stage="complete")
    except Exception as error:
        result.update(error=str(error) or repr(error), error_type=type(error).__name__)
    return result
