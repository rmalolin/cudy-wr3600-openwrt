#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Offline-tested metadata transaction core; no SSH transport or activation CLI.

The caller supplies a trusted hardware-qualified manifest and fresh native inventory.
Current candidate36 manifests prohibit activation. This module does not qualify the
bootloader, interrupted UBI writes, or the pending-boot policy on hardware.
"""
from collections.abc import Callable
from dataclasses import dataclass, field
import re

from boot_metadata import inspect_copies, prepare_committed
from update_transaction import MODEL, sha


@dataclass(frozen=True)
class MetadataPlan:
    committed_slot: int
    before: tuple[tuple[str, str], ...]
    writes: tuple[tuple[str, bytes, str], ...] = field(repr=False)


def plan_metadata_transition(inventory: dict, copies: tuple[bytes, bytes],
                             manifest: dict, committed_slot: int) -> MetadataPlan:
    if manifest.get('metadata_activation_permitted') is not True or manifest.get('kernel_boot_success_ack_verified') is not True:
        raise ValueError('trusted hardware boot-policy and ACK qualification required')
    if inventory.get('model') != MODEL or manifest.get('model') != MODEL:
        raise ValueError('exact WR3600 V1.0 model required')
    factory, native = manifest.get('factory_committed'), manifest.get('openwrt_slot')
    if type(factory) is not int or factory not in (1, 2) or type(native) is not int or native != 3 - factory:
        raise ValueError('contradictory factory/OpenWrt roles')
    if type(committed_slot) is not int or committed_slot not in (factory, native):
        raise ValueError('invalid committed slot')
    state = inspect_copies(*copies)
    if state['valid'] != [1, 2] or state['committed'] == committed_slot:
        raise ValueError('both slots must be valid; a real transition is required')
    volumes, nodes = {}, set()
    for volume in inventory['volumes']:
        name, node = volume['name'], volume['node']
        if name in volumes or node in nodes:
            raise ValueError('aliased volume names or nodes')
        if not re.fullmatch(r'/dev/(?:ubi0_[0-9]+|mtd[0-9]+)', node) or not re.fullmatch(r'[0-9a-f]{64}', volume['sha256']):
            raise ValueError('invalid volume node or checksum')
        volumes[name] = volume
        nodes.add(node)
    required = {'metadata1', 'metadata2', 'bootfs1', 'rootfs1', 'bootfs2', 'rootfs2',
                'loader', 'uboot1', 'uboot2', 'bdinfo', 'data', 'defaults', 'rootfs_data', 'cudy66_data'}
    if not required <= volumes.keys():
        raise ValueError('incomplete slot/metadata/bootloader/board inventory')
    if inventory.get('kernel') != '6.6.162-cudy-current' or inventory.get('running_root_volume') != volumes[f'rootfs{native}']['node']:
        raise ValueError('the examined native kernel/root must be running')
    bindings = {'target_boot_volume': volumes[f'bootfs{native}']['node'],
                'target_root_volume': volumes[f'rootfs{native}']['node'],
                'factory_root_volume': volumes[f'rootfs{factory}']['node'],
                'factory_bootfs_sha256': volumes[f'bootfs{factory}']['sha256'],
                'factory_rootfs_sha256': volumes[f'rootfs{factory}']['sha256'],
                'bootfs_sha256': volumes[f'bootfs{native}']['sha256'],
                'rootfs_full_volume_sha256': volumes[f'rootfs{native}']['sha256'],
                'board_data_sha256': volumes['bdinfo']['sha256'],
                'bootloader_sha256': {name: volumes[name]['sha256'] for name in ('loader', 'uboot1', 'uboot2')}}
    if any(manifest.get(name) != value for name, value in bindings.items()):
        raise ValueError('trusted image/role/board/bootloader binding mismatch')
    factory_hashes = [sha(prepare_committed(blob, factory)) for blob in copies]
    if manifest.get('factory_metadata_sha256') != factory_hashes:
        raise ValueError('metadata differs from the trusted factory snapshots')
    writes = []
    for name, blob in zip(('metadata1', 'metadata2'), copies):
        volume = volumes[name]
        if not re.fullmatch(r'/dev/ubi0_[0-9]+', volume['node']) or volume['kind'] != 'static':
            raise ValueError('metadata must use examined static UBI0 volumes')
        if volume.get('data_bytes') != len(blob) or volume['capacity'] < len(blob) or volume['sha256'] != sha(blob):
            raise ValueError('metadata snapshot size or hash differs from inventory')
        payload = prepare_committed(blob, committed_slot)
        writes.append((volume['node'], payload, sha(payload)))
    before = tuple((v['node'], v['sha256']) for v in inventory['volumes'])
    # Copy1 remains authoritative while copy2 is written and fully read back.
    return MetadataPlan(committed_slot, before, tuple(reversed(writes)))


def write_verified_metadata(plan: MetadataPlan, read_volume: Callable[[str], bytes],
                            write_volume: Callable[[str, bytes], None]) -> dict:
    expected = dict(plan.before)

    def verify():
        for node, digest in expected.items():
            if sha(read_volume(node)) != digest:
                raise ValueError('metadata transaction checksum mismatch: ' + node)

    verify()
    for node, payload, digest in plan.writes:
        if sha(read_volume(node)) != expected[node]:
            raise ValueError('metadata changed before its write: ' + node)
        write_volume(node, payload)
        expected[node] = digest
        verify()
    return {'committed_slot': plan.committed_slot, 'readback_verified': True,
            'protected_unchanged': True, 'reboot_requested': False}
