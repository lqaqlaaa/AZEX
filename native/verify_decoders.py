#!/usr/bin/env python3
"""Check decoder exits, AZ 5.1 vectors, independent roots, and optional real samples."""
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

def vector(value=42):
    # KSHORT r0,value; RET1 r0,2. The second instruction exercises index XOR.
    instructions = [bytes([41, 0, value & 255, value >> 8]), bytes([76, 0, 2, 0])]
    plain = bytes([0, 0, 1, 0, 0, 0, 2]) + b''.join(instructions)
    encrypted = bytearray([1, 1, 0, 0, 0, 0, 2])
    for index, instruction in enumerate(instructions):
        op, a, c, b = instruction
        encrypted.extend([OP_MAP.index(op), a ^ 255, c, b ^ index])
    raw = uleb(len(encrypted)) + encrypted + b'\0'
    expected = b'\x1bLJ\x02\x02' + uleb(len(plain)) + plain + b'\0'
    return raw, expected

def parent_vector(children=1):
    # FNEW r0,child0; RET1 r0,2. GC child constants consume earlier subtrees.
    instructions = [bytes([51, 0, 0, 0]), bytes([76, 0, 2, 0])]
    plain = bytes([1, 0, 1, 0, children, 0, 2]) + b''.join(instructions) + b'\0' * children
    encrypted = bytearray([1, 0, 1, 0, 0, children, 2])
    for index, instruction in enumerate(instructions):
        op, a, c, b = instruction
        encrypted.extend([OP_MAP.index(op), a ^ 255, c, b ^ index])
    encrypted.extend(b'\0' * children)
    return uleb(len(encrypted)) + encrypted, uleb(len(plain)) + plain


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
    parser.add_argument('--sample-split-bc', type=Path, action='append', default=[],
                        help='raw/framed AZ 5.1 forest; verify every independent output root')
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
        # Distinct constants reveal ordering mistakes as well as dropped roots.
        variants = [vector(value) for value in (42, 43, 44)]
        records = b''.join(source[:-1] for source, _ in variants)
        expected_parts = [expected for _, expected in variants]
        for label, source in [('forest-raw', records), ('forest-footer', records + b'\0'),
                              ('forest-framed', b'\x1bLJ\x02\x02' + records + b'\0')]:
            input_file, output_dir = work / label, work / (label + '-parts')
            input_file.write_bytes(source)
            run('bcdec', ['--split', input_file, output_dir])
            parts = sorted(output_dir.glob('*.lj'))
            assert [p.name for p in parts] == [f'{i:06d}.lj' for i in range(3)]
            assert [p.read_bytes() for p in parts] == expected_parts, f'wrong forest outputs: {label}'
            for part in parts:
                run('bcdec', ['--verify', part])
            rejected = work / (label + '-single.lj')
            run('bcdec', [input_file, rejected], 1)
            assert not rejected.exists(), 'ordinary decode must not discard independent roots'
            before = [p.read_bytes() for p in parts]
            run('bcdec', ['--split', input_file, output_dir], 1)
            assert [p.read_bytes() for p in parts] == before, 'split overwrote a nonempty directory'
        # A singleton still uses the numbered split contract; accept an empty dir.
        input_file = work / 'split-single'
        input_file.write_bytes(raw[:-1])
        output_dir = work / 'split-single-parts'
        output_dir.mkdir()
        run('bcdec', ['--split', input_file, output_dir])
        assert [p.name for p in output_dir.iterdir()] == ['000000.lj']
        assert (output_dir / '000000.lj').read_bytes() == expected
        # Nested children + siblings must remain with their eventual root.
        parent, standard_parent = parent_vector()
        sibling_parent, standard_sibling_parent = parent_vector(2)
        header = b'\x1bLJ\x02\x02'
        child, standard_child = variants[0][0][:-1], variants[0][1][len(header):-1]
        other, standard_other = variants[1][0][:-1], variants[1][1][len(header):-1]
        tree = child + parent + other + sibling_parent
        standard_tree = header + standard_child + standard_parent + standard_other + standard_sibling_parent + b'\0'
        for label, source, expected_parts in [
            ('tree', tree, [standard_tree]),
            ('tree-forest', variants[2][0][:-1] + tree + other,
             [variants[2][1], standard_tree, variants[1][1]]),
        ]:
            input_file, output_dir = work / label, work / (label + '-parts')
            input_file.write_bytes(source)
            run('bcdec', ['--split', input_file, output_dir])
            parts = sorted(output_dir.glob('*.lj'))
            assert [p.read_bytes() for p in parts] == expected_parts, f'wrong child grouping: {label}'
            for part in parts:
                run('bcdec', ['--verify', part])
        input_file = work / 'tree-single'
        input_file.write_bytes(tree)
        output_file = work / 'tree-single.lj'
        run('bcdec', [input_file, output_file])
        assert output_file.read_bytes() == standard_tree
        # Validate all framing before output, including corruption in a later root.
        for index, source in enumerate((records[:-1], records + b'\0x', parent,
                                        header + records, b'', b'\x80' * 6)):
            input_file, output_dir = work / f'bad-forest-{index}', work / f'bad-forest-{index}-parts'
            input_file.write_bytes(source)
            run('bcdec', ['--split', input_file, output_dir], 1)
            assert not output_dir.exists() or not list(output_dir.iterdir()), 'split left partial output'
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
        for index, sample in enumerate(args.sample_split_bc):
            output_dir = work / f'bcdec-split-sample-{index}'
            run('bcdec', ['--split', sample.resolve(), output_dir])
            parts = sorted(output_dir.glob('*.lj'))
            assert parts, f'no roots produced for {sample}'
            assert [p.name for p in parts] == [f'{i:06d}.lj' for i in range(len(parts))]
            for part in parts:
                run('bcdec', ['--verify', part])
            print(f'PASS real bcdec forest: {sample} -> {len(parts)} verified roots')
    print('PASS decoder smoke checks (known vectors, raw/framed roots, children, output readers, error exits)')
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
