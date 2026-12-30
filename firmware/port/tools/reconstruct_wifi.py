#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Offline reconstruction for pinned experimental kernels; never loads modules."""
import argparse
import hashlib
import json
from pathlib import Path
import struct

import modvermagic as mv
import module_header_fix
from check_wifi_layout import EXPECTED, check_layout, read_values

INPUTS = Path(__file__).resolve().parents[1] / "inputs/wifi"
PROFILE = json.loads((INPUTS / "reconstruction-profile.json").read_text())
CURRENT_PROFILE = json.loads((INPUTS / "reconstruction-current-profile.json").read_text())


def require(condition, message="recipe preimage mismatch"):
    if not condition:
        raise ValueError(message)


def verified(data, expected, label):
    require(hashlib.sha256(data).hexdigest() == expected, "unrecognized " + label)


def recipe_for(name):
    data = (INPUTS / (name + "-recovery.json")).read_bytes()
    verified(data, PROFILE["recipes_sha256"][name], name + " recipe")
    return json.loads(data)


def render(data, sections, contents):
    result = bytearray(data[:52])
    headers = []
    for section in sections:
        if section["type"] == 0:
            headers.append(bytes(40))
            continue
        result.extend(bytes(-len(result) % max(section["align"], 1)))
        offset = len(result)
        content = contents[section["idx"]]
        size = section["size"] if section["type"] == 8 else len(content)
        result.extend(content)
        headers.append(struct.pack("<10I", section["name"], section["type"], section["flags"], section["addr"], offset, size, section["link"], section["info"], section["align"], section["entsz"]))
    result.extend(bytes(-len(result) % 4))
    shoff = len(result)
    result.extend(b"".join(headers))
    struct.pack_into("<I", result, mv.SH_OFF, shoff)
    require(not mv.check_alignment(result), "unaligned reconstructed module")
    return bytes(result)


def reconstruct(name, stock, native):
    require(name in PROFILE["stock_sha256"], "unsupported module")
    verified(stock, PROFILE["stock_sha256"][name], name + " factory module")
    current = hashlib.sha256(native).hexdigest() == CURRENT_PROFILE["native_probe_sha256"]
    profile = CURRENT_PROFILE if current else PROFILE
    verified(native, profile["native_probe_sha256"], "native ABI probe")
    require(not check_layout(read_values(native), profile.get("native_layout", EXPECTED)), "native layout mismatch")
    data, _ = mv.patch_vermagic(stock, mv.read_vermagic(native).removeprefix("vermagic=").encode())
    data, _ = mv.patch_ksymtab(data)
    data = module_header_fix.patch(data, native)
    if name == "hnd":
        data = bytearray(data)
        mv.fix_pv_table(data)
        data = bytes(data)
    sections, _, entrysize = mv.parse_elf(data)
    require(entrysize == 40 and struct.unpack_from("<HH", data, 16) == (1, 40), "expected ARM relocatable ELF32")
    require(struct.unpack_from("<I", data, 28)[0] == 0 and struct.unpack_from("<H", data, 44)[0] == 0, "unexpected program headers")
    # Hidden PV sections share an empty name, so preserve payloads by section index.
    contents = {s["idx"]: bytearray(data[s["off"]:s["off"]+s["size"]]) if s["type"] not in (0, 8) else bytearray() for s in sections}
    if name == "wlshared":
        text = contents[next(s["idx"] for s in sections if s["sname"] == ".text")]
        # Disable acceleration callbacks before native skb/netdev/FDB accesses.
        # Notifiers keep their MOVW/MOVT relocations and return NOTIFY_DONE; bridge returns NF_ACCEPT.
        for offset, before, after in (
            (0x8, "10402de900409ce5", "0000a0e31eff2fe1"),
            (0x50, "10402de904409ce5", "0000a0e31eff2fe1"),
            (0x1bc, "70402de9123100e3", "0100a0e31eff2fe1"),
        ):
            require(text[offset:offset + 8] == bytes.fromhex(before), "unexpected legacy acceleration callback entry")
            text[offset:offset + 8] = bytes.fromhex(after)
        disable_wlshared_hook_registration(data, sections, contents)
    else:
        recipe = recipe_for(name)
        named = {s["sname"]: contents[s["idx"]] for s in sections if s["sname"]}
        if name == "wl":
            transform_wl(named, recipe)
        else:
            transform_hnd(data, sections, named, recipe)
    if current:
        text = contents[next(s["idx"] for s in sections if s["sname"] == ".text")]
        retarget_current(name, text)
    return render(data, sections, contents)


def disable_wlshared_hook_registration(data, sections, contents):
    table = next(s for s in sections if s["sname"] == ".symtab")
    strings = sections[table["link"]]
    names = data[strings["off"]:strings["off"] + strings["size"]]
    symbols = [names[row[0]:names.index(0, row[0])].decode() for row in mv._symtab_entries(data, table)]
    expected = {(".rel.init.text", 0x1c, "register_switchdev_notifier"),
                (".rel.init.text", 0x24, "register_switchdev_notifier"),
                (".rel.init.text", 0x38, "nf_register_net_hook"),
                (".rel.exit.text", 0x1c, "unregister_switchdev_notifier"),
                (".rel.exit.text", 0x24, "unregister_switchdev_notifier"),
                (".rel.exit.text", 0x38, "nf_unregister_net_hook")}
    patches, found, replacements = [], set(), {}
    for section in sections:
        if section["sname"] not in (".rel.init.text", ".rel.exit.text"):
            continue
        kept = bytearray()
        target = contents[section["info"]]
        for offset, symbol, kind in mv._rel_entries(data, section):
            site = (section["sname"], offset, symbols[symbol])
            if site not in expected:
                kept.extend(struct.pack("<II", offset, symbol << 8 | kind))
                continue
            require(kind == 28 and struct.unpack_from("<I", target, offset)[0] == 0xebfffffe,
                    "legacy hook registration call preimage mismatch")
            patches.append((target, offset))
            found.add(site)
        replacements[section["idx"]] = kept
    require(found == expected and len(patches) == 6, "legacy hook registration sites mismatch")
    # Disabled acceleration must not register old nf_hook_ops with the native core.
    for target, offset in patches:
        struct.pack_into("<I", target, offset, 0xe3a00000)
    contents.update(replacements)


def retarget_current(name, text):
    rows = CURRENT_PROFILE["instruction_retargets"][name]
    for row in rows:
        offset = int(row["text_offset"], 16)
        require(struct.unpack_from("<I", text, offset)[0] == int(row["before"], 16),
                "current-kernel field access preimage mismatch")
    for row in rows:
        struct.pack_into("<I", text, int(row["text_offset"], 16), int(row["after"], 16))


def transform_wl(contents, recipe):
    for row in recipe['instruction_substitutions']:
        offset = int(row['text_offset'], 16)
        require(struct.unpack_from('<I', contents['.text'], offset)[0] == int(row['before'], 16))
        struct.pack_into('<I', contents['.text'], offset, int(row['after'], 16))
    require(contents['.data'][0x3534:0x353c] == b'eth%d\x00\x00\x00')
    contents['.data'][0x3534:0x353c] = b'wl%d\x00\x00\x00\x00'
    strings = contents['.strtab']
    symbols = contents['.symtab']

    def symbol_name(index):
        start = struct.unpack_from('<I', symbols, index * 16)[0]
        return strings[start:strings.index(0, start)].decode()
    for row in recipe['appended_strings']:
        require(len(strings) == row['offset'])
        strings.extend(row['name'].encode() + b'\x00' * row['terminating_nuls'])
    for row in recipe['symbol_renames']:
        require(symbol_name(row['index']) == row['before'])
        struct.pack_into('<I', symbols, row['index'] * 16, row['string_offset'])
        require(symbol_name(row['index']) == row['after'])
    for row in recipe['added_undefined_function_symbols']:
        index = len(symbols) // 16
        symbols.extend(struct.pack('<IIIBBH', row['string_offset'], 0, 0, 18, 0, 0))
        require(symbol_name(index) == row['name'])
    relocations = contents['.rel.text']
    for row in recipe['relocation_retargets']:
        offset = row['index'] * 8
        actual = struct.unpack_from('<II', relocations, offset)
        require(actual == (int(row['text_offset'], 16), row['before_symbol_index'] << 8 | row['type']))
        require(symbol_name(row['after_symbol_index']) == row['after_symbol'])
        struct.pack_into('<I', relocations, offset + 4, row['after_symbol_index'] << 8 | row['type'])
    for row in recipe['added_call_relocations']:
        require(row['type'] == 28 and symbol_name(row['symbol_index']) == row['symbol'])
        require(struct.unpack_from('<I', contents['.text'], int(row['text_offset'], 16))[0] == 0xebfffffe)
        relocations.extend(struct.pack('<II', int(row['text_offset'], 16), row['symbol_index'] << 8 | row['type']))


def transform_hnd(data, sections, contents, recipe):
    for row in recipe['instruction_substitutions']:
        offset = int(row['text_offset'], 16)
        require(struct.unpack_from('<I', contents['.text'], offset)[0] == int(row['before'], 16))
        struct.pack_into('<I', contents['.text'], offset, int(row['after'], 16))
    table = mv._sec_by_name(sections, '.symtab')
    strings = mv._sec_by_name(sections, '.strtab')
    names = data[strings['off']:strings['off'] + strings['size']]
    append = bytearray()
    for row in recipe['renames']:
        matches = []
        for index, offset in enumerate(range(table['off'], table['off'] + table['size'], 16)):
            n, _, _, info, _, section = struct.unpack_from('<IIIBBH', data, offset)
            if names[n:names.index(b'\x00', n)].decode() == row['before']:
                require(info == 16 and section == 0)
                matches.append((index, offset))
        require(len(matches) == 1)
        index, offset = matches[0]
        hits = {(s['sname'], off, kind) for s in sections if s['type'] == 9 for off, sym, kind in mv._rel_entries(data, s) if sym == index}
        expected = {(r['section'], int(r['offset'], 16), r['type']) for r in row['relocations']}
        require(hits == expected)
        require(strings['size'] + len(append) == row['reference_string_offset'])
        struct.pack_into('<I', contents['.symtab'], index * 16, strings['size'] + len(append))
        append.extend(row['after'].encode() + b'\x00')
    append.extend(b'\x00' * (-len(append) % 4))
    contents['.strtab'].extend(append)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock-dir", type=Path, required=True)
    parser.add_argument("--native-probe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        require(not args.output.exists(), "output directory already exists")
        native = args.native_probe.read_bytes()
        modules = {name: reconstruct(name, (args.stock_dir / (name + ".ko")).read_bytes(), native) for name in PROFILE["stock_sha256"]}
        report = {"status": "reconstructed-not-qualified", "firmware_ready": False, "legacy_bridge_acceleration": "disabled-NF_ACCEPT-no-packet-access", "legacy_switchdev_acceleration": "disabled-NOTIFY_DONE-no-object-access", "legacy_hook_registration": "disabled-no-native-registration", "native_probe_sha256": hashlib.sha256(native).hexdigest(), "vermagic": mv.read_vermagic(native), "modules": {name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)} for name, data in modules.items()}}
        args.output.mkdir(parents=True, exist_ok=False)
        for name, data in modules.items():
            with (args.output / (name + ".ko")).open("xb") as stream:
                stream.write(data)
        with (args.output / "reconstruction.json").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))
        return 0
    except (ValueError, OSError) as error:
        parser.exit(1, str(error) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
