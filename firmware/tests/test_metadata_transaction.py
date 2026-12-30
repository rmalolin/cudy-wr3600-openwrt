import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'installer'))
from boot_metadata import parse_metadata, prepare_committed
from metadata_transaction import plan_metadata_transition, write_verified_metadata
from test_update_transaction import fixture, sha


def native_fixture(factory, committed):
    inventory, copies, manifest, boot, root, storage = fixture(factory)
    storage['/dev/ubi0_99'] = b'factory data volume'
    inventory['volumes'].append({'name': 'data', 'node': '/dev/ubi0_99', 'kind': 'dynamic',
                                 'capacity': len(storage['/dev/ubi0_99']), 'sha256': sha(storage['/dev/ubi0_99'])})
    native = 3 - factory
    named = {v['name']: v for v in inventory['volumes']}
    storage[named[f'bootfs{native}']['node']] = boot
    storage[named[f'rootfs{native}']['node']] = root.ljust(512, b'\xff')
    manifest.update(metadata_activation_permitted=True, kernel_boot_success_ack_verified=True,
                    factory_metadata_sha256=[sha(blob) for blob in copies],
                    bootloader_sha256={name: named[name]['sha256'] for name in ('loader', 'uboot1', 'uboot2')})
    copies = tuple(prepare_committed(blob, committed) for blob in copies)
    for name, blob in zip(('metadata1', 'metadata2'), copies):
        storage[named[name]['node']] = blob
    for volume in inventory['volumes']:
        data = storage[volume['node']]
        volume.update(sha256=sha(data), data_bytes=len(data))
    inventory.update(kernel='6.6.162-cudy-current', running_root_volume=named[f'rootfs{native}']['node'])
    return inventory, copies, manifest, storage


class MetadataTransactionTests(unittest.TestCase):
    def test_both_roles_and_directions_change_copy2_then_copy1_only(self):
        for factory in (1, 2):
            for committed, target in ((factory, 3 - factory), (3 - factory, factory)):
                with self.subTest(factory=factory, target=target):
                    inventory, copies, manifest, storage = native_fixture(factory, committed)
                    before = dict(storage)
                    plan = plan_metadata_transition(inventory, copies, manifest, target)
                    written = []

                    def write(node, data):
                        written.append(node)
                        storage[node] = data

                    receipt = write_verified_metadata(plan, storage.__getitem__, write)
                    nodes = [v['node'] for name in ('metadata2', 'metadata1')
                             for v in inventory['volumes'] if v['name'] == name]
                    self.assertEqual(written, nodes)
                    self.assertEqual(receipt['committed_slot'], target)
                    self.assertTrue(receipt['readback_verified'])
                    self.assertFalse(receipt['reboot_requested'])
                    for node in storage.keys() - set(nodes):
                        self.assertEqual(storage[node], before[node])
                    for name, blob in zip(('metadata1', 'metadata2'), copies):
                        node = next(v['node'] for v in inventory['volumes'] if v['name'] == name)
                        self.assertEqual(storage[node], prepare_committed(blob, target))

    def test_unqualified_or_mismatched_inputs_never_make_a_write_plan(self):
        for fault in ('no-permission', 'no-ack', 'wrong-model', 'wrong-kernel', 'factory-running',
                      'wrong-roles', 'wrong-target', 'copy-mismatch', 'copy-crc', 'snapshot-hash',
                      'foreign-metadata', 'foreign-factory', 'foreign-native-boot', 'foreign-native-root',
                      'foreign-board', 'foreign-loader', 'metadata-alias', 'wrong-type', 'wrong-node',
                      'missing-loader', 'insufficient-capacity', 'wrong-length'):
            with self.subTest(fault=fault):
                inventory, copies, manifest, storage = native_fixture(1, 1)
                target = 2
                named = {v['name']: v for v in inventory['volumes']}
                if fault == 'no-permission': manifest['metadata_activation_permitted'] = False
                elif fault == 'no-ack': manifest['kernel_boot_success_ack_verified'] = False
                elif fault == 'wrong-model': inventory['model'] = 'WR3600 V2'
                elif fault == 'wrong-kernel': inventory['kernel'] = '4.19.294'
                elif fault == 'factory-running': inventory['running_root_volume'] = named['rootfs1']['node']
                elif fault == 'wrong-roles': manifest['openwrt_slot'] = 1
                elif fault == 'wrong-target': target = True
                elif fault == 'copy-mismatch': copies = (copies[0], prepare_committed(copies[1], 2))
                elif fault == 'copy-crc': copies = (copies[0][:12] + b'X' + copies[0][13:], copies[1])
                elif fault == 'snapshot-hash': named['metadata1']['sha256'] = sha(b'other')
                elif fault == 'foreign-metadata': manifest['factory_metadata_sha256'][0] = sha(b'other')
                elif fault == 'foreign-factory': manifest['factory_rootfs_sha256'] = sha(b'other')
                elif fault == 'foreign-native-boot': manifest['bootfs_sha256'] = sha(b'other')
                elif fault == 'foreign-native-root': manifest['rootfs_full_volume_sha256'] = sha(b'other')
                elif fault == 'foreign-board': manifest['board_data_sha256'] = sha(b'other')
                elif fault == 'foreign-loader': manifest['bootloader_sha256']['loader'] = sha(b'other')
                elif fault == 'metadata-alias': named['metadata2']['node'] = named['metadata1']['node']
                elif fault == 'wrong-type': named['metadata1']['kind'] = 'dynamic'
                elif fault == 'wrong-node': named['metadata1']['node'] = '/dev/mtd1'
                elif fault == 'missing-loader': inventory['volumes'].remove(named['loader'])
                elif fault == 'insufficient-capacity': named['metadata1']['capacity'] = len(copies[0]) - 1
                elif fault == 'wrong-length': named['metadata1']['data_bytes'] -= 1
                before = copy.deepcopy(storage)
                with self.assertRaises(ValueError):
                    plan_metadata_transition(inventory, copies, manifest, target)
                self.assertEqual(storage, before)

    def test_read_or_write_fault_stops_without_retry_or_reboot(self):
        for fault in ('initial-read', 'readback', 'interrupt-copy2', 'interrupt-copy1',
                      'corrupt-copy2', 'protected-change', 'copy2-changes-during-copy1'):
            with self.subTest(fault=fault):
                inventory, copies, manifest, storage = native_fixture(1, 1)
                before = dict(storage)
                plan = plan_metadata_transition(inventory, copies, manifest, 2)
                written = []
                protected = next(v['node'] for v in inventory['volumes'] if v['name'] == 'rootfs1')

                def read(node):
                    if fault == 'initial-read' or (fault == 'readback' and written):
                        raise OSError('read fault')
                    return storage[node]

                def write(node, data):
                    written.append(node)
                    if fault == 'interrupt-copy2' or (fault == 'interrupt-copy1' and len(written) == 2):
                        storage[node] = data[:13]
                        raise InterruptedError('power loss')
                    storage[node] = data
                    if fault == 'corrupt-copy2': storage[node] = b'corrupt'
                    if fault == 'protected-change': storage[protected] = b'external change'
                    if fault == 'copy2-changes-during-copy1' and len(written) == 2:
                        storage[written[0]] = b'external change'

                with self.assertRaises((OSError, ValueError)):
                    write_verified_metadata(plan, read, write)
                expected = 0 if fault == 'initial-read' else 2 if fault in ('interrupt-copy1', 'copy2-changes-during-copy1') else 1
                self.assertEqual(len(written), expected)
                self.assertLessEqual(set(written), {node for node, _, _ in plan.writes})
                for node in before.keys() - set(written) - ({protected} if fault == 'protected-change' else set()):
                    self.assertEqual(storage[node], before[node])

    def test_repeated_same_commit_is_refused_without_rewriting_flash(self):
        inventory, copies, manifest, _ = native_fixture(1, 2)
        with self.assertRaises(ValueError):
            plan_metadata_transition(inventory, copies, manifest, 2)

    def test_missing_settings_or_own_overlay_volume_stops_the_plan(self):
        for name in ('data', 'defaults', 'rootfs_data', 'cudy66_data'):
            with self.subTest(name=name):
                inventory, copies, manifest, _ = native_fixture(1, 1)
                inventory['volumes'] = [v for v in inventory['volumes'] if v['name'] != name]
                with self.assertRaises(ValueError):
                    plan_metadata_transition(inventory, copies, manifest, 2)

    def test_next_copy_is_checked_again_immediately_before_its_write(self):
        inventory, copies, manifest, storage = native_fixture(1, 1)
        plan = plan_metadata_transition(inventory, copies, manifest, 2)
        first, second = [node for node, _, _ in plan.writes]
        last_read = inventory['volumes'][-1]['node']
        written = []

        def read(node):
            data = storage[node]
            if written == [first] and node == last_read:
                storage[second] = b'changed after the previous full verification'
            return data

        def write(node, payload):
            written.append(node)
            storage[node] = payload

        with self.assertRaises(ValueError):
            write_verified_metadata(plan, read, write)
        self.assertEqual(written, [first])
        self.assertEqual(storage[second], b'changed after the previous full verification')

    def test_copy_tails_are_preserved_individually(self):
        inventory, copies, manifest, storage = native_fixture(1, 1)
        copies = (copies[0], copies[1][:264] + b'\x5a' * (len(copies[1]) - 264))
        manifest['factory_metadata_sha256'] = [sha(blob) for blob in copies]
        metadata2 = next(v for v in inventory['volumes'] if v['name'] == 'metadata2')
        metadata2['sha256'] = sha(copies[1])
        storage[metadata2['node']] = copies[1]
        plan = plan_metadata_transition(inventory, copies, manifest, 2)
        for (_, payload, _), original in zip(plan.writes, reversed(copies)):
            self.assertEqual(payload[264:], original[264:])
            self.assertEqual(parse_metadata(payload)['committed'], 2)


if __name__ == '__main__':
    unittest.main()
