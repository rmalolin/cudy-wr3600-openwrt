import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'installer'))
from test_update_transaction import fixture
from boot_metadata import parse_metadata
from metadata_transaction import write_verified_metadata
from trial41 import make_trial_plan


def ready():
    inventory, copies, manifest, boot, root, storage = fixture(1)
    manifest["candidate"] = 41
    named = {v["name"]: v for v in inventory["volumes"]}
    storage[named["bootfs2"]["node"]] = boot
    storage[named["rootfs2"]["node"]] = root.ljust(named["rootfs2"]["capacity"], b"\xff")
    for volume in inventory["volumes"]:
        volume["sha256"] = hashlib.sha256(storage[volume["node"]]).hexdigest()
    return inventory, copies, manifest, boot, root, storage


class TrialPlanTests(unittest.TestCase):
    def test_only_metadata_copy2_then_copy1_changes(self):
        inv, copies, manifest, boot, root, storage = ready()
        transport, metadata = make_trial_plan(inv, copies, manifest, boot, root)
        named = {v["name"]: v for v in inv["volumes"]}
        self.assertEqual([w[0] for w in metadata.writes], [named["metadata2"]["node"], named["metadata1"]["node"]])
        self.assertEqual(transport.writes, metadata.writes)
        self.assertEqual(len(transport.protected), len(inv["volumes"]) - 2)
        for node, payload, digest in metadata.writes:
            before = storage[node]
            self.assertEqual(parse_metadata(payload)["committed"], 2)
            self.assertEqual(payload[264:], before[264:])
            self.assertEqual(hashlib.sha256(payload).hexdigest(), digest)
            changed = {i for i, (a, b) in enumerate(zip(before, payload)) if a != b}
            commit = before.index(b"COMMITTED=1") + len(b"COMMITTED=")
            self.assertLessEqual(changed, {8, 9, 10, 11, commit})

    def test_uninstalled_image_and_foreign_profile_rejected(self):
        for fault in ("image", "profile", "metadata"):
            inv, copies, manifest, boot, root, storage = ready()
            if fault == "image":
                next(v for v in inv["volumes"] if v["name"] == "bootfs2")["sha256"] = "0" * 64
            elif fault == "profile":
                manifest["candidate"] = 39
            else:
                copies = (copies[0], copies[1][:-1] + bytes([copies[1][-1] ^ 1]))
            with self.assertRaises(ValueError):
                make_trial_plan(inv, copies, manifest, boot, root)

    def test_protected_volume_tamper_stops_before_second_write(self):
        inv, copies, manifest, boot, root, storage = ready()
        transport, metadata = make_trial_plan(inv, copies, manifest, boot, root)
        protected = transport.protected[0][0]
        writes = []
        def write(node, payload):
            writes.append(node)
            storage[node] = payload
            storage[protected] = b"corrupt"
        with self.assertRaises(ValueError):
            write_verified_metadata(metadata, storage.__getitem__, write)
        self.assertEqual(len(writes), 1)


if __name__ == "__main__":
    unittest.main()
