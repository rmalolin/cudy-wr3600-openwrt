# SPDX-License-Identifier: GPL-2.0-only
"""Prepare a slot change only after a verified one-time boot and return to stock."""
from boot_metadata import prepare_committed
from metadata_transaction import MetadataPlan
from update_transaction import UpdatePlan, plan_update, sha


def make_trial_plan(inventory, copies, manifest, boot, root):
    if manifest.get("candidate") != 41 or manifest.get("factory_committed") != 1 or manifest.get("openwrt_slot") != 2:
        raise ValueError("only the examined candidate41 factory1/OpenWrt2 trial is supported")
    image_plan = plan_update(inventory, copies, manifest, boot, root)
    before = dict(image_plan.before)
    if any(before[node] != digest for node, payload, digest in image_plan.writes):
        raise ValueError("candidate41 must already be fully installed")
    named = {v["name"]: v for v in inventory["volumes"]}
    writes = []
    for name, original in reversed(tuple(zip(("metadata1", "metadata2"), copies))):
        volume = named[name]
        if volume["kind"] != "static" or len(original) > volume["capacity"]:
            raise ValueError("metadata must fit the examined static volumes")
        payload = prepare_committed(original, 2)
        writes.append((volume["node"], payload, sha(payload)))
    writes = tuple(writes)
    targets = {node for node, payload, digest in writes}
    protected = tuple((node, digest) for node, digest in image_plan.before if node not in targets)
    return (UpdatePlan(1, 2, image_plan.before, protected, writes),
            MetadataPlan(2, image_plan.before, writes))
