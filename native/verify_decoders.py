#!/usr/bin/env python3
"""Smoke-test decoder exits, a genuine AZ 5.1 known vector, and optional real samples."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import shlex
import struct
import subprocess
import tempfile

OP_MAP = [12,13,14,15,16,17,39,40,41,42,43,44,77,78,79,80,81,82,83,84,85,86,87,88,
          0,1,2,3,4,5,6,7,8,9,10,11,65,66,67,68,69,70,71,72,18,19,20,21,73,74,75,76,
          22,23,24,25,26,27,28,29,30,31,32,33,34,35,36,37,38,45,46,47,48,49,50,51,52,
          53,54,55,56,57,58,59,64,60,61,62,63,96,89,90,91,92,93,94,95]

def uleb(value):
    out = bytearray()
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)

def vector():
    # return 42: KSHORT r0,42; RET1 r0,2. The second instruction exercises index XOR.
    instructions = [bytes([41, 0, 42, 0]), bytes([76, 0, 2, 0])]
    plain = bytes([0, 0, 1, 0, 0, 0, 2]) + b''.join(instructions)
    encrypted = bytearray([1, 1, 0, 0, 0, 0, 2])
    for index, instruction in enumerate(instructions):
        op, a, c, b = instruction
        encrypted.extend([OP_MAP.index(op), a ^ 255, c, b ^ index])
    raw = uleb(len(encrypted)) + encrypted + b'\0'
    expected = b'\x1bLJ\x02\x02' + uleb(len(plain)) + plain + b'\0'
    return raw, expected

def unity_vector():
    body = b'\0' * 64
    start = b'UnityFS\0' + struct.pack('>I', 6) + b'5.x.x\0' + b'2017.4.37f1\0'
    total = len(start) + 20 + len(body)
    return start + struct.pack('>QIII', total, 16, 16, 0) + body

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bin-dir', type=Path, required=True)
    parser.add_argument('--runner', default='', help='optional emulator command, e.g. qemu-i386 -L /sysroot')
    parser.add_argument('--sample-bc', type=Path, action='append', default=[])
    parser.add_argument('--sample-uab', type=Path, action='append', default=[])
    args = parser.parse_args()
    prefix = shlex.split(args.runner)
    tools = {name: args.bin_dir.resolve() / name for name in ('bcdec', 'uabdec')}
    def run(name, arguments, code=0):
        command = [*prefix, str(tools[name]), *map(str, arguments)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=120)
        if result.returncode != code:
            raise AssertionError(f'{shlex.join(command)}: exit {result.returncode}, expected {code}\n'
                                 f'{result.stdout}\n{result.stderr}')
        return result
    for name in tools:
        version = run(name, ['--version']).stdout.strip()
        assert ('AZ5.1' if name == 'bcdec' else 'outer5.0/5.1') in version, version
        run(name, [], 2)
        print(version)
    with tempfile.TemporaryDirectory(prefix='azex decoder smoke ') as temporary:
        work = Path(temporary)
        invalid = work / 'invalid.bin'
        invalid.write_bytes(b'not a valid file')
        for name in tools:
            for source in (invalid, work / 'missing'):
                output = work / (name + '.invalid-output')
                run(name, [source, output], 1)
                assert not output.exists(), f'{name} published output on failure'
        raw, expected = vector()
        for label, source in [('raw51', raw[:-1]), ('raw51-footer', raw), ('framed51', b'\x1bLJ\x02\x02' + raw)]:
            input_file, output = work / label, work / (label + '.lj')
            input_file.write_bytes(source)
            run('bcdec', [input_file, output])
            assert output.read_bytes() == expected, f'wrong decoded 5.1 known vector: {label}'
            run('bcdec', ['--verify', output])
        directory = work / 'decoded-dir'
        directory.mkdir()
        input_file = work / 'directory-contract.bytes'
        input_file.write_bytes(raw)
        run('bcdec', [input_file, directory])
        assert (directory / 'directory-contract.lj').read_bytes() == expected
        standard = work / 'valid.bundle'
        standard.write_bytes(unity_vector())
        output = work / 'copy.bundle'
        run('uabdec', [standard, output])
        assert output.read_bytes() == standard.read_bytes(), 'valid UnityFS pass-through changed bytes'
        run('uabdec', ['--verify', output])
        for name, samples in [('bcdec', args.sample_bc), ('uabdec', args.sample_uab)]:
            for index, sample in enumerate(samples):
                output = work / f'{name}-sample-{index}.decoded'
                run(name, [sample.resolve(), output])
                run(name, ['--verify', output])
                print(f'PASS real {name} sample: {sample} -> {output.stat().st_size} bytes')
    print('PASS decoder smoke checks (AZ 5.1 known vector, raw/framed inputs, output readers, error exits)')
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
