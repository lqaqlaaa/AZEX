"""Incremental extraction orchestration and compatibility CLI."""
from __future__ import annotations
import argparse
import concurrent.futures
import importlib.metadata
import json
import os
import shutil
import sys
import time
import traceback
from pathlib import Path
from .cdn import download, script_assets, snapshot
from .state import apply_bundle, atomic_write, load_state, output_path, reusable, safe_relative, save_state, sha256


def tool_fingerprint(uabdec=None, bcdec=None, luajit=None):
    root = Path(__file__).resolve().parent.parent
    parts = []
    for folder in [root / "azex", root / "native"]:
        if folder.is_dir():
            for path in sorted(folder.rglob("*")):
                if path.is_file() and path.suffix in {".py", ".sh", ".c", ".cpp", ".hpp", ".h", ".json", ".patch"}:
                    parts.extend([path.relative_to(root).as_posix().encode(), sha256(path.read_bytes()).encode()])
    parts.append((root / "requirements.txt").read_bytes())
    parts.append(str(tuple(sys.version_info[:3])).encode())
    for dependency in ("azlassets", "UnityPy", "ljd"):
        try:
            version = importlib.metadata.version(dependency)
        except importlib.metadata.PackageNotFoundError:
            version = "missing"
        parts.extend([dependency.encode(), version.encode()])
    # Sources alone do not identify restored or externally supplied executables.
    # Hash bytes, not absolute paths, so relocation does not invalidate a cache.
    for label, executable in (("uabdec", uabdec), ("bcdec", bcdec), ("luajit", luajit)):
        if executable is not None:
            found = shutil.which(str(executable))
            path = Path(found or executable)
            digest = sha256(path.read_bytes()) if path.is_file() else "missing"
            parts.extend([label.encode(), digest.encode()])
    return sha256(b"\0".join(parts))


def _process(input_path, output_path, bcdec, luajit):
    from .extraction import process_script
    return process_script(input_path, output_path, bcdec, luajit_path=luajit)


def _record(record):
    # Extraction module returns a stable name and the original binary payload.
    if isinstance(record, dict):
        name = record.get("name", record.get("path"))
        data = record.get("data", record.get("raw"))
    else:
        name = record.name
        data = record.data
    if not isinstance(name, str) or not isinstance(data, bytes):
        raise TypeError("Bundle extractor returned an invalid TextAsset record")
    safe_relative(name)
    return name, data


def _collect_results(futures, pending, incoming, failures, asset, tool_hash, report):
    for future in futures:
        name, input_hash, source_path, target_path = pending.pop(future)
        try:
            result = future.result()
            if not isinstance(result, dict) or not result.get("ok", result.get("success", False)):
                raise RuntimeError(str(result.get("error", result)) if isinstance(result, dict) else str(result))
            data = target_path.read_bytes()
            if not data:
                raise ValueError("Decompiler produced an empty output")
            output_hash = sha256(data)
            if result.get("output_sha256", output_hash) != output_hash:
                raise ValueError("Decompiler output does not match its verified hash")
            if result.get("raw_sha256", input_hash) != input_hash:
                raise ValueError("Decompiler processed a different input")
            incoming[name] = {"input_sha256": input_hash, "output_sha256": output_hash,
                              "tool_sha256": tool_hash, "data_path": str(target_path)}
            report["success"] += 1
            source_path.unlink(missing_ok=True)
        except Exception as error:
            failures.append({"asset": asset.path, "file": name, "error": str(error)[:4000]})
        count = report["success"] + len(report["failures"]) + len(failures)
        if count and count % 100 == 0:
            print(f"[{report['server']}] processed {count}, cached {report['cached']}, "
                  f"errors {len(report['failures']) + len(failures)}", flush=True)


def run(args):
    from .extraction import extract_bundle
    started = time.monotonic()
    output = Path(args.output).resolve()
    cache = Path(args.cache).resolve()
    work = Path(args.work).resolve() / args.server
    work.mkdir(parents=True, exist_ok=True)
    reports = Path(args.work).resolve() / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    state_path = output / ".azex" / f"{args.server}.json"
    state = None
    report = {"server": args.server, "mode": "smoke" if args.limit else "update", "success": 0,
              "cached": 0, "written": 0, "deleted": 0, "failures": [], "bundles": [], "complete": False}
    try:
        state = load_state(state_path)
        # Checkpoints during an attempt must never inherit the last run's success.
        # Delay writing until a checkpoint or failure, keeping replays untouched.
        state["server"] = args.server
        state["complete"] = False
        current = snapshot(args.server)
        report["version"] = current["version"]
        state["attempt_version"] = current["version"]
        selected = script_assets(current["assets"])
        if not selected:
            raise ValueError("No script resources selected")
        active_assets = {asset.path for asset in selected}
        if args.limit:
            selected = selected[:1] + sorted(selected[1:], key=lambda asset: asset.size)[:2]
        tool_hash = tool_fingerprint(args.uabdec, args.bcdec, args.luajit)
        output_server = output / args.server
        if output_server.is_symlink():
            raise ValueError("Generated server directory must not be a symlink")
        output_server.mkdir(parents=True, exist_ok=True)
        seen_names = {}
        full_success = True
        with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as pool:
            for asset in selected:
                previous = state["assets"].get(asset.path, {})
                old_files = previous.get("files", {})
                failures = []
                incoming = {}
                try:
                    if (previous.get("md5") == asset.md5 and previous.get("size") == asset.size
                            and previous.get("complete") and previous.get("tool_sha256") == tool_hash
                            and old_files and all(reusable(entry, entry.get("input_sha256"),
                                                           output_path(output_server, name), tool_hash)
                                                  for name, entry in old_files.items())):
                        for name in old_files:
                            if name in seen_names and seen_names[name] != asset.path:
                                raise ValueError(f"Script path collision between bundles: {name}")
                        seen_names.update(dict.fromkeys(old_files, asset.path))
                        report["cached"] += len(old_files)
                        report["bundles"].append({"asset": asset.path, "cached": len(old_files), "complete": True})
                        print(f"[{args.server}] unchanged {asset.path}: {len(old_files)} files", flush=True)
                        continue
                    source = download(asset, current["cdn"], cache / "resources")
                    if asset.path.lower().startswith("sharecfgdata"):
                        records = [_record({"name": asset.path.lower() + ".lua", "data": source.read_bytes()})]
                    else:
                        records = [_record(record) for record in extract_bundle(source, args.uabdec, work / asset.md5)]
                    if not records:
                        raise ValueError("Bundle has no exportable TextAsset scripts")
                    records.sort(key=lambda item: item[0])
                    total_records = len(records)
                    names_in_bundle = set()
                    # Validate all names before submitting work or publishing outputs.
                    for name, _ in records:
                        if name in names_in_bundle:
                            raise ValueError(f"Duplicate script path within bundle: {name}")
                        if name in seen_names and seen_names[name] != asset.path:
                            raise ValueError(f"Script path collision between bundles: {name}")
                        output_path(output_server, name)
                        names_in_bundle.add(name)
                    if args.limit:
                        records = records[:args.limit]
                    processed_records = len(records)
                    seen_names.update(dict.fromkeys((name for name, _ in records), asset.path))
                    pending = {}
                    job_root = work / "jobs" / asset.md5
                    for index in range(processed_records):
                        name, raw = records[index]
                        records[index] = None  # Release large raw payloads as the bounded queue advances.
                        input_hash = sha256(raw)
                        old = old_files.get(name)
                        if reusable(old, input_hash, output_path(output_server, name), tool_hash):
                            incoming[name] = dict(old)
                            report["cached"] += 1
                            continue
                        source_path = job_root / "input" / name
                        target_path = job_root / "output" / name
                        source_path.parent.mkdir(parents=True, exist_ok=True)
                        target_path.parent.mkdir(parents=True, exist_ok=True)
                        source_path.write_bytes(raw)
                        target_path.unlink(missing_ok=True)
                        future = pool.submit(_process, str(source_path), str(target_path), args.bcdec, args.luajit)
                        pending[future] = (name, input_hash, source_path, target_path)
                        if len(pending) >= args.workers * 2:
                            done, _ = concurrent.futures.wait(pending, return_when=concurrent.futures.FIRST_COMPLETED)
                            _collect_results(done, pending, incoming, failures, asset, tool_hash, report)
                    records.clear()
                    raw = None
                    _collect_results(concurrent.futures.as_completed(pending), pending, incoming, failures, asset, tool_hash, report)
                    complete_bundle = not args.limit and not failures and processed_records == total_records
                    protected = {name for name, owner in seen_names.items() if owner != asset.path}
                    files, written, deleted = apply_bundle(output_server, previous, incoming, complete_bundle, protected)
                    report["written"] += written
                    report["deleted"] += deleted
                    state["assets"][asset.path] = {"md5": asset.md5, "size": asset.size, "tool_sha256": tool_hash,
                                                  "complete": complete_bundle, "files": files, "failures": failures}
                    report["bundles"].append({"asset": asset.path, "scripts": total_records,
                                               "processed": processed_records, "complete": complete_bundle})
                    full_success = full_success and complete_bundle
                    if failures:
                        shutil.rmtree(job_root / "output", ignore_errors=True)
                    else:
                        shutil.rmtree(job_root, ignore_errors=True)
                except Exception as error:
                    failures.append({"asset": asset.path, "error": str(error)[:4000]})
                    state["assets"][asset.path] = dict(previous, complete=False, failures=failures, files=old_files)
                    full_success = False
                report["failures"].extend(failures)
                save_state(state_path, state)
                print(f"[{args.server}] {asset.path}: {len(incoming)} verified, {len(failures)} failures", flush=True)
        if full_success and not args.limit and not report["failures"]:
            # Only a complete manifest pass authorizes deletion of removed resources.
            protected = set(seen_names)
            for name in sorted(state["assets"].keys() - active_assets):
                _, written, deleted = apply_bundle(output_server, state["assets"][name], {}, True, protected)
                report["written"] += written
                report["deleted"] += deleted
                del state["assets"][name]
            report["complete"] = True
        state["complete"] = report["complete"]
        if report["complete"]:
            state["version"] = current["version"]
            atomic_write(output / "versions" / f"{args.server}.txt", (current["version"] + "\n").encode())
        save_state(state_path, state)
    except Exception as error:
        report["complete"] = False
        report["failures"].append({"error": str(error)[:4000], "traceback": traceback.format_exc()[-12000:]})
        if state is not None:
            state["complete"] = False
            try:
                save_state(state_path, state)
            except Exception as checkpoint_error:
                report["failures"].append({"error": f"Cannot save incomplete checkpoint: {checkpoint_error}"[:4000]})
    report["duration_seconds"] = round(time.monotonic() - started, 2)
    (reports / f"{args.server}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {key: value for key, value in report.items() if key not in {"bundles", "failures"}}
    summary["failure_count"] = len(report["failures"])
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(f"\n### {args.server} / {report.get('version', 'unknown')}\n\n")
            stream.write(f"Mode: {report['mode']}; complete: {report['complete']}. "
                         f"Generated {report['success']}, cached {report['cached']}, failures {len(report['failures'])}.\n")
    return 2 if report["failures"] else 0


def main():
    parser = argparse.ArgumentParser(description="Independent Azur Lane Lua extraction")
    subparsers = parser.add_subparsers(dest="command", required=True)
    lua = subparsers.add_parser("lua", help="Fetch, decode and export current game scripts")
    lua.add_argument("server", choices=["CN", "EN", "JP", "KR", "TW"])
    lua.add_argument("--output", default=".", help="Root containing CN/EN/etc and versions")
    lua.add_argument("--cache", default="cache")
    lua.add_argument("--work", default=".work")
    lua.add_argument("--uabdec", default="build/tools/uabdec")
    lua.add_argument("--bcdec", default="build/tools/bcdec")
    lua.add_argument("--luajit", default="luajit")
    lua.add_argument("--workers", type=int, default=2)
    lua.add_argument("--limit", type=int, default=0, help="Smoke test: limit scripts per bundle and inspect at most three bundles")
    args = parser.parse_args()
    if args.workers < 1 or args.workers > 8 or args.limit < 0:
        parser.error("workers must be between 1 and 8; limit must be non-negative")
    args.uabdec = str(Path(args.uabdec).resolve())
    args.bcdec = str(Path(args.bcdec).resolve())
    return run(args)
