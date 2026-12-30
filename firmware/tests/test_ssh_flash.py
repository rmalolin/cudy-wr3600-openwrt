import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
from test_update_transaction import fixture
from ssh_flash import SshConnection, update_over_ssh

RUN = subprocess.run
MAC = "02:00:00:00:00:31"
MOUNTS = (b"overlayfs:/overlay / overlay ro,upperdir=/overlay/upper 0 0\n"
          b"tmpfs /tmp tmpfs rw 0 0\n/dev/ubi0_21 /overlay ubifs ro,noatime 0 0\n"
          b"ubi:data /data ubifs ro,relatime 0 0\n")
HELPER = br'''#!/usr/bin/env python3
from pathlib import Path
import json,sys
base=Path(__file__).resolve().parents[2]
if sys.argv[1:] == ["--list"]:
 print("ubiupdatevol");sys.exit(0)
if sys.argv[1:] == ["sync"]:sys.exit(0)
assert sys.argv[1] == "ubiupdatevol"
node,image=map(Path,sys.argv[2:])
with (base/"writes.jsonl").open("a") as out:out.write(json.dumps(node.name)+"\n")
data=image.read_bytes()
if (base/"interrupt").exists():node.write_bytes(data[:len(data)//2]);sys.exit(7)
name=(base/"sys/class/ubi"/node.name/"name").read_text().strip()
if name.startswith("rootfs"):data=data.ljust(512,b"\xff")
if (base/"corrupt-write").exists():data=bytes([data[0]^1])+data[1:]
node.write_bytes(data)
(base/"sys/class/ubi"/node.name/"data_bytes").write_text(str(len(data)))
'''
compile(HELPER, "fake-busybox", "exec")


class ShellRouter:
    def __init__(self, root, factory=1):
        self.root = root
        self.inventory, self.copies, self.manifest, self.boot, self.image, self.original = fixture(factory)
        self.manifest.update(device_mac=MAC, installer_busybox_sha256=hashlib.sha256(HELPER).hexdigest())
        self.calls = []
        self.bad_upload = False
        self.tamper_helper = False
        self.put("proc/device-tree/model", b"Broadcom BCM96764/R77\0")
        self.put("proc/cmdline", f"root=/dev/ubiblock0_{4 if factory == 1 else 6} console=ttyS0\n".encode())
        self.put("proc/mounts", MOUNTS)
        self.put("sys/class/net/br-lan/address", (MAC + "\n").encode())
        self.put("bin/uname", b"#!/bin/sh\necho 4.19.294\n", 0o755)
        (root / "tmp").mkdir()
        for volume in self.inventory["volumes"]:
            self.put(volume["node"].lstrip("/"), self.original[volume["node"]])
            if "/ubi" not in volume["node"]:continue
            prefix = "sys/class/ubi/" + Path(volume["node"]).name + "/"
            for key, value in {"name":volume["name"], "type":volume["kind"],
                               "reserved_ebs":1, "usable_eb_size":volume["capacity"],
                               "data_bytes":len(self.original[volume["node"]])}.items():
                self.put(prefix + key, str(value).encode())

    def put(self, name, data, mode=0o600):
        if name in ("proc/cmdline", "proc/mounts"):
            data = data.replace(b"/dev/", str(self.root / "dev").encode() + b"/")
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode)

    def run(self, command, *, input, capture_output, timeout):
        self.calls.append(command)
        words = shlex.split(command[-1])
        if words[:2] != ["sh", "-c"]:raise AssertionError("expected one quoted remote shell program")
        script = words[2]
        if self.tamper_helper and "/busybox ubiupdatevol " in script:
            marker = shlex.quote(str(self.root / "unverified-helper-executed"))
            self.put("tmp/cudy-update.lock/busybox", ("#!/bin/sh\ntouch " + marker + "\n").encode(), 0o700)
        if self.bad_upload and "cat >" in script and "bootfs.image" in script:
            input = input[:-1] + bytes([input[-1] ^ 1])
        for prefix in ("/dev/", "/sys/", "/proc/"):
            script = script.replace(prefix, str(self.root) + prefix)
        script = script.replace("/tmp/cudy-update.lock", str(self.root / "tmp/cudy-update.lock"))
        script = script.replace("test -c ", "test -f ")
        env = {**os.environ, "PATH":str(self.root / "bin") + ":" + os.environ["PATH"]}
        return RUN(["sh", "-c", script], input=input, capture_output=True, timeout=timeout, env=env)

    def connection(self):
        key, known = self.root / "client-key", self.root / "known-hosts"
        key.touch();known.touch()
        return SshConnection("192.168.50.1", "192.168.50.20", key, known)

    def update(self):
        with patch("ssh_flash.subprocess.run", side_effect=self.run):
            return update_over_ssh(self.connection(), self.inventory, self.copies,
                                   self.manifest, self.boot, self.image, HELPER)

    def writes(self):
        path = self.root / "writes.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def protected_unchanged(self, test):
        target = 3 - self.manifest["factory_committed"]
        for volume in self.inventory["volumes"]:
            if volume["name"] in (f"bootfs{target}", f"rootfs{target}"):continue
            test.assertEqual((self.root / volume["node"].lstrip("/")).read_bytes(), self.original[volume["node"]])


class SshConnectionTests(unittest.TestCase):
    def test_busy_flash_gets_a_bounded_minute_without_ssh_replies(self):
        with tempfile.TemporaryDirectory() as directory:
            key, known = Path(directory) / "key", Path(directory) / "known"
            key.touch();known.touch()
            command = SshConnection("192.168.50.1", "192.168.50.20", key, known).command()
            options = dict(word.split("=", 1) for word in command if "=" in word)
            silence = int(options["ServerAliveInterval"]) * int(options["ServerAliveCountMax"])
            self.assertGreaterEqual(silence, 60)
            self.assertLessEqual(silence, 180)
            self.assertEqual(options["StrictHostKeyChecking"], "yes")
            self.assertEqual(options["BindAddress"], "192.168.50.20")


@unittest.skipUnless(os.name == "posix", "executes remote shell against a local fake flash tree")
class SshFlashTests(unittest.TestCase):
    def test_both_slot_layouts_write_verified_pair_and_remove_ram_staging(self):
        for factory in (1, 2):
            with self.subTest(factory=factory), tempfile.TemporaryDirectory() as directory:
                router = ShellRouter(Path(directory), factory)
                receipt = router.update()
                target = 3 - factory
                expected = [Path(v["node"]).name for name in (f"rootfs{target}", f"bootfs{target}")
                            for v in router.inventory["volumes"] if v["name"] == name]
                self.assertEqual(router.writes(), expected)
                self.assertTrue(receipt["readback_verified"])
                self.assertFalse(receipt["metadata_changed"])
                self.assertFalse((router.root / "tmp/cudy-update.lock").exists())
                router.protected_unchanged(self)
                self.assertTrue(all("BindAddress=192.168.50.20" in call and
                                    "StrictHostKeyChecking=yes" in call and
                                    "GlobalKnownHostsFile=none" in call for call in router.calls))

    def test_bad_remote_identity_or_running_root_never_writes_flash(self):
        for change in ("mac", "kernel", "model", "running-root", "mounted-target", "missing-mounts", "calibration"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                router = ShellRouter(Path(directory))
                if change == "mac":router.put("sys/class/net/br-lan/address", b"00:11:22:33:44:55\n")
                elif change == "kernel":router.put("bin/uname", b"#!/bin/sh\necho 6.6.162-cudy-current\n", 0o755)
                elif change == "model":router.put("proc/device-tree/model", b"another board\0")
                elif change == "running-root":router.put("proc/cmdline", b"root=/dev/ubiblock0_6 console=ttyS0\n")
                elif change == "mounted-target":router.put("proc/mounts", MOUNTS + b"/dev/ubiblock0_6 /mnt squashfs ro 0 0\n")
                elif change == "missing-mounts":(router.root / "proc/mounts").unlink()
                else:router.put(router.inventory["volumes"][-1]["node"].lstrip("/"), b"foreign calibration")
                with self.assertRaises((OSError, ValueError)):router.update()
                self.assertFalse(router.writes())
                if change != "calibration":router.protected_unchanged(self)

    def test_corrupt_second_upload_is_rejected_before_first_flash_write(self):
        with tempfile.TemporaryDirectory() as directory:
            router = ShellRouter(Path(directory));router.bad_upload = True
            with self.assertRaises((OSError, ValueError)):router.update()
            self.assertFalse(router.writes());router.protected_unchanged(self)

    def test_staging_requires_an_actual_tmpfs_mount(self):
        for mount in (b"", b"/dev/ubi0_10 /tmp ubifs ro 0 0\n"):
            with self.subTest(mount=mount), tempfile.TemporaryDirectory() as directory:
                router = ShellRouter(Path(directory));router.put("proc/mounts", MOUNTS.replace(b"tmpfs /tmp tmpfs rw 0 0\n", mount))
                with self.assertRaises(OSError):router.update()
                self.assertFalse(router.writes())
                self.assertFalse((router.root / "tmp/cudy-update.lock").exists())
                router.protected_unchanged(self)

    def test_factory_filesystems_must_be_readonly(self):
        for old, new in ((b"/ overlay ro,", b"/ overlay rw,"),
                         (b"/overlay ubifs ro,", b"/overlay ubifs rw,"),
                         (b"/data ubifs ro,", b"/data ubifs rw,")):
            with self.subTest(mount=old), tempfile.TemporaryDirectory() as directory:
                router = ShellRouter(Path(directory));router.put("proc/mounts", MOUNTS.replace(old, new))
                with self.assertRaises(OSError):router.update()
                self.assertFalse(router.writes())
                self.assertFalse((router.root / "tmp/cudy-update.lock").exists())
                router.protected_unchanged(self)

    def test_interrupted_or_corrupt_flash_cannot_return_boot_permission(self):
        for fault in ("interrupt", "corrupt-write"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                router = ShellRouter(Path(directory));(router.root / fault).touch()
                with self.assertRaises((OSError, ValueError)):router.update()
                self.assertEqual(len(router.writes()), 1)
                router.protected_unchanged(self)

    def test_bad_local_inputs_and_helper_stop_before_ssh(self):
        for change in ("image", "helper", "mac"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                router = ShellRouter(Path(directory))
                if change == "image":router.image += b"bad"
                elif change == "helper":router.manifest["installer_busybox_sha256"] = "0" * 64
                else:router.manifest["device_mac"] = "bad; echo injected"
                with self.assertRaises(ValueError):router.update()
                self.assertFalse(router.calls)

    def test_existing_staging_lock_is_not_reused_or_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            router = ShellRouter(Path(directory));lock = router.root / "tmp/cudy-update.lock"
            lock.mkdir();(lock / "owner").write_text("another transaction")
            with self.assertRaises(OSError):router.update()
            self.assertFalse(router.writes())
            self.assertEqual((lock / "owner").read_text(), "another transaction")

    def test_changed_helper_is_rejected_before_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            router = ShellRouter(Path(directory));router.tamper_helper = True
            with self.assertRaises((OSError, ValueError)):router.update()
            self.assertFalse((router.root / "unverified-helper-executed").exists())
            self.assertFalse(router.writes())
            router.protected_unchanged(self)
