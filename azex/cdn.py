"""Read current game versions and content-addressed assets without game login.

The handshake and manifest format follow nobbyfix/AzurLane-AssetDownloader (MIT).
"""
from __future__ import annotations
import hashlib
import json
import socket
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

USER_AGENT = "AZEX community Lua extractor/0.1 (GitHub Actions)"

@dataclass(frozen=True)
class Asset:
    path: str
    size: int
    md5: str


def _receive(connection, size):
    pieces = []
    while size:
        data = connection.recv(size)
        if not data:
            raise ConnectionError("Version gateway closed before sending the complete response")
        pieces.append(data)
        size -= len(data)
    return b"".join(pieces)


def server_config(server):
    configs = json.loads(Path(__file__).with_name("servers.json").read_text())
    return configs[server]


def fetch(url, *, timeout=60):
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def versions(server):
    from azlassets import protobuf as pb
    config = server_config(server)
    last_error = None
    for attempt in range(3):
        try:
            with socket.create_connection((config["gateip"], config["gateport"]), timeout=30) as connection:
                connection.settimeout(30)
                command = pb.BasicCommand(10800, 0)
                command.pb.state = 21
                command.pb.platform = "0"
                connection.sendall(pb.serialize_pb(command))
                size, command_id, index = pb.deserialize_header(_receive(connection, 7))
                if size < 0 or size > 65528 or command_id != 10801:
                    raise ValueError(f"Unexpected version response: command={command_id}, size={size}")
                result = pb.deserialize_pb(command_id, index, _receive(connection, size))
                if result is None:
                    raise ValueError("Could not decode the version response")
                found = list(result.pb.version)
                if not any(v.lower().startswith(("$azhash$", "$azl$")) for v in found):
                    raise ValueError(f"Response does not contain an azhash resource version: {found!r}")
                return found
        except Exception as error:
            last_error = error
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"Cannot read {server} resource versions: {last_error}")


def parse_manifest(text):
    result = []
    seen = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        name, size, digest = line.strip().split(",")
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name or not name or name in seen:
            raise ValueError(f"Unsafe or duplicate asset path: {name!r}")
        size = int(size)
        if size < 0 or len(digest) != 32 or any(c not in "0123456789abcdefABCDEF" for c in digest):
            raise ValueError(f"Invalid asset metadata: {name!r}")
        seen.add(name)
        result.append(Asset(name, size, digest.lower()))
    if not result:
        raise ValueError("The server manifest is empty")
    return result


def snapshot(server):
    all_versions = versions(server)
    raw_version = next(v for v in all_versions if v.lower().startswith(("$azhash$", "$azl$")))
    resource_version = ".".join(raw_version.split("$")[2:-1])
    base = server_config(server)["cdnurl"].rstrip("/") + "/android/"
    data = fetch(base + "hash/" + urllib.parse.quote(raw_version, safe="$"))
    assets = parse_manifest(data.decode("utf-8-sig"))
    return {"server": server, "version": resource_version, "raw_version": raw_version,
            "versions": all_versions, "cdn": base, "assets": [asdict(asset) for asset in assets]}


def script_assets(rows):
    assets = [Asset(**row) if isinstance(row, dict) else row for row in rows]
    by_name = {asset.path.lower(): asset for asset in assets}
    primary = next((by_name[name] for name in ("scripts32", "scripts", "scripts64") if name in by_name), None)
    if primary is None:
        raise ValueError("The manifest has no scripts32/scripts/scripts64 bundle")
    sharecfg = [asset for asset in assets if asset.path.lower().split("/")[0].startswith("sharecfgdata")]
    return [primary] + sorted(sharecfg, key=lambda a: a.path)


def download(asset, base, cache):
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / asset.md5
    if target.is_file():
        data = target.read_bytes()
        if len(data) == asset.size and hashlib.md5(data).hexdigest() == asset.md5:
            return target
    data = fetch(base + "resource/" + asset.md5, timeout=120)
    if len(data) != asset.size or hashlib.md5(data).hexdigest() != asset.md5:
        raise ValueError(f"Size/MD5 verification failed for {asset.path}")
    temporary = target.with_suffix(".part")
    temporary.write_bytes(data)
    temporary.replace(target)
    return target
