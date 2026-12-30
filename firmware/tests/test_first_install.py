# SPDX-License-Identifier: GPL-2.0-only
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
from assemble import squash
from boot_template import personalize, render
from install import HEALTH
from inventory import BOOT, FIXED, GUARD, READONLY, OBSERVE, parse_report
from test_boot_metadata import sample
from update_transaction import padded_sha


def report(after=False):
    fields = ["00000000-0000-0000-0000-000000000041", "02:00:00:00:00:41", "34"]
    for name, index in {**FIXED, **({"cudy66_data": 0} if after else {})}.items():
        cap = {"rootfs1": 23998464, "bootfs1": 4698112, "bootfs2": 3555328,
               "rootfs2": 24506368, "cudy66_data": 4317184}.get(name, 126976)
        kind = "static" if name.startswith(("bootfs", "metadata", "uboot")) else "dynamic"
        size = 3546052 if name == "bootfs1" else cap
        digest = BOOT if name == "bootfs1" else "a"*64
        fields.append(f"{name} /dev/ubi0_{index} {kind} {cap} {size} {digest}")
    for index, name in enumerate(("loader", "bdinfo"), 1):
        fields.append(f"{name} /dev/mtd{index} raw 262144 262144 " + "a"*64)
    return ("\n".join(fields) + "\n").encode()


class FirstInstall(unittest.TestCase):
    def test_new_and_returned_boards_are_distinct(self):
        for after in (True, False):
            self.assertEqual(parse_report(report(after), after)["firmware"], "2.3.12")
            with self.assertRaises(ValueError):
                parse_report(report(after), not after)

    def test_unexpected_volume_layout_and_wrong_stock_are_refused(self):
        for before, after in [(b"rootfs2 /dev/ubi0_6", b"rootfs2 /dev/ubi0_4"),
                              (b"24506368", b"24379392"), (b"\n34\n", b"\n33\n"),
                              (BOOT.encode(), b"0"*64), (b"/dev/mtd2", b"/dev/mtd1")]:
            with self.assertRaises(ValueError):
                parse_report(report().replace(before, after))

    def test_init_checks_length_and_identity(self):
        first = sample()
        second = sample()[:272]
        original = b"kernel" + render() + b"end"
        bound = personalize(original, (first, second), "f"*64)
        self.assertEqual(len(original), len(bound))
        self.assertNotIn(b"WR3600-R77-SHA256", bound)
        with self.assertRaises(ValueError):
            personalize(original*2, (first, first), "f"*64)
        with self.assertRaises(ValueError):
            personalize(original, (first, first[:-1050]), "f"*64)
        with self.assertRaises(ValueError):
            padded_sha(b"too long", 2)

    def test_shell_syntax(self):
        for script in (GUARD+READONLY+OBSERVE, HEALTH, render().decode()):
            subprocess.run(["sh", "-n"], input=script, text=True, check=True)

    @unittest.skipUnless((Path(__file__).resolve().parents[1] / "payload/mksquashfs4").is_file(),
                         "requires release payload")
    def test_private_umask_preserves_squashfs_file_modes(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            root = tmp/"root"
            root.mkdir()
            (root/"sample").write_bytes(b"sample")
            (root/"sample").chmod(0o644)
            previous = os.umask(0o077)
            try:
                self.assertEqual(squash(tmp, root, tmp/"mini.sqfs")[:4], b"hsqs")
            finally:
                os.umask(previous)
