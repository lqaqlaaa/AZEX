"""Commit only verified extraction outputs, preserving concurrent remote changes."""
import argparse
import hashlib
import json
import subprocess
from pathlib import Path, PurePosixPath


def git(*args, check=True, input=None):
    return subprocess.run(["git", *args], check=check, text=True, capture_output=True, input=input)


def _lua_path(server, name):
    path = PurePosixPath(name)
    if (not name or path.is_absolute() or path.as_posix() != name or ".." in path.parts
            or "\\" in name or ":" in name or path.suffix != ".lua"
            or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise ValueError(f"Unsafe generated Lua path in checkpoint: {name!r}")
    target = Path(server)
    if target.is_symlink():
        raise ValueError(f"Generated directory is a symlink: {target}")
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise ValueError(f"Generated output is a symlink: {target}")
    return target.as_posix()


def generated_paths(server, state, state_path):
    """Select verified files and managed removals; never stage an entire folder."""
    tracked = set(git("ls-files", "-z", "--", server, str(state_path),
                      f"versions/{server}.txt").stdout.split("\0")) - {""}
    selected = set()
    managed = set()
    for asset in state["assets"].values():
        for name, entry in asset["files"].items():
            name = _lua_path(server, name)
            managed.add(name)
            path = Path(name)
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == entry.get("output_sha256"):
                selected.add(name)
    # A failed file still named by the checkpoint is not a verified deletion.
    for name in tracked - managed:
        if name.startswith(server + "/") and name.endswith(".lua"):
            name = _lua_path(server, name[len(server) + 1:])
            if not Path(name).exists():
                selected.add(name)
    for path in (state_path, Path("versions") / f"{server}.txt"):
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError(f"Generated metadata is a symlink: {path}")
        if path.is_file() or str(path) in tracked:
            selected.add(str(path))
    return sorted(selected)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("server", choices=["CN", "EN", "JP", "KR", "TW"])
    parser.add_argument("branch")
    args = parser.parse_args(argv)
    state_path = Path(".azex") / (args.server + ".json")
    if not state_path.exists():
        print("No extraction checkpoint to commit")
        return 0
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if state.get("schema") != 1 or not isinstance(state.get("assets"), dict):
        raise ValueError("Unsupported or corrupt extraction checkpoint")
    git("check-ref-format", f"refs/heads/{args.branch}")
    paths = generated_paths(args.server, state, state_path)
    pathspec = "\0".join(paths) + "\0"
    git("--literal-pathspecs", "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul", input=pathspec)
    changed = set(git("diff", "--cached", "--name-only", "-z").stdout.split("\0"))
    if not changed.intersection(paths):
        print("No generated changes")
        return 0
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    version = state.get("attempt_version", "unknown")
    label = "complete" if state.get("complete") else "partial; see Actions report"
    # --only excludes all unrelated pre-staged changes. NUL-delimited stdin also
    # avoids the command-line limit on the first 47,208-script extraction.
    git("--literal-pathspecs", "commit", "--only", "--pathspec-from-file=-", "--pathspec-file-nul",
        "-m", f"update [{args.server}]: {version} ({label})", input=pathspec)
    for attempt in range(3):
        result = git("push", "origin", f"HEAD:refs/heads/{args.branch}", check=False)
        if result.returncode == 0:
            print("Extraction results committed and pushed")
            return 0
        if attempt == 2:
            raise RuntimeError("Push failed after three attempts; inspect branch rules or concurrent changes")
        git("fetch", "origin", f"refs/heads/{args.branch}")
        result = git("rebase", "FETCH_HEAD", check=False)
        if result.returncode:
            # Abort rather than leaving the checkout in a conflicted rebase or
            # choosing generated content over concurrent remote edits.
            git("rebase", "--abort", check=False)
            raise RuntimeError("Cannot rebase generated results onto concurrent changes; "
                               "the rebase was aborted. Rerun extraction from the updated branch")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
