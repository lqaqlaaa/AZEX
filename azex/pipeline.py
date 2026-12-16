"""Incremental extraction orchestration and compatibility CLI."""
from __future__ import annotations
import argparse
import concurrent.futures
import json
import os
import time
import traceback
from pathlib import Path
from .cdn import Asset, download, script_assets, snapshot
from .state import apply_bundle, atomic_write, load_state, reusable, safe_relative, save_state, sha256


def tool_fingerprint():
    root = Path(__file__).resolve().parent.parent
    parts = []
    for folder in [root / "azex", root / "native"]:
        if folder.is_dir():
            for path in sorted(folder.rglob("*")):
                if path.is_file() and path.suffix in {".py", ".sh", ".cpp", ".hpp", ".h", ".json", ".patch"}:
                    parts.extend([path.relative_to(root).as_posix().encode(), path.read_bytes()])
    parts.append((root / "requirements.txt").read_bytes())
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


def run(args):
    from .extraction import extract_bundle
    started = time.monotonic()
    output = Path(args.output).resolve()
    cache = Path(args.cache).resolve()
    work = Path(args.work).resolve() / args.server
    work.mkdir(parents=True, exist_ok=True)
    reports = Path(args.work).resolve() / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    report = {"server": args.server, "mode": "smoke" if args.limit else "update", "success": 0,
              "cached": 0, "written": 0, "deleted": 0, "failures": [], "bundles": [], "complete": False}
    try:
        current = snapshot(args.server)
        report["version"] = current["version"]
        selected = script_assets(current["assets"])
        if args.limit:
            selected = selected[:1] + sorted(selected[1:], key=lambda asset: asset.size)[:2]
        state_path = output / ".azex" / f"{args.server}.json"
        state = load_state(state_path)
        tool_hash = tool_fingerprint()
        output_server = output / args.server
        output_server.mkdir(parents=True, exist_ok=True)
        seen_names = {}
        full_success = True
        with concurrent.futures.ProcessPoolExecutor(max_workers=args.workers) as pool:
            for asset in selected:
                previous = state["assets"].get(asset.path, {})
                old_files = previous.get("files", {})
                if (previous.get("md5") == asset.md5 and previous.get("complete")
                        and previous.get("tool_sha256") == tool_hash
                        and all(reusable(entry, entry.get("input_sha256"), output_server / name, tool_hash)
                                for name, entry in old_files.items()) and old_files):
                    report["cached"] += len(old_files)
                    for name in old_files:
                        seen_names[name] = asset.path
                    report["bundles"].append({"asset": asset.path, "cached": len(old_files), "complete": True})
                    print(f"[{args.server}] unchanged {asset.path}: {len(old_files)} files", flush=True)
                    continue
                failures = []
                incoming = {}
                try:
                    source = download(asset, current["cdn"], cache / "resources")
                    if asset.path.lower().startswith("sharecfgdata"):
                        records = [(asset.path.lower() + ".lua", source.read_bytes())]
                    else:
                        records = [_record(record) for record in extract_bundle(source, args.uabdec, work / asset.md5)]
                    if not records:
                        raise ValueError("Bundle has no exportable TextAsset scripts")
                    records.sort(key=lambda item: item[0])
                    total_records = len(records)
                    if args.limit:
                        records = records[:args.limit]
                    processed_records = len(records)
                    pending = {}
                    names_in_bundle = set()
                    for name, raw in records:
                        if name in names_in_bundle:
                            raise ValueError(f"Duplicate script path within bundle: {name}")
                        names_in_bundle.add(name)
                        if name in seen_names and seen_names[name] != asset.path:
                            raise ValueError(f"Script path collision between bundles: {name}")
                        seen_names[name] = asset.path
                        input_hash = sha256(raw)
                        old = old_files.get(name)
                        if reusable(old, input_hash, output_server / name, tool_hash):
                            incoming[name] = dict(old)
                            report["cached"] += 1
                            continue
                        job_root = work / "jobs" / asset.md5
                        source_path = job_root / "input" / name
                        target_path = job_root / "output" / name
                        source_path.parent.mkdir(parents=True, exist_ok=True)
                        target_path.parent.mkdir(parents=True, exist_ok=True)
                        source_path.write_bytes(raw)
                        future = pool.submit(_process, str(source_path), str(target_path), args.bcdec, args.luajit)
                        pending[future] = (name, input_hash, target_path)
                    records.clear()
                    raw = None
                    for future in concurrent.futures.as_completed(pending):
                        name, input_hash, target_path = pending[future]
                        try:
                            result = future.result()
                            if not isinstance(result, dict) or not result.get("ok", result.get("success", False)):
                                raise RuntimeError(str(result.get("error", result)) if isinstance(result, dict) else str(result))
                            data = target_path.read_bytes()
                            if not data:
                                raise ValueError("Decompiler produced an empty output")
                            incoming[name] = {"input_sha256": input_hash, "output_sha256": sha256(data),
                                              "tool_sha256": tool_hash, "data_path": str(target_path)}
                            report["success"] += 1
                        except Exception as error:
                            failures.append({"asset": asset.path, "file": name, "error": str(error)[:4000]})
                        count = report["success"] + len(failures)
                        if count and count % 100 == 0:
                            print(f"[{args.server}] processed {count}, cached {report['cached']}, errors {len(failures)}", flush=True)
                    complete_bundle = not failures and processed_records == total_records
                    files, written, deleted = apply_bundle(output_server, previous, incoming, complete_bundle)
                    report["written"] += written
                    report["deleted"] += deleted
                    state["assets"][asset.path] = {"md5": asset.md5, "size": asset.size, "tool_sha256": tool_hash,
                                                  "complete": complete_bundle, "files": files, "failures": failures}
                    report["bundles"].append({"asset": asset.path, "scripts": total_records,
                                               "processed": processed_records, "complete": complete_bundle})
                    full_success = full_success and complete_bundle
                except Exception as error:
                    failures.append({"asset": asset.path, "error": str(error)[:4000]})
                    full_success = False
                report["failures"].extend(failures)
                save_state(state_path, state)
                print(f"[{args.server}] {asset.path}: {len(incoming)} verified, {len(failures)} failures", flush=True)
        report["complete"] = bool(full_success and not args.limit and not report["failures"])
        state["server"] = args.server
        state["attempt_version"] = current["version"]
        state["complete"] = report["complete"]
        if report["complete"]:
            state["version"] = current["version"]
            atomic_write(output / "versions" / f"{args.server}.txt", (current["version"] + "\n").encode())
        save_state(state_path, state)
    except Exception as error:
        report["failures"].append({"error": str(error)[:4000], "traceback": traceback.format_exc()[-12000:]})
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
