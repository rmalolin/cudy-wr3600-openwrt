# SPDX-License-Identifier: GPL-2.0-only
"""Fixed-length initramfs fields. Supply all five checks before creating a FIT."""
from pathlib import Path
import re
from boot_metadata import render_boot_metadata_check

NODES = ("/dev/ubi0_1", "/dev/ubi0_2")
BOOT = Path(__file__).resolve().parents[1] / "port" / "boot"


def render(metadata=None, root_digest=None):
    if metadata is None and root_digest is None:
        a, b, c, d, root_digest = (f"WR3600-R77-SHA256-{i}".ljust(64, "_") for i in range(5))
        guard = ('(\nmetadata1=$(sha256sum /dev/ubi0_1) || exit 1\n'
                 'metadata2=$(sha256sum /dev/ubi0_2) || exit 1\n'
                 'case "${metadata1%% *}:${metadata2%% *}" in\n'
                 + a + ':' + b + '|' + c + ':' + d + ') exit 0 ;;\n*) exit 1 ;;\nesac\n)')
    else:
        if not re.fullmatch("[a-f0-9]{64}", root_digest or ""):
            raise ValueError("missing target rootfs checksum")
        guard = render_boot_metadata_check(metadata, NODES, 1).rstrip()
    template = (BOOT / "init.in").read_text("ascii")
    return template.replace("@METADATA@", guard).replace("@ROOTFS@", root_digest).encode("ascii")


def personalize(image, metadata, root_digest):
    before = render()
    after = render(metadata, root_digest)
    if image.count(before) != 1 or len(after) != len(before):
        raise ValueError("unexpected kernel/initramfs template")
    result = image.replace(before, after)
    if b"WR3600-R77-SHA256-" in result:
        raise ValueError("unbound boot checks")
    return result


if __name__ == "__main__":
    import sys
    sys.stdout.buffer.write(render())
