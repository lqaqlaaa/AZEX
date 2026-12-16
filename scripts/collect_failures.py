"""Collect bounded reproduction inputs and an index from the extraction report."""
from __future__ import annotations
import argparse
import json
import shutil
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", choices=["CN"])
    args = parser.parse_args()
    reports = Path(".work/reports")
    report_file = reports / (args.server + ".json")
    if not report_file.is_file():
        print("No extraction report available")
        return
    report = json.loads(report_file.read_text(encoding="utf-8"))
    diagnostic = Path(".work/diagnostics")
    diagnostic.mkdir(parents=True, exist_ok=True)
    index = []
    budget = 32 * 1024 * 1024
    for failure in report.get("failures", []):
        name = failure.get("file")
        asset = failure.get("asset")
        if not name or not asset or Path(name).is_absolute() or ".." in Path(name).parts:
            continue
        jobs = Path(".work") / args.server / "jobs"
        matches = [job / "input" / name for job in jobs.iterdir()
                   if (job / "input" / name).is_file()] if jobs.exists() else []
        entry = dict(failure)
        for source in matches:
            size = source.stat().st_size
            if size > budget:
                entry["sample_omitted"] = "diagnostic size budget"
                continue
            destination = diagnostic / args.server / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
            budget -= size
            entry["sample"] = str(destination.relative_to(diagnostic))
            break
        index.append(entry)
    (diagnostic / "failures.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Collected {len(index)} failure records for diagnosis")


if __name__ == "__main__":
    main()
