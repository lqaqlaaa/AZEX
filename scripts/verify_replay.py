"""Require an unchanged real extraction replay before publishing a full update."""
from __future__ import annotations
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def generated_files(server):
    paths = list(Path(server).rglob("*.lua"))
    paths += [Path(".azex") / (server + ".json"), Path("versions") / (server + ".txt")]
    return {path.as_posix(): digest(path) for path in paths if path.is_file()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", choices=["CN"])
    args = parser.parse_args()
    report_path = Path(".work/reports") / (args.server + ".json")
    first = json.loads(report_path.read_text(encoding="utf-8"))
    if not first.get("complete") or first.get("failures"):
        raise RuntimeError("A complete successful extraction is required before replay")
    shutil.copyfile(report_path, report_path.with_name(args.server + "-first.json"))
    before = generated_files(args.server)
    subprocess.run([sys.executable, "-m", "azex", "lua", args.server], check=True)
    replay = json.loads(report_path.read_text(encoding="utf-8"))
    shutil.copyfile(report_path, report_path.with_name(args.server + "-replay.json"))
    if replay.get("version") != first.get("version"):
        raise RuntimeError("CDN version changed during replay; rerun against the new version")
    if (not replay.get("complete") or replay.get("failures") or replay.get("success")
            or replay.get("written") or replay.get("deleted") or not replay.get("cached")):
        raise RuntimeError("Unchanged replay did not exclusively reuse verified outputs")
    if before != generated_files(args.server):
        raise RuntimeError("Unchanged replay modified generated files or extraction state")
    print(f"PASS unchanged {args.server} replay: {replay['cached']} verified files, zero writes")


if __name__ == "__main__":
    main()
