#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Pure update checks for qualified local image pairs; no CLI or boot activation.

The caller must supply trusted build manifests and fresh device observations.
Header checks below supplement the build's full FIT/rootfs qualification.
Boot metadata and activation are deliberately outside this transaction.
The internal factory transport is implemented separately in ssh_flash.py.
"""
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import re
import struct

from boot_metadata import inspect_copies

MODEL = "Cudy WR3600 V1.0"


@dataclass(frozen=True)
class UpdatePlan:
    factory_slot: int
    target_slot: int
    before: tuple[tuple[str, str], ...]
    protected: tuple[tuple[str, str], ...]
    writes: tuple[tuple[str, bytes, str], ...] = field(repr=False)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def padded_sha(data: bytes, capacity: int) -> str:
    if len(data) > capacity:
        raise ValueError("payload exceeds volume")
    digest = hashlib.sha256(data)
    remaining = capacity - len(data)
    while remaining:
        count = min(remaining, 65536)
        digest.update(b"\xff" * count)
        remaining -= count
    return digest.hexdigest()


def check_image_headers(boot: bytes, root: bytes, rootfs_block_bytes: int = 262144) -> None:
    if type(rootfs_block_bytes) is not int or rootfs_block_bytes not in (262144, 1048576):
        raise ValueError('unsupported trusted SquashFS block size')
    block_log = 18 if rootfs_block_bytes == 262144 else 20
    if len(boot) < 40:
        raise ValueError("truncated FIT header")
    magic, total, structure, strings, reserve, version, compatible, _, strings_size, structure_size = struct.unpack_from(">10I", boot)
    if magic != 0xd00dfeed or not 40 <= total <= len(boot) or version != 17 or compatible > 17:
        raise ValueError("unsupported FIT header")
    if not 40 <= reserve < total or reserve % 8 or structure % 4:
        raise ValueError("invalid FIT offsets")
    if not 40 <= structure < structure + structure_size <= total or not 40 <= strings <= strings + strings_size <= total:
        raise ValueError("FIT blocks exceed image bounds")
    if len(root) < 96 or root[:4] != b"hsqs":
        raise ValueError("invalid SquashFS header")
    if struct.unpack_from("<HH", root, 28) != (4, 0) or struct.unpack_from("<HH", root, 20) != (4, block_log):
        raise ValueError("expected SquashFS4 XZ with the trusted profile's block size")
    if struct.unpack_from("<I", root, 12)[0] != rootfs_block_bytes or not 96 <= struct.unpack_from("<Q", root, 40)[0] <= len(root):
        raise ValueError("invalid SquashFS sizes")


def plan_update(inventory: dict, metadata: tuple[bytes, bytes], manifest: dict,
                boot: bytes, root: bytes) -> UpdatePlan:
    if inventory.get("model") != MODEL or manifest.get("model") != MODEL:
        raise ValueError("exact WR3600 V1.0 model required")
    if inventory.get("firmware") != "2.3.12" or inventory.get("kernel") != "4.19.294":
        raise ValueError("only the examined factory profile 2.3.12 is supported")
    state = inspect_copies(*metadata)
    factory = state["committed"]
    target = 3 - factory
    if target not in state["valid"]:
        raise ValueError("target is not valid; metadata activation workflow is not qualified")
    if manifest.get("factory_committed") != factory or manifest.get("openwrt_slot") != target:
        raise ValueError("image boot profile does not match the discovered slot roles")
    volumes = {}
    nodes = set()
    for volume in inventory["volumes"]:
        name, node = volume["name"], volume["node"]
        if name in volumes or node in nodes:
            raise ValueError("aliased volume names or nodes")
        if not re.fullmatch(r"/dev/(?:ubi[0-9]+_[0-9]+|mtd[0-9]+)", node):
            raise ValueError("invalid flash node")
        if not re.fullmatch(r"[0-9a-f]{64}", volume["sha256"]):
            raise ValueError("missing volume checksum")
        volumes[name] = volume
        nodes.add(node)
    required = {"metadata1", "metadata2", "bootfs1", "rootfs1", "bootfs2", "rootfs2",
                "uboot1", "uboot2", "loader", "bdinfo"}
    if not required <= volumes.keys():
        raise ValueError("incomplete slot, loader or board-data inventory")
    for name in required - {"loader", "bdinfo"}:
        if not re.fullmatch(r"/dev/ubi0_[0-9]+", volumes[name]["node"]):
            raise ValueError("slot and metadata nodes must belong to the examined UBI0 layout")
    if inventory.get("running_root_volume") != volumes[f"rootfs{factory}"]["node"]:
        raise ValueError("running root and committed slot disagree")
    for name, copy in zip(("metadata1", "metadata2"), metadata):
        if sha(copy) != volumes[name]["sha256"]:
            raise ValueError("metadata snapshot and inventory differ")
    boot_volume, root_volume = volumes[f"bootfs{target}"], volumes[f"rootfs{target}"]
    bindings = {"target_boot_volume": boot_volume["node"],
                "target_root_volume": root_volume["node"],
                "factory_root_volume": volumes[f"rootfs{factory}"]["node"],
                "factory_bootfs_sha256": volumes[f"bootfs{factory}"]["sha256"],
                "factory_rootfs_sha256": volumes[f"rootfs{factory}"]["sha256"],
                "board_data_sha256": volumes["bdinfo"]["sha256"]}
    if any(manifest.get(key) != value for key, value in bindings.items()):
        raise ValueError("image profile, factory pair or board-data binding mismatch")
    if boot_volume["kind"] != "static" or root_volume["kind"] != "dynamic":
        raise ValueError("unsupported target volume types")
    for prefix, payload, volume in (("bootfs", boot, boot_volume), ("rootfs", root, root_volume)):
        if not payload or len(payload) > volume["capacity"]:
            raise ValueError("image exceeds target volume capacity")
        if manifest.get(prefix + "_bytes") != len(payload) or manifest.get(prefix + "_sha256") != sha(payload):
            raise ValueError("image does not match trusted manifest")
    check_image_headers(boot, root, manifest.get('rootfs_block_bytes', 262144))
    root_hash = padded_sha(root, root_volume["capacity"])
    if root_hash != manifest.get("rootfs_full_volume_sha256"):
        raise ValueError("full root-volume digest differs from boot profile")
    writes = ((root_volume["node"], root, root_hash), (boot_volume["node"], boot, sha(boot)))
    targets = {node for node, _, _ in writes}
    before = tuple((v["node"], v["sha256"]) for v in inventory["volumes"])
    protected = tuple((node, digest) for node, digest in before if node not in targets)
    return UpdatePlan(factory, target, before, protected, writes)


def write_verified_pair(plan: UpdatePlan, read_volume: Callable[[str], bytes],
                        write_volume: Callable[[str, bytes], None]) -> dict:
    def verify(checks):
        for node, digest in checks:
            if sha(read_volume(node)) != digest:
                raise ValueError("flash checksum mismatch: " + node)

    verify(plan.before)
    baseline = dict(plan.before)
    for node, payload, digest in plan.writes:
        verify(((node, baseline[node]),))
        write_volume(node, payload)
        verify(((node, digest),))
        verify(plan.protected)
    verify(tuple((node, digest) for node, _, digest in plan.writes))
    verify(plan.protected)
    return {"target_slot": plan.target_slot, "readback_verified": True,
            "protected_unchanged": True, "metadata_changed": False,
            "boot_switch_permitted": True}
