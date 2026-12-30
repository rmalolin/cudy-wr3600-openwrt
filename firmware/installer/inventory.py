# SPDX-License-Identifier: GPL-2.0-only
"""Pinned factory profile. A probe only reads the user's authorized router."""
import json
from pathlib import Path
import re
import shlex
import subprocess

from assemble import require, write
from boot_metadata import inspect_copies
from update_transaction import MODEL, padded_sha, sha

BOOT = "9e571f73d068ac53f830bbe8f1a659008e87160f6168853619834b50796e6cdc"
ROOT = "b9e0b7ec068ac1938d01c15e6a0510f5722a63e0b535c8aa212c05c1d2fb1527"
ROOT_BYTES = 22855680
BOOTSTATE = "429aa36cdcdf21d2d2d24d5e816717606d51032797ca49e1b42a63b5449f8594"
SLOTS = ("metadata1", "metadata2", "bootfs1", "rootfs1", "bootfs2", "rootfs2", "uboot1", "uboot2")
FIXED = dict(zip(SLOTS, range(1, 9)), data=10, defaults=11, rootfs_data=21)
GUARD = r"""
test "$(id -u)" = 0
test "$(uname -r)" = 4.19.294
test "$(tr -d '\000' < /proc/device-tree/model)" = 'Broadcom BCM96764/R77'
grep -qx "DISTRIB_REVISION='2.3.12'" /etc/openwrt_release
grep -Eq '(^| )root=/dev/ubiblock0_4( |$)' /proc/cmdline
grep -Eq '^mtd1: 00200000 00020000 "loader"$' /proc/mtd
grep -Eq '^mtd2: 00040000 00020000 "bdinfo"$' /proc/mtd
grep -Eq '^[^ ]+ /tmp tmpfs ' /proc/mounts
test ! -e /tmp/cudy-update.lock
""" + "echo '" + BOOTSTATE + "  /bin/bcm_bootstate' | sha256sum -c - >/dev/null\n"
READONLY = r"""
grep -Eq '^[^ ]+ / overlay ro(,| )' /proc/mounts
awk '$3 == "ubifs" && $4 ~ /^rw(,|$)/ { rw=1 } END { exit rw }' /proc/mounts
"""
OBSERVE = r"""
cat /proc/sys/kernel/random/boot_id
cat /sys/class/net/br-lan/address
cat /sys/class/ubi/ubi0/avail_eraseblocks
for path in /sys/class/ubi/ubi0_*; do
    test "$(cat "$path/corrupted")" = 0
    test "$(cat "$path/upd_marker")" = 0
    node="/dev/${path##*/}"
    cap=$(( $(cat "$path/reserved_ebs") * $(cat "$path/usable_eb_size") ))
    digest=$(sha256sum "$node")
    printf '%s %s %s %s %s %s\n' "$(cat "$path/name")" "$node" "$(cat "$path/type")" "$cap" "$(cat "$path/data_bytes")" "${digest%% *}"
done
for entry in 'mtd1 loader 2097152' 'mtd2 bdinfo 262144'; do
    set -- $entry
    digest=$(sha256sum "/dev/$1")
    printf '%s /dev/%s raw %s %s %s\n' "$2" "$1" "$3" "$3" "${digest%% *}"
done
"""


def remote(conn, script, timeout=240):
    command = conn.command() + ["sh -c " + shlex.quote("set -eu\numask 077\n" + script)]
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    if result.returncode:
        raise OSError(f"SSH or remote guard failed ({result.returncode}). Check Ethernet, pinned key, "
                      "stock 2.3.12 slot 1 and partition layout. Do not force the update.")
    return result.stdout


def parse_report(data, after_trial=False):
    boot, mac, free, *lines = data.decode("ascii").splitlines()
    require(re.fullmatch("[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}", boot), "invalid boot ID")
    require(re.fullmatch("([0-9a-f]{2}:){5}[0-9a-f]{2}", mac), "invalid LAN MAC")
    expected = dict(FIXED)
    if after_trial:
        expected["cudy66_data"] = 0
    else:
        require(int(free) >= 34, "need 34 free UBI eraseblocks for the new overlay")
    rows = {}
    for line in lines:
        name, node, kind, cap, size, checksum = line.split()
        require(name not in rows and re.fullmatch("[0-9a-f]{64}", checksum), "duplicate or bad digest")
        if name in ("loader", "bdinfo"):
            require(kind == "raw" and node == {"loader": "/dev/mtd1", "bdinfo": "/dev/mtd2"}[name],
                    "unexpected raw partition")
        else:
            require(name in expected and node == "/dev/ubi0_" + str(expected[name]), "unknown volume/layout")
            require(kind in ("dynamic", "static") and int(cap) % 126976 == 0, "unexpected UBI geometry")
        require(0 <= int(size) <= int(cap) <= 134217728, "invalid volume sizes")
        rows[name] = dict(name=name, node=node, kind=kind, capacity=int(cap),
                          data_bytes=int(size), sha256=checksum)
    require(set(rows) == set(expected) | {"loader", "bdinfo"}, "incomplete layout")
    for name in ("metadata1", "metadata2", "bootfs1", "bootfs2", "uboot1", "uboot2"):
        require(rows[name]["kind"] == "static", "expected static " + name)
    for name in ("rootfs1", "rootfs2"):
        require(rows[name]["kind"] == "dynamic", "expected dynamic " + name)
    require(rows["bootfs1"]["sha256"] == BOOT and rows["bootfs1"]["data_bytes"] == 3546052,
            "factory bootfs1 is not the official R77 2.3.12 build")
    require(rows["bootfs2"]["capacity"] >= 3555328 and rows["rootfs2"]["capacity"] == 24506368,
            "unsupported second slot size")
    require(rows["rootfs1"]["capacity"] >= ROOT_BYTES, "unexpected factory root size")
    if after_trial:
        require(rows["cudy66_data"]["kind"] == "dynamic" and rows["cudy66_data"]["capacity"] >= 4194304,
                "persistent overlay missing")
    return dict(model=MODEL, kernel="4.19.294", firmware="2.3.12", running_root_volume="/dev/ubi0_4",
                device_mac=mac, boot_id=boot, volumes=list(rows.values()))


def same_boot(inv):
    return GUARD + 'test "$(cat /proc/sys/kernel/random/boot_id)" = ' + inv["boot_id"] + '\n'


def read(conn, inv, v):
    node = v["node"]
    require(re.fullmatch(r"/dev/(ubi0_[0-9]+|mtd[12])", node), "invalid volume node")
    b = remote(conn, same_boot(inv) + "cat " + node + "\n")
    require(len(b) == v["data_bytes"] and sha(b) == v["sha256"], "snapshot changed: " + v["name"])
    return b


def observe(conn, after_trial=False, frozen=False):
    inv = parse_report(remote(conn, GUARD + (READONLY if frozen else "") + OBSERVE), after_trial)
    v = {item["name"]: item for item in inv["volumes"]}
    root = read(conn, inv, v["rootfs1"])
    require(sha(root[:ROOT_BYTES]) == ROOT and padded_sha(root[:ROOT_BYTES], len(root)) == sha(root),
            "factory rootfs1 does not match R77 2.3.12")
    pair = tuple(read(conn, inv, v[name]) for name in ("metadata1", "metadata2"))
    state = inspect_copies(*pair)
    require(state["valid"] == [1, 2] and state["committed"] == 1,
            "both slots must be valid and factory slot 1 committed")
    return inv, pair


def freeze_and_backup(conn, inv, folder, after_trial):
    folder.mkdir(mode=0o700)
    remote(conn, same_boot(inv) + "sync\nmount -o remount,ro /data\n"
           "mount -o remount,ro /\nmount -o remount,ro /overlay\n" + READONLY)
    frozen, copies = observe(conn, after_trial, frozen=True)
    require(frozen["boot_id"] == inv["boot_id"], "boot changed during freeze")
    print("Copying all logical volumes, bootloaders and board data. Keep this backup private.", flush=True)
    for v in frozen["volumes"]:
        data = read(conn, frozen, v)
        path = folder / (v["name"] + ".bin")
        write(path, data)
        require(sha(path.read_bytes()) == v["sha256"], "local backup mismatch")
    write(folder / "inventory.json", json.dumps(frozen, indent=2).encode())
    return frozen, copies
