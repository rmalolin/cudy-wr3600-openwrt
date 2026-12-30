#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""R77 first install. Every flash operation is explicit and requires verified snapshots."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys

from assemble import (KERNEL, PAYLOAD, build, local_password, require, run,
                      verify_payload, write)
from inventory import (READONLY, freeze_and_backup, observe, remote, same_boot)
from metadata_transaction import write_verified_metadata
from ssh_flash import SshConnection, _SshFlash, _hash_check, update_over_ssh
from trial41 import make_trial_plan
from update_transaction import plan_update, sha

LAN = "192.168.1.1"
HEALTH = r"""
test "$(uname -r)" = 6.6.162-cudy-current
grep -qx CUDY_BUILD=41 /etc/cudy-release
grep -qx CUDY_MODEL=WR3600-V1.0 /etc/cudy-release
grep -Eq '(^| )root=/dev/ubiblock0_6( |$)' /proc/cmdline
grep -Eq '^overlayfs:/overlay / overlay rw,[^ ]*upperdir=/overlay/cudy25/upper(,| )' /proc/mounts
test "$(cat /sys/class/ubi/ubi0_0/name)" = cudy66_data
test "$(cat /sys/class/ubi/ubi0_5/name)" = bootfs2
test "$(cat /sys/class/ubi/ubi0_6/name)" = rootfs2
test "$(( $(cat /proc/sys/kernel/tainted) & 128 ))" -eq 0
dmesg | grep -Fq 'cudy: userspace health ACK accepted'
ubus -t 5 call network.interface.lan status | grep -q '"up": true'
test -d /sys/class/net/wl0
test -d /sys/class/net/wl1
pidof uhttpd >/dev/null
sha256sum -c /etc/cudy-board.sha256 >/dev/null
"""


def confirmed(prompt, word):
    require(sys.stdin.isatty() and input(prompt + " Type " + word + ": ") == word, "cancelled")


def checked_manifest(folder):
    m = json.loads((folder / "manifest.json").read_text())
    require(m["candidate"] == 41 and m["openwrt_slot"] == 2 and m["factory_committed"] == 1,
            "unexpected target")
    return m


def verified_plan(conn, folder, m, after_trial, frozen=None):
    inv, pair = observe(conn, after_trial) if frozen is None else frozen
    boot = (folder / "bootfs.itb").read_bytes()
    root = (folder / "rootfs.sqfs").read_bytes()
    require(m["device_mac"] == inv["device_mac"], "LAN identity changed")
    require(list(map(sha, pair)) == m["factory_metadata_sha256"], "boot metadata changed")
    v = {item["name"]: item for item in inv["volumes"]}
    require({name: v[name]["sha256"] for name in ("loader", "uboot1", "uboot2")}
            == m["bootloader_sha256"], "bootloader changed")
    plan_update(inv, pair, m, boot, root)
    if after_trial:
        make_trial_plan(inv, pair, m, boot, root)
    return inv, pair, boot, root


def record(folder, name, data):
    write(folder / name, json.dumps(data, indent=2).encode())


def reboot(conn, guard):
    # The router drops SSH at reboot. Obtain a positive guard receipt before disconnection.
    token = secrets.token_hex(16)
    script = guard + "sync\nprintf '%s\\n' " + token + "\n/sbin/reboot\n"
    result = subprocess.run(conn.command() + ["sh -c " + shlex.quote("set -eu\n" + script)],
                            capture_output=True, timeout=90)
    require(token.encode() in result.stdout.splitlines() and result.returncode in (0, 255),
            "reboot not confirmed. Inspect current boot state before continuing.")


def install(conn, folder, commit):
    verify_payload()
    m = checked_manifest(folder)
    marker = "commit" if commit else "trial"
    helper = (PAYLOAD / "busybox").read_bytes()
    require(sha(helper) == m["installer_busybox_sha256"], "installer helper mismatch")
    if commit:
        report = json.loads((folder / "health.json").read_text())
        require(report == {"manifest": sha((folder / "manifest.json").read_bytes()), "ack": True},
                "missing successful trial for these exact images")
    inv, _, _, _ = verified_plan(conn, folder, m, commit)
    backup = folder / ("backup-" + marker)
    require(not backup.exists() and not (folder / (marker + ".json")).exists(), "stage already started")
    if commit:
        confirmed("Make tested slot 2 permanent? This updates both boot metadata copies.", "COMMIT-41")
    else:
        confirmed("After backup, replace both inactive slot 2 volumes and boot once?", "TRIAL-41")
    print("Freezing factory filesystems. Keep power and Ethernet connected.", flush=True)
    frozen = freeze_and_backup(conn, inv, backup, commit)
    inv, pair, boot, root = verified_plan(conn, folder, m, commit, frozen)
    guard = same_boot(inv) + READONLY
    if not commit:
        print("Writing rootfs2, then bootfs2. Verifying every protected volume.", flush=True)
        result = update_over_ssh(conn, inv, pair, m, boot, root, helper)
        require(result["boot_switch_permitted"], "image readback failed")
        guard += _hash_check("/dev/ubi0_5", m["bootfs_sha256"])
        guard += _hash_check("/dev/ubi0_6", m["rootfs_full_volume_sha256"])
        guard += "/bin/bcm_bootstate 8\n"
        for idx, digest in enumerate(m["factory_metadata_sha256"], 1):
            guard += _hash_check("/dev/ubi0_" + str(idx), digest)
    else:
        plan, change = make_trial_plan(inv, pair, m, boot, root)
        require([n for n, _, _ in change.writes] == ["/dev/ubi0_2", "/dev/ubi0_1"],
                "unexpected metadata targets")
        transport = _SshFlash(conn, inv, m, plan)
        transport.stage(helper, sha(helper))
        result = write_verified_metadata(change, transport.read, transport.write)
        transport.cleanup()
        for node, _, digest in change.writes:
            guard += _hash_check(node, digest)
    record(folder, marker + ".json", result)
    reboot(conn, guard)
    print("Readback passed. Reboot requested. Next: " + ("verify" if commit else "check"))


def health(conn, folder, final):
    m = checked_manifest(folder)
    receipt = json.loads((folder / ("commit.json" if final else "trial.json")).read_text())
    require(receipt["readback_verified"], "missing flash receipt")
    guard = HEALTH + _hash_check("/dev/mtd1", m["board_data_sha256"])
    guard += _hash_check("/dev/ubi0_5", m["bootfs_sha256"])
    guard += _hash_check("/dev/ubi0_6", m["rootfs_full_volume_sha256"])
    from boot_metadata import prepare_committed
    for index, expected in enumerate(m["factory_metadata_sha256"], 1):
        old = (folder / "backup-trial" / ("metadata%d.bin" % index)).read_bytes()
        require(sha(old) == expected, "local metadata backup changed")
        guard += _hash_check("/dev/ubi0_" + str(index), sha(prepare_committed(old, 2 if final else 1)))
    remote(conn, guard)
    print("Build 41: correct board, rootfs, FIT, metadata, LAN, LuCI, persistent overlay, radios and health ACK.")
    if final:
        print("Permanent boot confirmed.")
        return
    confirmed("If LuCI and LAN work, reboot to factory slot 1 for the final decision?", "RETURN")
    record(folder, "health.json", {"manifest": sha((folder / "manifest.json").read_bytes()), "ack": True})
    reboot(conn, guard)
    print("Factory reboot requested. To keep factory firmware, stop here.")


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("probe", "prepare", "trial", "check", "commit", "verify"))
    cli.add_argument("--work", type=Path, default=Path.home() / "wr3600-private")
    cli.add_argument("--host", default=LAN, help="factory IP")
    cli.add_argument("--source", required=True, help="computer Ethernet IPv4 address")
    cli.add_argument("--key", required=True, type=Path, help="your existing SSH client key")
    cli.add_argument("--known-hosts", type=Path, default=Path.home()/".ssh/known_hosts")
    cli.add_argument("--port", type=int, default=2222, help="stock SSH port")
    cli.add_argument("--oem", type=Path, help="original 2.3.16 ZIP, for prepare only")
    args = cli.parse_args()
    folder = args.work.expanduser().resolve()
    if args.action in ("check", "verify"):
        conn = SshConnection(LAN, args.source, args.key, folder/"known_hosts", 22)
        health(conn, folder, args.action == "verify")
        return
    conn = SshConnection(args.host, args.source, args.key, args.known_hosts, args.port)
    if args.action in ("trial", "commit"):
        install(conn, folder, args.action == "commit")
        return
    inv, pair = observe(conn)
    print("Compatible R77, factory 2.3.12 slot 1, dual metadata, second slot and overlay space verified.")
    if args.action == "probe":
        return
    require(args.oem is not None and args.oem.is_file(), "provide --oem with the official 2.3.16 ZIP")
    require(not folder.exists(), "specify a new --work directory")
    public = b" ".join(run("ssh-keygen", "-y", "-f", args.key).split()[:2])
    require(public.startswith(b"ssh-ed25519 "), "use an authorized Ed25519 client key")
    m = build(folder, inv, pair, args.oem.resolve(), public, local_password())
    print("Local images verified: FIT %d B, SquashFS %d B. No changes on router." %
          (m["bootfs_bytes"], m["rootfs_bytes"]))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, EOFError) as exc:
        reason = "external utility failed" if isinstance(exc, subprocess.SubprocessError) else str(exc)
        sys.exit("Stopped: " + reason + ". If a flash step started, preserve the backup and inspect before retrying.")
