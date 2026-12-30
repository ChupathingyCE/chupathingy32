#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Chupathingy contributors
# SPDX-FileCopyrightText: 2026 Milenko x Horrible Dev
# SPDX-License-Identifier: GPL-3.0-or-later
"""The Windows 7 import guard: fails if a Windows program or library needs
something that is not in Windows 7 SP1.

    python3 tools/win7_imports.py chupathingy.exe SDL3.dll
    python3 tools/win7_imports.py --list chupathingy.exe     (the imports, as the allowlist's lines)

A small PE reader (no packages, no LLVM) lists each file's static imports
and its delay-load imports, and checks:

- each import is in tools/win7-imports.txt, the allowlist: one
  "<dll> <function>" per line (the DLL's name lower-cased in the file, any
  case in the program), for the Windows DLLs only. An import by ordinal is
  "<dll> #<number>", allowed only where the file lists it. SDL3.dll, beside
  the program, is not checked as a DLL the program imports from; its own
  file is, when it is given.
- the PE header's required operating system and subsystem versions are 6.0
  (Vista) or lower: 6.1 is Windows 7 and the program would still start
  there, but the build's is 6.0 (the 0.9.3a build), and a higher one means a
  newer toolchain default that Windows 7 may refuse.
- the program is not marked as needing a newer API set: no import from an
  api-ms-win-* or ext-ms-win-* DLL (Windows 7 has none of the later ones; the
  Universal CRT's are in KB3140245, which docs/install.md asks for, and a
  program built with the static CRT, as this one, has none).

The allowlist's source is in the file's header. A new import is a reviewed
change: look the function up in its Microsoft Learn page ("Minimum
supported client": Windows 7 or earlier, or Windows Vista, XP...), then add
the line with --list's output.
"""

import argparse
import struct
import sys
from pathlib import Path

ALLOWLIST = Path(__file__).resolve().parent / "win7-imports.txt"
# the newest required operating system version Windows 7 SP1 accepts is 6.1;
# this guard wants the toolchain's own default (6.0) or lower
MAX_OS_VERSION = (6, 0)
# DLLs that are not Windows's: they are checked as their own files
BUNDLED = {"sdl3.dll"}


def read_pe(path):
    """(os_version, imports, delay_imports): imports are (dll, name) with name "#<n>" for an ordinal"""
    data = Path(path).read_bytes()
    if data[:2] != b"MZ":
        raise SystemExit(f"{path}: not a PE file")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise SystemExit(f"{path}: no PE header")
    sections_count, = struct.unpack_from("<H", data, pe + 6)
    optional_size, = struct.unpack_from("<H", data, pe + 20)
    optional = pe + 24
    magic, = struct.unpack_from("<H", data, optional)
    if magic == 0x10B:
        pointer_size, directories = 4, optional + 96
    elif magic == 0x20B:
        pointer_size, directories = 8, optional + 112
    else:
        raise SystemExit(f"{path}: unknown PE format {magic:#x}")
    os_version = struct.unpack_from("<HH", data, optional + 40)
    subsystem_version = struct.unpack_from("<HH", data, optional + 48)
    sections = []
    table = optional + optional_size
    for index in range(sections_count):
        entry = table + 40 * index
        virtual_size, virtual_address, raw_size, raw_pointer = struct.unpack_from("<IIII", data, entry + 8)
        sections.append((virtual_address, max(virtual_size, raw_size), raw_pointer))

    def offset(rva):
        for address, size, raw in sections:
            if address <= rva < address + size:
                return raw + rva - address
        raise SystemExit(f"{path}: address {rva:#x} is in no section")

    def string(rva):
        start = offset(rva)
        return data[start:data.index(b"\0", start)].decode("ascii", "replace")

    def thunks(rva, ordinal_bit):
        position = offset(rva)
        while True:
            value, = struct.unpack_from("<I" if pointer_size == 4 else "<Q", data, position)
            if value == 0:
                return
            if value & ordinal_bit:
                yield "#%d" % (value & 0xFFFF)
            else:
                yield string((value & 0x7FFFFFFF) + 2)
            position += pointer_size

    ordinal_bit = 1 << (pointer_size * 8 - 1)

    def directory(index):
        return struct.unpack_from("<II", data, directories + 8 * index)

    imports, delayed = [], []
    rva, size = directory(1)
    if rva:
        position = offset(rva)
        while True:
            lookup, _, _, name, address_table = struct.unpack_from("<IIIII", data, position)
            if name == 0:
                break
            dll = string(name)
            imports += [(dll, function) for function in thunks(lookup or address_table, ordinal_bit)]
            position += 20
    rva, size = directory(13)
    if rva:
        position = offset(rva)
        while True:
            attributes, name, _, _, lookup = struct.unpack_from("<IIIII", data, position)[:5]
            if name == 0:
                break
            # (relative addresses, as the 32 and 64-bit linkers write them)
            dll = string(name)
            delayed += [(dll, function) for function in thunks(lookup, ordinal_bit)]
            position += 32
    return (os_version, subsystem_version), imports, delayed


def load_allowlist():
    allowed = set()
    for line in ALLOWLIST.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        # (a comment is a line that starts with #; "ws2_32.dll #16" is an ordinal)
        if line and not line.startswith("#"):
            dll, function = line.split()
            allowed.add((dll.lower(), function))
    return allowed


def check(path, allowed):
    problems = []
    (os_version, subsystem_version), imports, delayed = read_pe(path)
    print(f"{path}: required OS {os_version[0]}.{os_version[1]}, subsystem {subsystem_version[0]}.{subsystem_version[1]}, "
          f"{len(imports)} imports, {len(delayed)} delay-load")
    for label, version in (("operating system", os_version), ("subsystem", subsystem_version)):
        if version > MAX_OS_VERSION:
            problems.append(f"the required {label} version is {version[0]}.{version[1]}, above {MAX_OS_VERSION[0]}.{MAX_OS_VERSION[1]}")
    for dll, function in imports + delayed:
        key = dll.lower()
        if key in BUNDLED:
            continue
        if key.startswith(("api-ms-win-", "ext-ms-win-")):
            problems.append(f"{dll} {function}: an API set Windows 7 does not have")
        elif (key, function) not in allowed:
            problems.append(f"{dll} {function}: not in tools/win7-imports.txt (is it in Windows 7 SP1?)")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--list", action="store_true", help="print the imports as allowlist lines and stop")
    arguments = parser.parse_args()
    if arguments.list:
        lines = set()
        for path in arguments.files:
            _, imports, delayed = read_pe(path)
            lines |= {f"{dll.lower()} {function}" for dll, function in imports + delayed if dll.lower() not in BUNDLED}
        print("\n".join(sorted(lines)))
        return 0
    allowed = load_allowlist()
    failed = False
    for path in arguments.files:
        for problem in check(path, allowed):
            print(f"::error file={path.name}::{problem}")
            failed = True
    if failed:
        print("Windows 7 import guard: failed", file=sys.stderr)
        return 1
    print("Windows 7 import guard: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
