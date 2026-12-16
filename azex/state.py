"""Content checks and per-bundle updates that preserve previous valid outputs."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path, PurePosixPath

SCHEMA = 1


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def safe_relative(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or "\\" in name or path.suffix != ".lua":
        raise ValueError(f"Unsafe generated Lua path: {name!r}")
    return path


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".azex-part")
    temporary.write_bytes(data)
    temporary.replace(path)


def load_state(path):
    path = Path(path)
    if not path.exists():
        return {"schema": SCHEMA, "assets": {}}
    state = json.loads(path.read_text(encoding="utf-8"))
    if state.get("schema") != SCHEMA or not isinstance(state.get("assets"), dict):
        raise ValueError("Unsupported or corrupt extraction state; previous outputs were preserved")
    return state


def reusable(entry, source_hash, output_path, tool_hash):
    path = Path(output_path)
    return bool(entry and entry.get("input_sha256") == source_hash
                and entry.get("tool_sha256") == tool_hash and path.is_file()
                and sha256(path.read_bytes()) == entry.get("output_sha256"))


def save_state(path, state):
    data = json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8") + b"\n"
    if not Path(path).exists() or Path(path).read_bytes() != data:
        atomic_write(path, data)


def apply_bundle(output, previous, incoming, complete):
    """Apply only verified successes; remove obsolete managed files only on full success.

    incoming maps relative names to metadata and an optional verified data field.
    A missing data field describes an unchanged cached output.
    """
    output = Path(output)
    old_files = previous.get("files", {})
    new_files = {} if complete else dict(old_files)
    written, deleted = 0, 0
    for name, record in incoming.items():
        relative = safe_relative(name)
        metadata = {key: value for key, value in record.items() if key not in {"data", "data_path"}}
        target = output.joinpath(*relative.parts)
        if "data" in record or "data_path" in record:
            data = record["data"] if "data" in record else Path(record["data_path"]).read_bytes()
            if sha256(data) != metadata.get("output_sha256"):
                raise ValueError(f"Verified output changed in memory: {name}")
            if not target.exists() or sha256(target.read_bytes()) != metadata["output_sha256"]:
                atomic_write(target, data)
                written += 1
        elif not target.is_file() or sha256(target.read_bytes()) != metadata.get("output_sha256"):
            raise ValueError(f"Cached output changed before application: {name}")
        new_files[name] = metadata
    if complete:
        for name in old_files.keys() - incoming.keys():
            target = output.joinpath(*safe_relative(name).parts)
            # Preserve manual edits rather than treating them as generated stale data.
            if target.is_file() and sha256(target.read_bytes()) == old_files[name].get("output_sha256"):
                target.unlink()
                deleted += 1
    return new_files, written, deleted
