#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build both real images using a synthetic board. Never contact a router."""
from pathlib import Path
import os
import secrets
import sys
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'installer'))
from assemble import build, run, require
from test_boot_metadata import sample
from update_transaction import MODEL, plan_update, sha, write_verified_pair
from metadata_transaction import plan_metadata_transition, write_verified_metadata


def synthetic():
    names = "metadata1 metadata2 bootfs1 rootfs1 bootfs2 rootfs2 uboot1 uboot2".split()
    storage = {}
    rows = []
    for i, name in enumerate(names + ["loader", "bdinfo", "data", "defaults", "rootfs_data"], 1):
        data = sample()[:272] if name.startswith("metadata") else ("dummy " + name).encode()
        kind = "dynamic" if name.startswith("rootfs") else "static"
        cap = {"rootfs2": 24506368, "bootfs2": 3555328}.get(name, 126976)
        node = f"/dev/ubi0_{i}"
        if name in ("loader", "bdinfo"):
            node = "/dev/mtd1" if name == "loader" else "/dev/mtd2"
            kind = "raw"
        storage[node] = data
        rows.append(dict(name=name, node=node, kind=kind, data_bytes=len(data), capacity=cap, sha256=sha(data)))
    inventory = dict(model=MODEL, kernel="4.19.294", firmware="2.3.12", volumes=rows,
                     device_mac="02:00:00:00:00:41", running_root_volume="/dev/ubi0_4")
    return inventory, storage


def main(factory):
    os.umask(0o077)
    inv, storage = synthetic()
    copies = (storage["/dev/ubi0_1"], storage["/dev/ubi0_2"])
    with tempfile.TemporaryDirectory() as wd:
        out = Path(wd) / "images"
        key = Path(wd) / "ephemeral"
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key)
        public = b" ".join(key.with_suffix(".pub").read_bytes().split()[:2])
        password = run("openssl", "passwd", "-6", "-stdin", input=secrets.token_hex().encode()+b"\n").strip()
        m = build(out, inv, copies, factory, public, password)
        root = (out / "rootfs.sqfs").read_bytes()
        boot = (out / "bootfs.itb").read_bytes()
        plan = plan_update(inv, copies, m, boot, root)
        def write(node, data):
            storage[node] = data.ljust(24506368, b"\xff") if node == "/dev/ubi0_6" else data
        result = write_verified_pair(plan, storage.__getitem__, write)
        require(result["readback_verified"], "pair readback failed")
        print("FIT %d / 3555328, rootfs %d / 24506368" % (len(boot), len(root)))
        inv.update(kernel="6.6.162-cudy-current", running_root_volume="/dev/ubi0_6")
        inv["volumes"].append(dict(node="/dev/ubi0_0", name="cudy66_data", kind="dynamic",
                                   capacity=4317184, data_bytes=4317184))
        storage["/dev/ubi0_0"] = b"synthetic overlay"
        # Simulate successful hardware observations for the in-memory transaction only.
        m.update(metadata_activation_permitted=True, kernel_boot_success_ack_verified=True)
        for target in (2, 1):
            for v in inv["volumes"]:
                v["sha256"] = sha(storage[v["node"]])
            pair = storage["/dev/ubi0_1"], storage["/dev/ubi0_2"]
            transition = plan_metadata_transition(inv, pair, m, target)
            receipt = write_verified_metadata(transition, storage.__getitem__, write)
            require(receipt["committed_slot"] == target, "wrong slot")
        require((storage["/dev/ubi0_1"], storage["/dev/ubi0_2"]) == copies, "metadata changed")
    print("Offline build, both readbacks, activation and rollback simulation passed.")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
