#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Compare compiled ABI constants with the recovered reference instruction fields."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys

from modvermagic import parse_elf

EXPECTED = {
    "size_module": 448,
    "off_module_init": 204,
    "off_module_exit": 392,
    "off_pci_bus_number": 108,
    "off_pci_dev_dev": 120,
    "off_pci_dev_irq": 596,
    "off_pci_dev_resource": 600,
    "off_task_flags": 516,
    "off_task_policy": 1024,
    # Affinity flag changes use pi_lock, as in __kthread_bind_mask().
    "off_task_pi_lock": 1596,
    "pf_no_setaffinity": 0x04000000,
    "size_page": 32,
    "task_size": 0xbf000000,
    "pci_coherent_dma_mask": 488,
}


def read_values(data):
    if len(data) < 52 or data[:6] != b"\x7fELF\x01\x01" or struct.unpack_from("<HH", data, 16) != (1, 40):
        raise ValueError("expected an ELF32 little-endian ARM relocatable probe")
    try:
        sections, _, _ = parse_elf(data)
        for section in sections:
            if section["type"] != 8 and section["off"] + section["size"] > len(data):
                raise ValueError("section exceeds probe file")
        tables = [section for section in sections if section["sname"] == ".symtab"]
        if len(tables) != 1:
            raise ValueError("expected one symbol table")
        table = tables[0]
        if table["type"] != 2 or table["entsz"] != 16 or table["size"] % 16:
            raise ValueError("invalid symbol table")
        strings = sections[table["link"]]
        if strings["type"] != 3:
            raise ValueError("invalid symbol string table")
        names = data[strings["off"]:strings["off"] + strings["size"]]
        relocations = []
        for section in sections:
            if section["type"] not in (9, 4):
                continue
            stride = 8 if section["type"] == 9 else 12
            if section["entsz"] != stride or section["size"] % stride or not 0 < section["info"] < len(sections):
                raise ValueError("invalid relocation table")
            for offset in range(section["off"], section["off"] + section["size"], stride):
                site = struct.unpack_from("<I", data, offset)[0]
                if site + 4 > sections[section["info"]]["size"]:
                    raise ValueError("relocation exceeds target section")
                relocations.append((section["info"], site))
        values = {}
        for offset in range(table["off"], table["off"] + table["size"], 16):
            name, value, size, info, _, index = struct.unpack_from("<IIIBBH", data, offset)
            symbol = names[name:names.index(b"\0", name)].decode("ascii")
            if not symbol.startswith("cudy_") or info & 15 != 1:
                continue
            if info != 17 or size != 4 or not 0 < index < len(sections):
                raise ValueError("invalid ABI constant symbol")
            section = sections[index]
            if section["type"] != 1 or value + 4 > section["size"]:
                raise ValueError("invalid ABI constant location")
            if any(target == index and site < value + 4 and site + 4 > value for target, site in relocations):
                raise ValueError("ABI constant is affected by a relocation")
            field = symbol.removeprefix("cudy_")
            if field in values:
                raise ValueError("duplicate ABI constant")
            values[field] = struct.unpack_from("<I", data, section["off"] + value)[0]
        if "off_pci_dev_dev" in values and "off_device_coherent_dma_mask" in values:
            values["pci_coherent_dma_mask"] = values["off_pci_dev_dev"] + values["off_device_coherent_dma_mask"]
        return values
    except (struct.error, IndexError, UnicodeError) as error:
        raise ValueError("malformed ABI probe") from error


def check_layout(values, expected=EXPECTED):
    missing = expected.keys() - values.keys()
    if missing:
        raise ValueError("missing ABI constants: " + ", ".join(sorted(missing)))
    return [{"field": field, "expected": reference, "actual": values[field]}
            for field, reference in expected.items() if values[field] != reference]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("probe", type=Path)
    args = parser.parse_args()
    try:
        data = args.probe.read_bytes()
        values = read_values(data)
        mismatches = check_layout(values)
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps({"probe_sha256": hashlib.sha256(data).hexdigest(),
                      "layout_matches": not mismatches, "firmware_ready": False,
                      "values": values, "mismatches": mismatches,
                      "limitation": "Selected layout constants only; not full ABI, locking, DMA or hardware qualification."}, indent=2))
    return int(bool(mismatches))


if __name__ == "__main__":
    sys.exit(main())
