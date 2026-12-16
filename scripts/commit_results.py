"""Commit only extraction outputs, preserving concurrent remote changes."""
import argparse
import json
import subprocess
from pathlib import Path

def git(*args, check=True):
    return subprocess.run(["git", *args], check=check, text=True, capture_output=True)

parser = argparse.ArgumentParser()
parser.add_argument("server", choices=["CN", "EN", "JP", "KR", "TW"])
parser.add_argument("branch")
args = parser.parse_args()
state_path = Path(".azex") / (args.server + ".json")
if not state_path.exists():
    print("No extraction checkpoint to commit")
    raise SystemExit(0)
state = json.loads(state_path.read_text())
for path in [Path(args.server), state_path, Path("versions") / (args.server + ".txt")]:
    if path.exists():
        git("add", "-A", "--", str(path))
if git("diff", "--cached", "--quiet", check=False).returncode == 0:
    print("No generated changes")
    raise SystemExit(0)
git("config", "user.name", "github-actions[bot]")
git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
version = state.get("attempt_version", "unknown")
label = "complete" if state.get("complete") else "partial; see Actions report"
git("commit", "-m", f"update [{args.server}]: {version} ({label})")
for attempt in range(3):
    result = git("push", "origin", f"HEAD:{args.branch}", check=False)
    if result.returncode == 0:
        print("Extraction results committed and pushed")
        break
    if attempt == 2:
        raise RuntimeError("Push failed after three attempts; inspect branch rules or concurrent changes")
    git("fetch", "origin", args.branch)
    git("rebase", f"origin/{args.branch}")
