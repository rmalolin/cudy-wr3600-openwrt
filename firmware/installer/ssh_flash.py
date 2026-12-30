#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Internal factory-SSH writer. No CLI, boot activation or metadata writes.

Inputs must come from fresh device inspection and a trusted local build manifest.
On failure RAM staging stays locked for inspection; no automatic retry or rollback.
"""
from dataclasses import dataclass
import hashlib
import ipaddress
from pathlib import Path
import re
import secrets
import shlex
import subprocess

from update_transaction import plan_update, write_verified_pair

LOCK = "/tmp/cudy-update.lock"


@dataclass(frozen=True)
class SshConnection:
    host: str
    source_address: str
    key: Path
    known_hosts: Path
    port: int = 2222

    def command(self):
        addresses = [ipaddress.IPv4Address(value) for value in (self.host, self.source_address)]
        if any(not address.is_private or address.is_loopback or address.is_unspecified
               or address.is_multicast for address in addresses) or addresses[0] == addresses[1]:
            raise ValueError("distinct private Ethernet IPv4 addresses required")
        if not 1 <= self.port <= 65535 or not self.key.is_file() or not self.known_hosts.is_file():
            raise ValueError("invalid SSH port or missing pinned credentials")
        return ["ssh", "-T", "-F", "none", "-p", str(self.port),
                "-o", "BindAddress=" + self.source_address,
                "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
                "-o", "GlobalKnownHostsFile=none",
                "-o", "UserKnownHostsFile=" + str(self.known_hosts.resolve()),
                "-o", "ConnectTimeout=5", "-o", "ServerAliveInterval=5",
                # NAND writes can block factory SSH replies beyond ten seconds.
                "-o", "ServerAliveCountMax=12", "-i", str(self.key.resolve()),
                "root@" + self.host]


def _hash_check(node, digest):
    return "sha256sum -c - >/dev/null <<'HASHES'\n" + digest + "  " + node + "\nHASHES\n"


class _SshFlash:
    def __init__(self, connection, inventory, manifest, plan):
        self.command = connection.command()
        self.volumes = {volume["node"]: volume for volume in inventory["volumes"]}
        self.named = {volume["name"]: volume for volume in inventory["volumes"]}
        self.plan = plan
        self.token = secrets.token_hex(16)
        self.mac = manifest["device_mac"]
        self.helper_sha = manifest["installer_busybox_sha256"]
        for volume in self.volumes.values():
            capacity = volume["capacity"]
            if type(capacity) is not int or not 0 < capacity <= 512 * 1024 * 1024:
                raise ValueError("invalid examined volume capacity")
        self.staged = {node:(LOCK + "/" + name, payload, digest)
                       for (node, payload, digest), name in zip(plan.writes, ("rootfs.image", "bootfs.image"))}

    def remote(self, script, payload=b""):
        result = subprocess.run(self.command + ["sh -c " + shlex.quote("set -eu\numask 077\n" + script)],
                                input=payload, capture_output=True, timeout=180)
        if result.returncode:
            raise OSError("SSH update operation failed; flash activation prohibited (exit " + str(result.returncode) + ")")
        return result.stdout

    def guard(self):
        factory = self.named[f"rootfs{self.plan.factory_slot}"]["node"]
        target = self.named[f"rootfs{self.plan.target_slot}"]
        block = factory.replace("/dev/ubi0_", "/dev/ubiblock0_")
        target_block = target["node"].replace("/dev/ubi0_", "/dev/ubiblock0_")
        mounted = "^(" + "|".join((target["node"], target_block, "ubi0:" + target["name"])) + ") "
        return ("test \"$(uname -r)\" = 4.19.294\n"
                "test \"$(cat /sys/class/net/br-lan/address)\" = " + shlex.quote(self.mac) + "\n"
                "test \"$(tr -d '\\000' < /proc/device-tree/model)\" = 'Broadcom BCM96764/R77'\n"
                "grep -Eq " + shlex.quote("(^| )root=" + block + "( |$)") + " /proc/cmdline\n"
                "mount_status=0\ngrep -Eq " + shlex.quote(mounted) + " /proc/mounts || mount_status=$?\n"
                "test \"$mount_status\" -eq 1\n" +
                "grep -Eq '^[^ ]+ /tmp tmpfs ' /proc/mounts\n" +
                "grep -Eq '^[^ ]+ / overlay ro(,| )' /proc/mounts\n" +
                "awk '$3 == \"ubifs\" && $4 ~ /^rw(,|$)/ { writable=1 } END { exit writable }' /proc/mounts\n" +
                _hash_check(self.named["bdinfo"]["node"], self.named["bdinfo"]["sha256"]))

    def session(self):
        return self.guard() + "test \"$(cat " + LOCK + "/owner)\" = " + self.token + "\n"

    def volume_guard(self, node):
        volume = self.volumes[node]
        result = "test -c " + node + "\ntest \"$(readlink -f " + node + ")\" = " + node + "\n"
        if node.startswith("/dev/ubi0_"):
            base = "/sys/class/ubi/" + Path(node).name + "/"
            result += "test \"$(cat " + base + "name)\" = " + shlex.quote(volume["name"]) + "\n"
            result += "test \"$(cat " + base + "type)\" = " + shlex.quote(volume["kind"]) + "\n"
            result += "test \"$(( $(cat " + base + "reserved_ebs) * $(cat " + base + "usable_eb_size) ))\" -eq " + str(volume["capacity"]) + "\n"
        return result

    def stage(self, helper, helper_sha):
        needed = len(helper) + sum(len(payload) for _, payload, _ in self.staged.values()) + 1048576
        self.remote(self.guard() + "test \"$(df -Pk /tmp | awk 'NR==2 {print $4}')\" -ge " + str((needed + 1023) // 1024) +
                    "\nmkdir " + LOCK + "\nprintf '%s\\n' " + self.token + " > " + LOCK + "/owner\n")
        files = [(LOCK + "/busybox", helper, helper_sha)]
        files += [(path, payload, hashlib.sha256(payload).hexdigest()) for path, payload, _ in self.staged.values()]
        for path, payload, digest in files:
            self.remote(self.session() + "test ! -e " + path + "\ncat > " + path + "\n", payload)
            self.remote(self.session() + _hash_check(path, digest))
        self.remote(self.session() + "chmod 700 " + LOCK + "/busybox\n"
                    "applets=\"$(" + LOCK + "/busybox --list)\"\nprintf '%s\\n' \"$applets\" | grep -qx ubiupdatevol\n")

    def read(self, node):
        if node not in self.volumes:
            raise ValueError("read outside examined inventory")
        capacity = self.volumes[node]["capacity"]
        data = self.remote(self.session() + self.volume_guard(node) + "dd if=" + node +
                           " bs=65536 count=" + str((capacity + 65535) // 65536) + "\n")
        if len(data) > capacity:
            raise ValueError("flash read exceeds examined capacity")
        return data

    def write(self, node, payload):
        if node not in self.staged or payload != self.staged[node][1]:
            raise ValueError("write outside verified OpenWrt image pair")
        path, _, _ = self.staged[node]
        checks = _hash_check(LOCK + "/busybox", self.helper_sha)
        checks += _hash_check(path, hashlib.sha256(payload).hexdigest())
        checks += _hash_check(node, dict(self.plan.before)[node])
        checks += "".join(_hash_check(protected, digest) for protected, digest in self.plan.protected)
        self.remote(self.session() + self.volume_guard(node) + checks +
                    LOCK + "/busybox ubiupdatevol " + node + " " + path + "\n" + LOCK + "/busybox sync\n")

    def cleanup(self):
        self.remote(self.session() + "rm " + LOCK + "/rootfs.image " + LOCK + "/bootfs.image " +
                    LOCK + "/busybox " + LOCK + "/owner\nrmdir " + LOCK + "\n")


def update_over_ssh(connection, inventory, metadata, manifest, boot, root, helper):
    plan = plan_update(inventory, metadata, manifest, boot, root)
    mac = manifest.get("device_mac", "")
    helper_sha = manifest.get("installer_busybox_sha256", "")
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
        raise ValueError("missing trusted device MAC binding")
    if not helper or not re.fullmatch(r"[0-9a-f]{64}", helper_sha) or hashlib.sha256(helper).hexdigest() != helper_sha:
        raise ValueError("installer BusyBox does not match trusted build manifest")
    transport = _SshFlash(connection, inventory, manifest, plan)
    transport.stage(helper, helper_sha)
    receipt = write_verified_pair(plan, transport.read, transport.write)
    transport.cleanup()
    return receipt
