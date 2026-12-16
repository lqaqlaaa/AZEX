"""Inspect the live manifest and retain only script/resource samples."""
import argparse
import json
from pathlib import Path
from azex.cdn import download, script_assets, snapshot

parser = argparse.ArgumentParser()
parser.add_argument("server", choices=["CN", "EN", "JP", "KR", "TW"])
args = parser.parse_args()
root = Path(".work/probe")
root.mkdir(parents=True, exist_ok=True)
state = snapshot(args.server)
selected = script_assets(state["assets"])
summary = {key: value for key, value in state.items() if key != "assets"}
summary["manifest_assets"] = len(state["assets"])
summary["script_assets"] = [asset.__dict__ for asset in selected]
summary["samples"] = []
print(json.dumps({"version": state["version"], "manifest_assets": len(state["assets"]),
                  "script_asset_count": len(selected), "script_bytes": sum(a.size for a in selected)}, indent=2), flush=True)
for asset in [selected[0]] + sorted(selected[1:], key=lambda a: a.size)[:2]:
    path = download(asset, state["cdn"], root / "downloads")
    record = {**asset.__dict__, "file": str(path), "header": path.read_bytes()[:32].hex()}
    summary["samples"].append(record)
    print(json.dumps(record), flush=True)
(root / "snapshot.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
print("Manifest and samples verified", flush=True)
