"""Content checks and per-bundle updates that preserve previous valid outputs."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path, PurePosixPath

SCHEMA = 1


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def safe_relative(name):
    if not isinstance(name, str):
        raise ValueError(f"Unsafe generated Lua path: {name!r}")
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or ".." in path.parts or "\\" in name
            or ":" in name or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or path.as_posix() != name or path.suffix != ".lua"):
        raise ValueError(f"Unsafe generated Lua path: {name!r}")
    return path


def output_path(output, name):
    """Refuse aliases and symlinks, including symlinked parent directories."""
    target = Path(output)
    if target.is_symlink():
        raise ValueError(f"Generated output directory is a symlink: {target}")
    for part in safe_relative(name).parts:
        target = target / part
        if target.is_symlink():
            raise ValueError(f"Generated output path is a symlink: {name}")
    return target


def atomic_write(path, data):
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"Refusing to overwrite a symlink: {path}")
    if path.is_file() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".azex-part")
    if temporary.is_symlink():
        raise ValueError(f"Temporary output is a symlink: {temporary}")
    try:
        temporary.write_bytes(data)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_state(path):
    path = Path(path)
    if not path.exists():
        return {"schema": SCHEMA, "assets": {}}
    state = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(state, dict) or state.get("schema") != SCHEMA
            or not isinstance(state.get("assets"), dict)):
        raise ValueError("Unsupported or corrupt extraction state; previous outputs were preserved")
    for asset in state["assets"].values():
        if not isinstance(asset, dict) or not isinstance(asset.get("files"), dict):
            raise ValueError("Corrupt bundle checkpoint; previous outputs were preserved")
        for name, entry in asset["files"].items():
            safe_relative(name)
            if not isinstance(entry, dict):
                raise ValueError("Corrupt file checkpoint; previous outputs were preserved")
    return state


def reusable(entry, source_hash, output_path, tool_hash):
    path = Path(output_path)
    return bool(isinstance(entry, dict) and source_hash and tool_hash
                and entry.get("input_sha256") == source_hash
                and entry.get("tool_sha256") == tool_hash and not path.is_symlink() and path.is_file()
                and sha256(path.read_bytes()) == entry.get("output_sha256"))


def save_state(path, state):
    data = json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8") + b"\n"
    atomic_write(path, data)


def apply_bundle(output, previous, incoming, complete, protected_names=()):
    """Apply verified successes; remove obsolete managed files on full success.

    Other current bundles may now own names formerly owned by this bundle.
    A missing data field describes an unchanged, hash-checked cached output.
    """
    output = Path(output)
    old_files = previous.get("files", {})
    new_files = {} if complete else dict(old_files)
    written, deleted = 0, 0
    # Validate names before making any changes, including stale file removals.
    targets = {name: output_path(output, name) for name in old_files.keys() | incoming.keys()}
    for name, record in incoming.items():
        metadata = {key: value for key, value in record.items() if key not in {"data", "data_path"}}
        target = targets[name]
        if "data" in record or "data_path" in record:
            data = record["data"] if "data" in record else Path(record["data_path"]).read_bytes()
            if not data or sha256(data) != metadata.get("output_sha256"):
                raise ValueError(f"Verified output changed before application: {name}")
            if not target.exists() or sha256(target.read_bytes()) != metadata["output_sha256"]:
                atomic_write(target, data)
                written += 1
        elif not target.is_file() or sha256(target.read_bytes()) != metadata.get("output_sha256"):
            raise ValueError(f"Cached output changed before application: {name}")
        new_files[name] = metadata
    if complete:
        for name in old_files.keys() - incoming.keys() - set(protected_names):
            target = targets[name]
            # Preserve manual edits rather than treating them as generated stale data.
            if target.is_file() and sha256(target.read_bytes()) == old_files[name].get("output_sha256"):
                target.unlink()
                deleted += 1
    return new_files, written, deleted
