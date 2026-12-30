#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Inspect or prepare local R77 snapshots; never access a router or write flash."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import zlib


def parse_metadata(blob: bytes) -> dict:
    # Cudy GPL bcm_flashutil.h / spl_env.c: two LE words, CRC32, 252 data bytes.
    if not 264 <= len(blob) <= 4096:
        raise ValueError("truncated or oversized metadata snapshot")
    word0, size, crc = struct.unpack_from("<III", blob)
    if word0 != 256 or size != 256:
        raise ValueError("unsupported metadata header; expected R77 size 256")
    payload = blob[12:264]
    if zlib.crc32(payload) != crc:
        raise ValueError("metadata CRC mismatch")
    end = payload.find(b"\0\0")
    if end < 0:
        raise ValueError("missing metadata record terminator")
    fields = {}
    for record in payload[:end].split(b"\0"):
        if not re.fullmatch(rb"[A-Za-z0-9_./:-]+=[\x20-\x7e]*", record):
            raise ValueError("malformed metadata record")
        key, value = record.decode("ascii").split("=", 1)
        if key in fields:
            raise ValueError("duplicate metadata field")
        fields[key] = value
    if fields.get("COMMITTED") not in ("1", "2"):
        raise ValueError("no unambiguous committed slot")
    if not re.fullmatch(r"[012],[012]", fields.get("VALID", "")):
        raise ValueError("malformed VALID field")
    valid = [int(value) for value in fields["VALID"].split(",") if value != "0"]
    committed = int(fields["COMMITTED"])
    if len(valid) != len(set(valid)) or committed not in valid:
        raise ValueError("committed/valid slot contradiction")
    # U-Boot parses base 0, flashutil decimal: reject octal/hex ambiguity.
    if not re.fullmatch(r"(?:0|[1-9][0-9]*),(?:0|[1-9][0-9]*)", fields.get("SEQ", "")):
        raise ValueError("missing or malformed SEQ field")
    sequence = [int(value) for value in fields["SEQ"].split(",")]
    if any(value > 0x7fffffff for value in sequence):
        raise ValueError("sequence number exceeds signed 32-bit range")
    return {"committed": committed, "valid": sorted(valid), "sequence": sequence, "fields": fields}


def inspect_copies(first: bytes, second: bytes) -> dict:
    state = parse_metadata(first)
    parse_metadata(second)
    if first[:264] != second[:264]:
        raise ValueError("metadata copies disagree; no copy selected automatically")
    return {**state, "sha256": [hashlib.sha256(blob).hexdigest() for blob in (first, second)],
            "running_slot": None, "installation_allowed": False,
            "limitation": "Offline metadata only; running slot, model, backups and recovery are not verified."}


def prepare_committed(blob: bytes, slot: int) -> bytes:
    state = parse_metadata(blob)
    if slot not in state["valid"]:
        raise ValueError("target slot is not valid")
    if slot == state["committed"]:
        return blob
    payload = blob[12:264]
    key = b"COMMITTED="
    start = 0 if payload.startswith(key) else payload.index(b"\0" + key) + 1
    result = bytearray(blob)
    result[12 + start + len(key)] = ord(str(slot))
    struct.pack_into("<I", result, 8, zlib.crc32(result[12:264]))
    return bytes(result)


def render_boot_metadata_check(copies: tuple[bytes, bytes], nodes: tuple[str, str],
                               factory_slot: int) -> str:
    """Render a read-only shell check for the original or prepared metadata pair."""
    state = inspect_copies(*copies)
    if type(factory_slot) is not int or factory_slot not in (1, 2) or state["committed"] != factory_slot:
        raise ValueError("factory role must match the examined metadata")
    if len(nodes) != 2 or len(set(nodes)) != 2 or any(not re.fullmatch(r"/dev/ubi0_[0-9]+", node) for node in nodes):
        raise ValueError("two distinct examined UBI0 metadata nodes required")
    prepared = tuple(prepare_committed(blob, 3 - factory_slot) for blob in copies)
    inspect_copies(*prepared)
    pairs = [":".join(hashlib.sha256(blob).hexdigest() for blob in pair)
             for pair in (copies, prepared)]
    return ("(\nmetadata1=$(sha256sum " + nodes[0] + ") || exit 1\n"
            "metadata2=$(sha256sum " + nodes[1] + ") || exit 1\n"
            'case "${metadata1%% *}:${metadata2%% *}" in\n' +
            "|".join(pairs) + ") exit 0 ;;\n*) exit 1 ;;\nesac\n)\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("copy1", type=Path)
    parser.add_argument("copy2", type=Path)
    parser.add_argument("--prepare-committed", type=int, choices=(1, 2),
                        help="prepare local copies only; does not select a device boot slot")
    parser.add_argument("--output", type=Path, help="new directory for offline prepared copies")
    args = parser.parse_args()
    if (args.prepare_committed is None) != (args.output is None):
        parser.error("--prepare-committed and --output must be supplied together")
    try:
        snapshots = []
        for path in (args.copy1, args.copy2):
            with path.open("rb") as source:
                snapshots.append(source.read(4097))
        report = inspect_copies(*snapshots)
        if args.prepare_committed is not None:
            prepared = [prepare_committed(blob, args.prepare_committed) for blob in snapshots]
            inspect_copies(*prepared)
            args.output.mkdir()
            for index, blob in enumerate(prepared, 1):
                with (args.output / f"metadata{index}.prepared-not-for-flashing.bin").open("xb") as output:
                    output.write(blob)
            report.update(prepared_committed=args.prepare_committed, offline_only=True,
                          prepared_sha256=[hashlib.sha256(blob).hexdigest() for blob in prepared])
            (args.output / "plan.json").write_bytes((json.dumps(report, indent=2) + "\n").encode())
    except (OSError, ValueError) as error:
        print(f"Metadata inspection failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
