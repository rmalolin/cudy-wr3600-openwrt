#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Generate a C board-defaults table from a SHA-256 verified NUL-delimited .nvm."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys


def parse_nvram(data: bytes) -> list:
    if not data or not data.endswith(b"\0"):
        raise ValueError("NVRAM must end with NUL")
    values = []
    seen = {}
    for record in data.rstrip(b"\0").split(b"\0"):
        key, separator, value = record.partition(b"=")
        if not separator or not re.fullmatch(rb"[A-Za-z0-9_./:-]+", key):
            raise ValueError("invalid NVRAM record")
        name = key.decode("ascii")
        text = value.decode("ascii")
        if not all(32 <= ord(character) <= 126 for character in text):
            raise ValueError("non-printable NVRAM value")
        if name in seen and seen[name] != text:
            raise ValueError("conflicting duplicate NVRAM key")
        # The official file repeats one identical record; retain its ordering.
        seen[name] = text
        values.append((name, text))
    return values


def render_header(values: list, digest: str) -> str:
    lines = [
        "/* Generated board defaults, not a per-device identity backup.",
        f" * Source SHA-256: {digest}",
        " * Generate with tools/nvram_seed_gen.py. */",
        "#ifndef _SHIM_NVRAM_SEED_H",
        "#define _SHIM_NVRAM_SEED_H",
        "struct shim_nvram_seed { const char *name; const char *value; };",
        "static const struct shim_nvram_seed shim_nvram_seed[] = {",
    ]
    lines.extend(f"\t{{ {json.dumps(key)}, {json.dumps(value)} }},"
                 for key, value in values)
    lines.extend(["};", f"#define SHIM_NVRAM_SEED_N {len(values)}", "#endif", ""])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if not re.fullmatch(r"[0-9a-f]{64}", args.sha256):
            raise ValueError("expected SHA-256 must be 64 lowercase hex digits")
        data = args.input.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != args.sha256:
            raise ValueError("NVRAM source SHA-256 mismatch")
        header = render_header(parse_nvram(data), digest)
        with args.output.open("x", encoding="ascii", newline="\n") as output:
            output.write(header)
    except (OSError, UnicodeError, ValueError) as error:
        print(f"NVRAM generation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
