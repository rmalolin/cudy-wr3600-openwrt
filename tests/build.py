"""Check build guards without network access or real device data."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/amneziawg.py"


class BuildGuards(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "original.js"
        self.source.write_bytes(b"unknown version")
        self.output = self.source.with_name("module.js")

    def reject(self, message, *args):
        result = subprocess.run(
            [sys.executable, TOOL, "--source", self.source, *args],
            cwd=self.source.parent, capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(message, result.stderr)
        self.assertEqual(self.source.read_bytes(), b"unknown version")
        self.assertFalse(self.output.exists())

    def test_unexpected_version(self):
        self.reject("Unexpected source SHA-256", "--section", "demo", "--output", self.output)

    def test_bad_section(self):
        for name in ["", "test'", "../demo", "a" * 16]:
            with self.subTest(name=name):
                self.reject("UCI name", "--section", name, "--output", self.output)

    def test_explicit_target_required(self):
        self.reject("requires an explicit --section", "--output", self.output)

    def test_no_in_place_write(self):
        self.reject("already exists", "--section", "demo", "--output", self.source)

    def test_no_build_in_checkout(self):
        self.reject("outside this repository", "--section", "demo", "--output", ROOT / "demo.js")


if __name__ == "__main__":
    unittest.main()
