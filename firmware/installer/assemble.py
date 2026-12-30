# SPDX-License-Identifier: GPL-2.0-only
"""Offline stage of the R77 installer. No network calls, private material stays local."""
import getpass
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

from boot_template import BOOT, personalize
from update_transaction import MODEL, check_image_headers, padded_sha, plan_update, sha

BASE = Path(__file__).resolve().parents[1]
PAYLOAD = BASE / "payload"
sys.path.insert(0, str(BASE / "port/tools"))
from nvram_seed_gen import parse_nvram
from reconstruct_wifi import reconstruct

OEM = "9ca2322b655822d6dd3bc1ffa60d8f5de545582ddc9fc098a3cdcbb590bf69f0"
BIN = "54a29a5e586061da94217594eca34fa12e00d8bbb03df780b78f9e0fca0cf8e8"
NVM = "a68e88aa9dd1caf24de078cecf93aa5afddde101372e84b58ed7bdddbba4a032"
KERNEL = "6.6.162-cudy-current"
CHIPSET = ("wl", "wlshared", "hnd")
MODULE_DIR = "lib/modules/" + KERNEL


def require(ok, message):
    if not ok:
        raise ValueError(message)


def verify_payload():
    checks = json.loads((BASE / "payload.json").read_text())
    for name in ("Image.in", "abi_probe.ko", "bcm_shim.ko", "busybox", "fdt.dtb",
                 "mksquashfs4", "rootfs.tar"):
        require(sha((PAYLOAD / name).read_bytes()) == checks[name], "payload mismatch: " + name)


def write(path, data, mode=0o600):
    with path.open("xb") as handle:
        handle.write(data)
    path.chmod(mode)


def run(*args, **kwargs):
    return subprocess.run(args, stdout=subprocess.PIPE, check=True, **kwargs).stdout


def board_module(template, nvm):
    require(sha(nvm) == NVM, "unexpected R77 board defaults")
    rows = dict(parse_nvram(nvm))
    require(len(rows) == 461, "unexpected board table size")
    # RU variant only. Per-unit MACs are set at module load from the Ethernet device.
    rows.update({"sb/0/ccode": "RU", "sb/1/ccode": "RU", "wl_mlo_config": "-1 -1 -1 -1"})
    record = struct.Struct("36s144s")
    result = bytearray()
    for name, value in sorted(rows.items()):
        require(len(name) < 36 and len(value) < 144, "oversize board field")
        result.extend(record.pack(name.encode("ascii"), value.encode("ascii")))
    marker = b"WR3600_R77_DEFAULTS_41".ljust(len(result), b"\0")
    require(template.count(marker) == 1, "board template mismatch")
    return template.replace(marker, result)


def radio(factory, tmp, root):
    require(factory.stat().st_size < 64000000 and sha(factory.read_bytes()) == OEM,
            "use the original R77 2.3.16 ZIP, see INSTALL.md")
    with zipfile.ZipFile(factory) as source:
        item, = source.infolist()
        require(item.file_size < 64000000, "unexpected OEM size")
        image = source.read(item)
    require(sha(image) == BIN, "wrong OEM binary")
    write(tmp / "vendor.bin", image)
    vendor = tmp / "oem"
    nvram = "etc/wlan/nvram/96764SV1.nvm"
    donor = "lib/modules/4.19.294"
    run("unsquashfs", "-o", "7514252", "-no-progress", "-d", vendor, tmp / "vendor.bin",
        nvram, *(donor + "/" + n + ".ko" for n in CHIPSET))
    modules = root / MODULE_DIR
    probe = (PAYLOAD / "abi_probe.ko").read_bytes()
    for name in CHIPSET:
        filename = name + ".ko"
        binary = reconstruct(name, (vendor / donor / filename).read_bytes(), probe)
        write(modules / filename, binary, 0o644)
    shim = board_module((PAYLOAD / "bcm_shim.ko").read_bytes(), (vendor / nvram).read_bytes())
    write(modules / "bcm_shim.ko", shim, 0o644)
    files = sorted(modules.glob("*.ko"))
    require(len(files) == 53, "incomplete native module set")
    sums = "".join(sha(p.read_bytes()) + "  " + p.name + "\n" for p in files)
    write(modules / "cudy-wifi.sha256", sums.encode(), 0o644)
    run("sha256sum", "-c", "cudy-wifi.sha256", cwd=modules)


def local_password():
    require(sys.stdin.isatty(), "use a terminal for the new LuCI password")
    secret = getpass.getpass("New LuCI root password (12+ characters): ")
    require(12 <= len(secret) <= 120 and not any(c in secret for c in '\r\n\0'),
            "enter 12 to 120 characters")
    require(secret == getpass.getpass("Repeat password: "), "passwords do not match")
    return run("openssl", "passwd", "-6", "-stdin", input=secret.encode() + b"\n").strip()


def credentials(root, public, password_hash, out):
    require(re.fullmatch(rb'[$]6[$][a-zA-Z0-9./]{1,16}[$][a-zA-Z0-9./]{86}', password_hash),
            "invalid local password hash")
    require(re.fullmatch(rb"ssh-ed25519 [A-Za-z0-9+/=]+", public), "use an Ed25519 client key")
    shadow = root / "etc/shadow"
    source = shadow.read_bytes()
    require(source.startswith(b"root:!:"), "unexpected password template")
    shadow.write_bytes(source.replace(b"root:!:", b"root:" + password_hash + b":", 1))
    shadow.chmod(0o600)
    folder = root / "etc/dropbear"
    folder.chmod(0o700)
    write(folder / "authorized_keys", public + b"\n")
    run("ssh-keygen", "-lf", folder / "authorized_keys")
    host = folder / "dropbear_ed25519_host_key"
    run("dropbearkey", "-t", "ed25519", "-f", host, stderr=subprocess.PIPE)
    host.chmod(0o600)
    line, = [s for s in run("dropbearkey", "-y", "-f", host).splitlines()
             if s.startswith(b"ssh-ed25519 ")]
    write(out / "known_hosts", b"192.168.1.1 " + b" ".join(line.split()[:2]) + b"\n")


def squash(tmp, root, out):
    env = os.environ.copy()
    env.pop("SOURCE_DATE_EPOCH", None)
    run(PAYLOAD / "mksquashfs4", root, out, "-noappend", "-comp", "xz", "-b", "1048576",
        "-Xbcj", "arm,armthumb", "-Xpreset", "9", "-Xe", "-all-root", "-no-xattrs",
        "-repro-time", "1794096000", "-processors", "2", "-no-progress", env=env)
    check = tmp / "readback"
    # Extraction stays in the mode-0700 temporary directory. Preserve file modes for comparison.
    run("unsquashfs", "-no-progress", "-d", check, out, umask=0)
    for p in root.rglob("*"):
        target = check / p.relative_to(root)
        if p.is_symlink():
            require(target.is_symlink() and os.readlink(target) == os.readlink(p), "link mismatch")
        elif p.is_file():
            require(target.read_bytes() == p.read_bytes() and
                    target.stat().st_mode == p.stat().st_mode, "rootfs readback: " + p.name)
    return out.read_bytes()


def make_fit(tmp, metadata, digest, out):
    image = personalize((PAYLOAD / "Image.in").read_bytes(), metadata, digest)
    compressed = lzma.compress(image, format=lzma.FORMAT_ALONE, preset=9)
    write(tmp / "Image.lzma", compressed)
    shutil.copyfile(PAYLOAD / "fdt.dtb", tmp / "fdt.dtb")
    shutil.copyfile(BOOT / "bootfs.its", tmp / "bootfs.its")
    run("mkimage", "-f", "bootfs.its", "-r", out, cwd=tmp,
        env=dict(os.environ, SOURCE_DATE_EPOCH="1794096000"))
    conf = run("fdtget", out, "/configurations", "default").strip()
    require(conf == b"conf_lx_96764SV1", "wrong FIT configuration")
    for idx, name, data in [(0, "kernel", compressed), (1, "fdt_96764SV1", (tmp/"fdt.dtb").read_bytes())]:
        block = "/images/" + name
        digest = run("fdtget", "-tbx", out, block + "/hash-1", "value")
        require(bytes(int(x, 16) for x in digest.split()).hex() == sha(data), "FIT hash failed")
        path = tmp / ("check-" + name)
        run("dumpimage", "-T", "flat_dt", "-p", str(idx), "-o", path, out)
        require(path.read_bytes() == data, "FIT readback failed")
    return out.read_bytes()


def build(directory, inventory, metadata, factory, public, password_hash):
    verify_payload()
    directory = directory.resolve()
    directory.mkdir(mode=0o700)
    v = {row["name"]: row for row in inventory["volumes"]}
    board = v["bdinfo"]["sha256"]
    require(re.fullmatch("[a-f0-9]{64}", board), "bad board digest")
    with tempfile.TemporaryDirectory(dir=directory) as wd:
        tmp = Path(wd)
        root = tmp / "root"
        root.mkdir()
        run("tar", "--no-same-owner", "-xpf", PAYLOAD / "rootfs.tar", "-C", root)
        write(root / "etc/cudy-board.sha256", (board + "  /dev/mtd1\n").encode(), 0o644)
        radio(factory, tmp, root)
        credentials(root, public, password_hash, directory)
        print("Packing and verifying SquashFS...", flush=True)
        fs = squash(tmp, root, directory / "rootfs.sqfs")
        capacity = v["rootfs2"]["capacity"]
        require(len(fs) <= capacity, "rootfs2 too small")
        digest = padded_sha(fs, capacity)
        boot = make_fit(tmp, metadata, digest, directory / "bootfs.itb")
    check_image_headers(boot, fs, 1048576)
    manifest = dict(model=MODEL, candidate=41, factory_committed=1, openwrt_slot=2,
                    device_mac=inventory["device_mac"], target_boot_volume="/dev/ubi0_5",
                    target_root_volume="/dev/ubi0_6", factory_root_volume="/dev/ubi0_4",
                    factory_bootfs_sha256=v["bootfs1"]["sha256"],
                    factory_rootfs_sha256=v["rootfs1"]["sha256"],
                    factory_metadata_sha256=list(map(sha, metadata)),
                    bootloader_sha256={n: v[n]["sha256"] for n in ("loader", "uboot1", "uboot2")},
                    board_data_sha256=board, bootfs_bytes=len(boot), bootfs_sha256=sha(boot),
                    rootfs_bytes=len(fs), rootfs_sha256=sha(fs), rootfs_full_volume_sha256=digest,
                    rootfs_block_bytes=1048576, installer_busybox_sha256=sha((PAYLOAD/"busybox").read_bytes()))
    plan_update(inventory, metadata, manifest, boot, fs)
    write(directory / "manifest.json", json.dumps(manifest, indent=2).encode())
    return manifest
