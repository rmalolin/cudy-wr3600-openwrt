#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Prepare a userspace experiment from pinned offline source archives; no firmware."""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import sys
import tarfile

INPUTS = Path(__file__).resolve().parent


def prepare(cache: Path, destination: Path, manifest: dict, config: Path) -> None:
    if any(char.isspace() for char in str(destination.resolve())):
        raise ValueError("OpenWrt build path must not contain whitespace")
    for item in manifest["archives"]:
        path = cache / item["filename"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            raise ValueError(f"source hash mismatch: {path.name}")
    seed = config.read_bytes()
    if hashlib.sha256(seed).hexdigest() != manifest["config_sha256"]:
        raise ValueError("config seed hash mismatch")
    destination.mkdir()
    for item in manifest["archives"]:
        with tarfile.open(cache / item["filename"], "r:gz") as archive:
            archive.extractall(destination, filter="data")
        extracted = destination / (item["name"] + "-" + item["commit"])
        extracted.rename(destination / ("source" if item["name"] == "openwrt" else item["name"]))
    source = destination / "source"
    dropbear = source / "package/network/services/dropbear/files/dropbear.init"
    text = dropbear.read_text()
    original = '\t\tprocd_append_param command -l "${ndev}" -p "${Port}"\n'
    if text.count(original) != 1:
        raise ValueError("unexpected upstream Dropbear interface binding")
    # A recreated bridge keeps its name but changes the socket's bound ifindex.
    dropbear.write_text(text.replace(original, original + '\t\tprocd_set_param netdev "${ndev}"\n'), newline="\n")
    target = source / "target/linux/armsr/armv7/target.mk"
    original = "CPU_TYPE:=cortex-a15\nCPU_SUBTYPE:=neon-vfpv4\n"
    text = target.read_text()
    if text.count(original) != 1:
        raise ValueError("unexpected upstream CPU configuration")
    target.write_text(text.replace(original, "CPU_TYPE:=cortex-a7\nCPU_SUBTYPE:=\n"), newline="\n")
    platform = source / "target/linux/armsr/Makefile"
    text = platform.read_text()
    if text.count("FEATURES:=fpu ") != 1:
        raise ValueError("unexpected upstream FPU configuration")
    # HAS_FPU otherwise selects hard-float even with an empty CPU_SUBTYPE.
    platform.write_text(text.replace("FEATURES:=fpu ", "FEATURES:="), newline="\n")
    # Archive builds have no Git metadata; LuCI's mtime fallback sees generated host tools.
    luci_commit = next(item["commit"] for item in manifest["archives"] if item["name"] == "luci")
    luci = destination / "luci/luci.mk"
    text = luci.read_text()
    for variable, original in (
        ("PKG_PO_VERSION", "PKG_PO_VERSION?=$(if $(DUMP),x,$(strip $(call findrev)))"),
        ("PKG_SRC_VERSION", "PKG_SRC_VERSION?=$(if $(DUMP),x,$(strip $(call findrev,1)))"),
    ):
        if text.count(original) != 1:
            raise ValueError("unexpected upstream LuCI version expression")
        text = text.replace(original, f"{variable}?=0.0.0~{luci_commit[:12]}")
    # package.mk assigns this unconditionally, so pin it after the include.
    original = "include $(INCLUDE_DIR)/package.mk"
    if text.count(original) != 1:
        raise ValueError("unexpected upstream LuCI package include")
    text = text.replace(original, original + f"\nPKG_SOURCE_DATE_EPOCH:={manifest['source_date_epoch']}")
    luci.write_text(text, newline="\n")
    defaults = source / "include/package-defaults.mk"
    text = defaults.read_text()
    original = "SOURCE:=$(patsubst $(TOPDIR)/%,%,$(if $(__pkg_source_makefile),$(__pkg_source_makefile),$(CURDIR)))"
    if text.count(original) != 1:
        raise ValueError("unexpected upstream package origin expression")
    # src-link feeds live beside TOPDIR; keep their absolute build paths out of APK metadata.
    text = text.replace(original,
                        "SOURCE:=$(patsubst $(abspath $(TOPDIR)/..)/%,%," + original[8:] + ")")
    defaults.write_text(text, newline="\n")
    packaging = source / "include/package-pack.mk"
    text = packaging.read_text()
    original = "\t$(FAKEROOT) $(STAGING_DIR_HOST)/bin/apk mkpkg "
    if text.count(original) != 1:
        raise ValueError("unexpected upstream APK packaging command")
    # apk mkpkg preserves wall-clock mtimes even with SOURCE_DATE_EPOCH exported.
    clamp = ('\tfind $$(IDIR_$(1)) -mindepth 1 -newermt "@$$$$SOURCE_DATE_EPOCH" '
             '-exec touch -hcd "@$$$$SOURCE_DATE_EPOCH" "{}" +\n')
    packaging.write_text(text.replace(original, clamp + original), newline="\n")
    (source / ".config.seed").write_bytes(seed)
    (source / ".config").write_bytes(seed)
    feeds = "".join(f"src-link {name} {(destination / name).resolve()}\n" for name in ("packages", "luci"))
    (source / "feeds.conf").write_text(feeds, newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        manifest = json.loads((INPUTS / "sources.json").read_text())
        prepare(args.cache, args.destination, manifest, INPUTS / "config.seed")
    except (OSError, ValueError, tarfile.TarError) as error:
        print(f"Userspace preparation failed: {error}", file=sys.stderr)
        return 1
    builder = Path(__file__).with_name("build_userspace.sh")
    print("Prepared unqualified userspace sources. Next command (Linux):")
    print(shlex.join(["sh", str(builder.resolve()), str(args.destination.resolve())]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
