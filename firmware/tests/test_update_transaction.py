import hashlib
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
from boot_metadata import parse_metadata
from test_boot_metadata import sample
from update_transaction import plan_update, write_verified_pair


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fixture(factory):
    metadata = sample(f"COMMITTED={factory}\0VALID=1,2\0SEQ=1,0\0\0".encode())
    volumes, storage = [], {}
    names = ["metadata1", "metadata2", "bootfs1", "rootfs1", "bootfs2", "rootfs2",
             "uboot1", "uboot2", "defaults", "rootfs_data", "cudy66_data", "loader", "bdinfo"]
    for index, name in enumerate(names, 1):
        node = f"/dev/ubi0_{index}" if name not in ("loader", "bdinfo") else f"/dev/mtd{index}"
        data = metadata if name.startswith("metadata") else ("original " + name).encode()
        kind = "dynamic" if name.startswith("rootfs") else "static"
        if name.startswith("rootfs"):
            data = data.ljust(512, b"\xff")
        storage[node] = data
        volumes.append({"node": node, "name": name, "kind": kind,
                        "capacity": 512 if name.startswith(("rootfs", "bootfs")) else len(data), "sha256": sha(data)})
    target = 3 - factory
    boot = struct.pack(">10I", 0xd00dfeed, 72, 56, 72, 40, 17, 16, 0, 0, 16)
    boot += bytes(16) + struct.pack(">I", 1) + bytes(4) + struct.pack(">II", 2, 9)
    root = bytearray(112)
    struct.pack_into("<I", root, 0, 0x73717368)
    struct.pack_into("<I", root, 12, 262144)
    struct.pack_into("<HH", root, 20, 4, 18)
    struct.pack_into("<HH", root, 28, 4, 0)
    struct.pack_into("<Q", root, 40, len(root))
    root = bytes(root)
    inventory = {"model": "Cudy WR3600 V1.0", "firmware": "2.3.12", "kernel": "4.19.294", "volumes": volumes,
                 "running_root_volume": next(item["node"] for item in volumes if item["name"] == f"rootfs{factory}")}
    manifest = {"model": inventory["model"], "factory_committed": factory, "openwrt_slot": target,
                "bootfs_bytes": len(boot), "bootfs_sha256": sha(boot),
                "rootfs_bytes": len(root), "rootfs_sha256": sha(root),
                "rootfs_full_volume_sha256": sha(root.ljust(512, b"\xff"))}
    by_name = {v["name"]: v for v in volumes}
    manifest.update(target_boot_volume=by_name[f"bootfs{target}"]["node"],
                    target_root_volume=by_name[f"rootfs{target}"]["node"],
                    factory_root_volume=by_name[f"rootfs{factory}"]["node"],
                    factory_bootfs_sha256=by_name[f"bootfs{factory}"]["sha256"],
                    factory_rootfs_sha256=by_name[f"rootfs{factory}"]["sha256"],
                    board_data_sha256=by_name["bdinfo"]["sha256"])
    return inventory, (metadata, metadata), manifest, boot, root, storage


class FakeFlash:
    def __init__(self, storage, fault=None):
        self.storage = dict(storage)
        self.writes = []
        self.fault = fault

    def read(self, node):
        if self.fault == "initial-read" or (self.fault == "readback" and self.writes):
            raise OSError("simulated read failure")
        return self.storage[node]

    def write(self, node, payload):
        self.writes.append(node)
        if self.fault == "interrupted" or (self.fault == "boot-interrupted" and len(self.writes) == 2):
            self.storage[node] = payload[:len(payload) // 2]
            raise InterruptedError("simulated power loss during write")
        data = payload.ljust(512, b"\xff") if len(self.storage[node]) == 512 else payload
        self.storage[node] = bytes([data[0] ^ 1]) + data[1:] if self.fault == "corrupt-write" else data
        if self.fault == "root-changed-during-boot" and len(self.writes) == 2:
            self.storage[self.writes[0]] = b"root changed after its first readback"


class UpdateTransactionTests(unittest.TestCase):
    def test_one_mib_squashfs_requires_an_explicit_matching_trusted_profile(self):
        for factory in (1, 2):
            inventory, copies, manifest, boot, root, _ = fixture(factory)
            root = bytearray(root)
            struct.pack_into('<I', root, 12, 1048576)
            struct.pack_into('<HH', root, 20, 4, 20)
            root = bytes(root)
            manifest.update(rootfs_sha256=sha(root), rootfs_full_volume_sha256=sha(root.ljust(512, b'\xff')))
            with self.subTest(factory=factory), self.assertRaises(ValueError):
                plan_update(inventory, copies, manifest, boot, root)
            manifest['rootfs_block_bytes'] = 1048576
            self.assertEqual(plan_update(inventory, copies, manifest, boot, root).target_slot, 3 - factory)
            for block in (131072, 262144, 1048576.0, True):
                manifest['rootfs_block_bytes'] = block
                with self.subTest(factory=factory, block=block), self.assertRaises(ValueError):
                    plan_update(inventory, copies, manifest, boot, root)

    def test_both_factory_positions_write_only_other_slot_and_preserve_metadata(self):
        for factory in (1, 2):
            with self.subTest(factory=factory):
                inventory, copies, manifest, boot, root, original = fixture(factory)
                plan = plan_update(inventory, copies, manifest, boot, root)
                flash = FakeFlash(original)
                receipt = write_verified_pair(plan, flash.read, flash.write)
                target = 3 - factory
                expected = [next(v["node"] for v in inventory["volumes"] if v["name"] == name)
                            for name in (f"rootfs{target}", f"bootfs{target}")]
                self.assertEqual(flash.writes, expected)
                self.assertEqual(receipt["target_slot"], target)
                self.assertTrue(receipt["readback_verified"])
                for node in original.keys() - set(expected):
                    self.assertEqual(flash.storage[node], original[node])
                self.assertEqual(parse_metadata(copies[0])["committed"], factory)

    def test_bad_inputs_stop_before_writes(self):
        for change in ("model", "firmware", "kernel", "running", "metadata-crc", "metadata-disagree",
                       "alias", "raw-mtd-target", "wrong-volume-profile", "missing-calibration", "foreign-board",
                       "foreign-factory-image", "image-hash", "image-format", "slot", "space"):
            with self.subTest(change=change):
                inventory, copies, manifest, boot, root, original = fixture(1)
                flash = FakeFlash(original)
                if change == "model": inventory["model"] = "another router"
                elif change == "firmware": inventory["firmware"] = "2.5.40"
                elif change == "kernel": inventory["kernel"] = "6.6.162-cudy-current"
                elif change == "running": inventory["running_root_volume"] = inventory["volumes"][5]["node"]
                elif change == "metadata-crc": copies = (copies[0][:12] + b"X" + copies[0][13:], copies[1])
                elif change == "metadata-disagree": copies = (copies[0], fixture(2)[1][0])
                elif change == "alias": inventory["volumes"][4]["node"] = inventory["volumes"][2]["node"]
                elif change == "raw-mtd-target": inventory["volumes"][4]["node"] = "/dev/mtd99"; manifest["target_boot_volume"] = "/dev/mtd99"
                elif change == "wrong-volume-profile": manifest["target_root_volume"] = "/dev/ubi0_99"
                elif change == "missing-calibration": inventory["volumes"] = [v for v in inventory["volumes"] if v["name"] != "bdinfo"]
                elif change == "foreign-board": manifest["board_data_sha256"] = sha(b"another unit")
                elif change == "foreign-factory-image": manifest["factory_rootfs_sha256"] = sha(b"another factory image")
                elif change == "image-hash": root = root[:-1] + b"X"
                elif change == "image-format": root = b"nope" + root[4:]; manifest["rootfs_sha256"] = sha(root)
                elif change == "slot": manifest["openwrt_slot"] = 1
                elif change == "space": inventory["volumes"][5]["capacity"] = len(root) - 1
                with self.assertRaises(ValueError):
                    plan = plan_update(inventory, copies, manifest, boot, root)
                    write_verified_pair(plan, flash.read, flash.write)
                self.assertEqual(flash.writes, [])
                self.assertEqual(flash.storage, original)

    def test_io_failure_never_writes_factory_or_returns_boot_permission(self):
        for factory in (1, 2):
            for fault in ("initial-read", "readback", "interrupted", "boot-interrupted", "corrupt-write", "root-changed-during-boot"):
                with self.subTest(factory=factory, fault=fault):
                    inventory, copies, manifest, boot, root, original = fixture(factory)
                    plan = plan_update(inventory, copies, manifest, boot, root)
                    flash = FakeFlash(original, fault)
                    with self.assertRaises((OSError, ValueError)):
                        write_verified_pair(plan, flash.read, flash.write)
                    allowed = {v["node"] for v in inventory["volumes"] if v["name"] in (f"bootfs{3-factory}", f"rootfs{3-factory}")}
                    self.assertLessEqual(set(flash.writes), allowed)
                    expected_writes = 0 if fault == "initial-read" else 2 if fault in ("boot-interrupted", "root-changed-during-boot") else 1
                    self.assertEqual(len(flash.writes), expected_writes)
                    for node in original.keys() - allowed:
                        self.assertEqual(flash.storage[node], original[node])

    def test_changed_protected_volume_is_detected_after_readback(self):
        inventory, copies, manifest, boot, root, original = fixture(1)
        plan = plan_update(inventory, copies, manifest, boot, root)
        flash = FakeFlash(original)
        protected = inventory["volumes"][0]["node"]
        def external_change(node, payload):
            flash.write(node, payload)
            flash.storage[protected] = b"independent external mutation"
        with self.assertRaises(ValueError):
            write_verified_pair(plan, flash.read, external_change)
        self.assertNotIn(protected, flash.writes)
        self.assertEqual(len(flash.writes), 1)

    def test_unqualified_target_activation_is_rejected(self):
        inventory, _, manifest, boot, root, _ = fixture(1)
        metadata = sample(b"COMMITTED=1\0VALID=1,0\0SEQ=1,0\0\0")
        for volume in inventory["volumes"]:
            if volume["name"].startswith("metadata"):
                volume["sha256"] = sha(metadata)
        with self.assertRaisesRegex(ValueError, "target is not valid"):
            plan_update(inventory, (metadata, metadata), manifest, boot, root)

    def test_transport_header_checks_reject_well_hashed_wrong_formats(self):
        for change in ("fit-bounds", "truncated-fit", "squashfs-version", "compression", "bytes-used"):
            with self.subTest(change=change):
                inventory, copies, manifest, boot, root, _ = fixture(1)
                if change == "truncated-fit": boot = boot[:20]
                elif change == "fit-bounds":
                    data = bytearray(boot);struct.pack_into(">I", data, 36, len(boot) + 1);boot = bytes(data)
                else:
                    data = bytearray(root)
                    if change == "squashfs-version": struct.pack_into("<H", data, 28, 3)
                    elif change == "compression": struct.pack_into("<H", data, 20, 1)
                    else: struct.pack_into("<Q", data, 40, len(root) + 1)
                    root = bytes(data)
                manifest.update(bootfs_bytes=len(boot), bootfs_sha256=sha(boot),
                                rootfs_bytes=len(root), rootfs_sha256=sha(root),
                                rootfs_full_volume_sha256=sha(root.ljust(512, b"\xff")))
                with self.assertRaises(ValueError):
                    plan_update(inventory, copies, manifest, boot, root)

    def test_old_snapshot_and_force_override_are_rejected(self):
        inventory, copies, manifest, boot, root, original = fixture(1)
        plan = plan_update(inventory, copies, manifest, boot, root)
        flash = FakeFlash(original)
        flash.storage[inventory["volumes"][4]["node"]] = b"changed since inventory"
        with self.assertRaises(ValueError):
            write_verified_pair(plan, flash.read, flash.write)
        self.assertFalse(flash.writes)
        with self.assertRaises(TypeError):
            plan_update(inventory, copies, manifest, boot, root, force=True)
