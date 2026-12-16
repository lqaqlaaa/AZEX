#!/usr/bin/env python3
"""Build the pinned AZ 5.1 decoder and original outer-envelope decoder on x86 Linux."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shlex
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
LOCK = json.loads((ROOT / 'sources.lock.json').read_text())
FLAGS = ['-m32', '-march=i686', '-msse4.1', '-O2', '-fno-strict-aliasing',
         '-fwrapv', '-fsigned-char', '-D_FILE_OFFSET_BITS=64']

def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def run(args, **kwargs):
    print('+ ' + shlex.join(map(str, args)), flush=True)
    return subprocess.run(list(map(str, args)), check=True, **kwargs)

def archive_for(key, cache, offline=False):
    record = LOCK[key]
    commit = record['commit']
    if len(commit) != 40 or any(c not in '0123456789abcdef' for c in commit):
        raise RuntimeError('source lock must name a full commit SHA')
    expected_url = f"https://codeload.github.com/{record['repository']}/tar.gz/{commit}"
    if record['archive_url'] != expected_url:
        raise RuntimeError('source archive URL does not match repository/commit')
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f'{key}-{commit}.tar.gz'
    if path.is_file() and sha256(path) == record['archive_sha256']:
        return path
    if offline:
        raise RuntimeError(f'missing or mismatched cached archive: {path}')
    for attempt in range(3):
        temporary = path.with_suffix('.download')
        try:
            request = Request(expected_url, headers={'User-Agent': 'AZEX-public-decoder-build'})
            with urlopen(request, timeout=60) as response, temporary.open('wb') as out:
                shutil.copyfileobj(response, out)
            if sha256(temporary) != record['archive_sha256']:
                raise RuntimeError(f'archive SHA-256 mismatch for {key}')
            temporary.replace(path)
            return path
        except Exception:
            temporary.unlink(missing_ok=True)
            if attempt == 2:
                raise
            time.sleep(attempt + 1)
    raise AssertionError('unreachable')

def extract(archive, destination):
    destination.mkdir()
    with tarfile.open(archive, 'r:gz') as source:
        for member in source.getmembers():
            parts = PurePosixPath(member.name).parts
            if len(parts) < 2:
                continue
            if member.name.startswith('/') or '..' in parts:
                raise RuntimeError('unsafe source archive member')
            target = destination.joinpath(*parts[1:])
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as content:
                    data = content.read()
                # Normalize line endings for deterministic, zero-fuzz patching only.
                target.write_bytes(data.replace(b'\r\n', b'\n'))
                target.chmod(member.mode & 0o777)
            else:
                raise RuntimeError('source archives may contain only files/directories')

def prepare(work, cache, offline=False):
    for key in ('bc51', 'uab'):
        destination = work / key
        extract(archive_for(key, cache, offline), destination)
        run(['patch', '--batch', '--fuzz=0', '-p1', '-i', ROOT / 'patches' / f'{key}-linux.patch'],
            cwd=destination)
    for name in ('compat.h', 'azex_layout.h'):
        shutil.copyfile(ROOT / 'port' / name, work / 'bc51' / 'src' / name)
    include = work / 'include'
    include.mkdir()
    (include / 'decoder_version.h').write_text(
        f'#define AZEX_BC_COMMIT "{LOCK["bc51"]["commit"]}"\n'
        f'#define AZEX_UAB_COMMIT "{LOCK["uab"]["commit"]}"\n')

def elf32(path):
    data = path.read_bytes()[:20]
    if len(data) < 20 or data[:6] != b'\x7fELF\x01\x01' or struct.unpack_from('<H', data, 18)[0] != 3:
        raise RuntimeError(f'not a little-endian ELF32 i386 executable: {path}')

def install_notices(output, work):
    destination = output / 'share' / 'licenses'
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / 'THIRD_PARTY_NOTICES.md', destination / 'THIRD_PARTY_NOTICES.md')
    for key, names in {
        'bc51': ['README.md', 'src/luajit.h', 'src/defs.h', 'dynasm/dynasm.lua'],
        'uab': ['README.md', 'defs.h'],
    }.items():
        directory = destination / key
        directory.mkdir(exist_ok=True)
        for name in names:
            # Copies retain the original copyright/license text from pinned sources.
            shutil.copyfile(work / key / name, directory / name.replace('/', '_'))
    shutil.copyfile(ROOT / 'sources.lock.json', output / 'decoder-sources.json')

def build(args):
    for command in ('patch', 'make'):
        if not shutil.which(command):
            raise RuntimeError(f'{command} is required; see README.md for Ubuntu dependencies')
    args.build_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='azex-decoders-', dir=args.build_dir))
    prepare(work, args.cache_dir, args.offline)
    print(f'Prepared sources: {work}', flush=True)
    if args.prepare_only:
        return work
    if platform.system() != 'Linux' or platform.machine().lower() not in (
            'x86_64', 'amd64', 'i386', 'i486', 'i586', 'i686'):
        raise RuntimeError('runtime build requires x86 Linux with working gcc/g++ -m32; '
                           'sources were prepared, but this ARM host cannot validate x86 runtime')
    cc = shlex.split(args.cc)
    cxx = shlex.split(args.cxx)
    probe = work / 'probe.cpp'
    probe.write_text('#include <cstddef>\nint main(){static_assert(sizeof(void*)==4);return 0;}\n')
    run([*cxx, *FLAGS, '-std=c++17', probe, '-o', work / 'probe'])
    run([work / 'probe'])
    # GCC multilib is also used for buildvm/minilua so generated offsets are ILP32.
    make_args = ['make', '-C', work / 'bc51' / 'src', f'-j{args.jobs}',
                 f'CC={shlex.join([*cc, "-m32"])}',
                 f'HOST_CC={shlex.join([*cc, "-m32"])}', 'BUILDMODE=static',
                 'XCFLAGS=-msse4.1 -fno-strict-aliasing -fwrapv -fsigned-char',
                 'TARGET_SYS=Linux']
    run([*make_args, 'clean'])
    run([*make_args, 'libluajit.a'])
    output = args.output_dir
    output.mkdir(parents=True, exist_ok=True)
    common = [*cxx, *FLAGS, '-std=gnu++17', '-Wall', '-Wextra',
              '-I', ROOT / 'port', '-I', work / 'include']
    run([*common, '-I', work / 'bc51' / 'src', ROOT / 'port' / 'bcdec.cpp',
         work / 'bc51' / 'src' / 'libluajit.a', '-ldl', '-lm', '-latomic',
         '-o', work / 'bcdec'])
    run([*common, '-I', work / 'uab', ROOT / 'port' / 'uabdec.cpp',
         work / 'uab' / 'AssetDecoder.cpp', '-o', work / 'uabdec'])
    for name in ('bcdec', 'uabdec'):
        elf32(work / name)
        run([work / name, '--version'])
        shutil.copy2(work / name, output / name)
    install_notices(output, work)
    run([sys.executable, ROOT / 'verify_decoders.py', '--bin-dir', output])
    inputs = [ROOT / 'sources.lock.json', ROOT / 'build_decoders.py',
              ROOT / 'verify_decoders.py', ROOT / 'build_decoders.sh',
              *sorted((ROOT / 'patches').glob('*.patch')), *sorted((ROOT / 'port').glob('*'))]
    manifest = {
        'target': 'linux-i386', 'bc_format': 'AZ5.1',
        'sources': LOCK, 'smoke_tests': 'passed',
        'cc': subprocess.check_output([*cc, '--version'], text=True).splitlines()[0],
        'cxx': subprocess.check_output([*cxx, '--version'], text=True).splitlines()[0],
        'port_files': {str(p.relative_to(ROOT)): sha256(p) for p in inputs if p.is_file()},
        'binaries': {name: sha256(output / name) for name in ('bcdec', 'uabdec')},
    }
    (output / 'build-info.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(f'Decoders and notices installed: {output}', flush=True)
    return work

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, default=Path(tempfile.gettempdir()) / 'azex-decoders')
    parser.add_argument('--build-dir', type=Path, default=Path(tempfile.gettempdir()) / 'azex-decoder-build')
    parser.add_argument('--cache-dir', type=Path, default=ROOT / 'cache')
    parser.add_argument('--jobs', type=int, default=min(4, os.cpu_count() or 2))
    parser.add_argument('--cc', default=os.environ.get('CC', 'gcc'))
    parser.add_argument('--cxx', default=os.environ.get('CXX', 'g++'))
    parser.add_argument('--offline', action='store_true')
    parser.add_argument('--prepare-only', action='store_true', help='download, verify and patch sources on any CPU')
    args = parser.parse_args()
    if args.jobs <= 0:
        parser.error('--jobs must be positive')
    for key in ('output_dir', 'build_dir', 'cache_dir'):
        setattr(args, key, getattr(args, key).resolve())
    try:
        build(args)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, tarfile.TarError) as error:
        print(f'build_decoders: {error}', file=sys.stderr)
        return 1
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
