import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
from boot_metadata import inspect_copies, parse_metadata, prepare_committed

CLI_ENV = {**os.environ, "PYTHONUTF8": "1"}


def sample(records=b"COMMITTED=1\0VALID=1,2\0SEQ=999,0\0EXTRA=keep\0\0"):
    data = records.ljust(252, b"\xa5")
    return struct.pack("<III", 256, 256, zlib.crc32(data)) + data + b"\xff" * 1016


class BootMetadataTests(unittest.TestCase):
    def test_prepare_changes_only_committed_byte_and_crc(self):
        original = sample(b"NOTE=xCOMMITTED=1\0VALID=2,1\0COMMITTED=1\0SEQ=999,0\0EXTRA=keep\0\0")
        prepared = prepare_committed(original, 2)
        state = parse_metadata(prepared)
        self.assertEqual(state["committed"], 2)
        self.assertEqual(state["sequence"], [999, 0])
        self.assertEqual(state["fields"]["NOTE"], "xCOMMITTED=1")
        self.assertEqual(state["fields"]["EXTRA"], "keep")
        value = original.index(b"\0COMMITTED=") + 1 + len(b"COMMITTED=")
        changed = {i for i, (a, b) in enumerate(zip(original, prepared)) if a != b}
        self.assertLessEqual(changed, {8, 9, 10, 11, value})
        self.assertIn(value, changed)
        self.assertEqual(len(prepared), len(original))
        self.assertEqual(prepare_committed(prepared, 2), prepared)
        self.assertEqual(prepare_committed(prepared, 1), original)

    def test_prepare_rejects_invalid_slot_and_corrupt_snapshot(self):
        for slot in (0, 3, -1):
            with self.subTest(slot=slot), self.assertRaises(ValueError):
                prepare_committed(sample(), slot)
        with self.assertRaises(ValueError):
            prepare_committed(sample(b"COMMITTED=1\0VALID=1,0\0SEQ=1,0\0\0"), 2)
        with self.assertRaises(ValueError):
            prepare_committed(sample()[:12] + b"X" + sample()[13:], 2)

    def test_prepare_cli_preserves_each_copy_and_never_overwrites(self):
        script = Path(__file__).resolve().parents[1] / "installer/boot_metadata.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / "one.bin", root / "two.bin"
            originals = (sample(), sample()[:264] + b"\x5a" * 1016)
            for path, data in zip((first, second), originals):
                path.write_bytes(data)
            destination = root / "prepared"
            command = [sys.executable, str(script), str(first), str(second),
                       "--prepare-committed", "2", "--output", str(destination)]
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", env=CLI_ENV)
            self.assertEqual(result.returncode, 0, result.stderr)
            for index, original in enumerate(originals, 1):
                output = destination / f"metadata{index}.prepared-not-for-flashing.bin"
                self.assertEqual(output.read_bytes(), prepare_committed(original, 2))
                self.assertEqual(output.read_bytes()[264:], original[264:])
            before = {p.name: p.read_bytes() for p in destination.iterdir()}
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", env=CLI_ENV)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(before, {p.name: p.read_bytes() for p in destination.iterdir()})
            self.assertEqual(first.read_bytes(), originals[0])
            self.assertEqual(second.read_bytes(), originals[1])

    def test_prepare_cli_rejects_disagreeing_copies_before_creating_output(self):
        script = Path(__file__).resolve().parents[1] / "installer/boot_metadata.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / "one.bin", root / "two.bin"
            first.write_bytes(sample())
            second.write_bytes(sample(b"COMMITTED=2\0VALID=1,2\0SEQ=999,0\0EXTRA=keep\0\0"))
            destination = root / "prepared"
            result = subprocess.run([sys.executable, str(script), str(first), str(second),
                                     "--prepare-committed", "2", "--output", str(destination)],
                                    capture_output=True, text=True, encoding="utf-8", env=CLI_ENV)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(destination.exists())

    def test_crc_vector_matches_published_broadcom_table(self):
        # Independently computed using Cudy GPL gen_util/crc.c's 256-entry table.
        data = sample()
        self.assertEqual(data[8:12], bytes.fromhex("d4fd9036"))
        self.assertEqual(parse_metadata(data)["committed"], 1)

    def test_both_committed_slots_and_unknown_fields(self):
        for slot in (1, 2):
            data = sample(f"COMMITTED={slot}\0VALID=2,1\0SEQ=999,0\0EXTRA=keep\0\0".encode())
            state = parse_metadata(data)
            self.assertEqual(state["committed"], slot)
            self.assertEqual(state["valid"], [1, 2])
            self.assertEqual(state["sequence"], [999, 0])
            self.assertEqual(state["fields"]["EXTRA"], "keep")

    def test_bad_crc_truncation_and_unsupported_headers(self):
        data = sample()
        for invalid in (data[:263], data[:12] + b"X" + data[13:],
                        struct.pack("<I", 0) + data[4:], data[:4] + struct.pack("<I", 65536) + data[8:]):
            with self.subTest(length=len(invalid)), self.assertRaises(ValueError):
                parse_metadata(invalid)

    def test_sequence_numbers_with_ambiguous_numeric_base_are_rejected(self):
        for sequence in ("010,0", "0,00", "01,2", "0x10,0"):
            data = sample(f"COMMITTED=1\0VALID=1,2\0SEQ={sequence}\0\0".encode())
            with self.subTest(sequence=sequence), self.assertRaises(ValueError):
                parse_metadata(data)
        for sequence in ("-1,0", "2147483648,0"):
            data = sample(f"COMMITTED=2\0VALID=0,2\0SEQ={sequence}\0\0".encode())
            with self.subTest(sequence=sequence), self.assertRaises(ValueError):
                parse_metadata(data)

    def test_malformed_or_ambiguous_fields_fail_closed(self):
        for records in (b"COMMITTED=1\0VALID=1,2\0SEQ=1,0\0", b"COMMITTED=1\0VALID=1,1\0SEQ=1,0\0\0",
                        b"COMMITTED=2\0VALID=1,0\0SEQ=1,0\0\0", b"COMMITTED=0\0VALID=1,2\0SEQ=1,0\0\0",
                        b"COMMITTED=1\0VALID=1,2\0SEQ=1,0\0COMMITTED=2\0\0",
                        b"COMMITTED=1\0VALID=1,2\0\0", b"COMMITTED=1\0VALID=1,2\0SEQ=x,0\0\0",
                        b"COMMITTED=1\0VALID=1,2\0SEQ=-1,0\0\0"):
            with self.subTest(records=records), self.assertRaises(ValueError):
                parse_metadata(sample(records))

    def test_both_copies_must_be_valid_and_match_covered_bytes(self):
        data = sample()
        for other in (data[:260], sample(b"COMMITTED=2\0VALID=1,2\0SEQ=999,0\0EXTRA=keep\0\0"),
                      sample(b"COMMITTED=1\0VALID=1,2\0SEQ=999,0\0EXTRA=changed\0\0")):
            with self.subTest(length=len(other)), self.assertRaises(ValueError):
                inspect_copies(data, other)
        report = inspect_copies(data, data[:264] + b"\x00" * 1016)
        self.assertEqual(report["committed"], 1)
        self.assertFalse(report["installation_allowed"])
        self.assertIsNone(report["running_slot"])

    def test_cli_reads_only_and_returns_failure_for_missing_copy(self):
        script = Path(__file__).resolve().parents[1] / "installer/boot_metadata.py"
        with tempfile.TemporaryDirectory() as directory:
            copy1 = Path(directory) / "metadata1.bin"
            copy2 = Path(directory) / "metadata2.bin"
            for path in (copy1, copy2):
                path.write_bytes(sample())
            result = subprocess.run([sys.executable, str(script), str(copy1), str(copy2)],
                                    capture_output=True, text=True, encoding="utf-8", env=CLI_ENV)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([sys.executable, str(script), str(copy1), str(copy2) + ".missing"],
                                    capture_output=True, text=True, encoding="utf-8", env=CLI_ENV)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertEqual(set(Path(directory).iterdir()), {copy1, copy2})
            for path in (copy1, copy2):
                self.assertEqual(path.read_bytes(), sample())


if __name__ == "__main__":
    unittest.main()
