#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Usage: bash rebuild.sh /absolute/sources /absolute/new-workdir
set -euo pipefail
umask 022
KIT=$(cd "$(dirname "$0")" && pwd)
INPUT=$(realpath "${1:?upstream source directory}")
WORK=$(realpath -m "${2:?new empty build path}")
[[ "$WORK" != *' '* && ! -e "$WORK" ]]
JOBS=${JOBS:-4}
TC_ARCHIVE=openwrt-toolchain-25.12.6-armsr-armv7_gcc-14.3.0_musl_eabi.Linux-x86_64.tar.zst
cd "$INPUT"
sha256sum -c "$KIT"/sources.sha256
echo "cc84c103e3c43fec14af2eff74e61d6180d0b187d6e97eef79a38fcfde179771  $TC_ARCHIVE" | sha256sum -c -
mkdir "$WORK"
cd "$WORK"
mkdir src linux out native
tar -xf "$INPUT/$TC_ARCHIVE"
tar -xf "$INPUT/linux-6.6.162.tar.xz" -C src
export ARCH=arm LC_ALL=C TZ=UTC PYTHONDONTWRITEBYTECODE=1
TC=("$WORK"/openwrt-toolchain*/toolchain-*)
export STAGING_DIR="$TC" PATH="$TC/bin:$PATH" CROSS_COMPILE="$TC/bin/arm-openwrt-linux-muslgnueabi-"
export SOURCE_DATE_EPOCH=1794096000 KBUILD_BUILD_TIMESTAMP='2026-11-08 00:00:00 UTC'
export KBUILD_BUILD_USER=cudy-audit KBUILD_BUILD_HOST=source-build KBUILD_BUILD_VERSION=1
SRC="$WORK/src/linux-6.6.162"
O="$WORK/linux"
N="$WORK/native"
OUT="$WORK/out"
km() { make -C "$SRC" O="$O" ARCH=arm CROSS_COMPILE="$CROSS_COMPILE" -j"$JOBS" "$@"; }
for patchfile in native-bringup-full pending-boot-success; do
    patch -d "$SRC" -p1 --fuzz=0 < "$KIT/port/kernel/$patchfile-6.6.162.patch"
done
cp "$KIT/port/kernel/bcm96764.c" "$SRC/arch/arm/mach-bcm/"
cp "$KIT/port/kernel/cudy-boot-policy.h" "$SRC/arch/arm/include/asm/"
cp "$KIT/port/kernel/kernel.config" "$O/.config"
"$SRC/scripts/config" --file "$O/.config" --set-str INITRAMFS_SOURCE ""
km olddefconfig
km Image modules
cp -R "$KIT"/port/{bsp-6.6,port66,inputs} "$N/"
cd "$N"
km M=$PWD/inputs/kernel-audit/current modules
sha256sum inputs/kernel-audit/current/abi_probe.ko
km M=$PWD/port66/enet66 modules
enet=$PWD/port66/enet66/Module.symvers
km M=$PWD/port66/enet66b ENET66B_STANDALONE_MDIO=0 KBUILD_EXTRA_SYMBOLS=$enet modules
km M=$PWD/port66/vpcie66 KBUILD_EXTRA_SYMBOLS=$enet modules
km M=$PWD/bsp-6.6/compat modules
km M=$PWD/port66/shim66 KBUILD_EXTRA_SYMBOLS="$enet $PWD/bsp-6.6/compat/Module.symvers" modules

cd "$WORK"
mkdir awg-module
tar -xf "$INPUT"/amneziawg-linux-kernel-module-*.tar.gz --strip-components=2 --wildcards -C awg-module '*/src/*'
km M="$WORK/awg-module" WIREGUARD_VERSION=3.1.20260812 \
   KCFLAGS="-fmacro-prefix-map=$WORK/awg-module=/var/tmp/cudy-feature-research-20261114/native-extension-build/awg-module" modules
cp awg-module/amneziawg.ko "$OUT"
# Standalone BusyBox rebuild. The binary kit also carries the original soft-float bootstrap.
cd "$WORK"
tar -xf "$INPUT"/busybox-1.37.0.tar.bz2
cp "$KIT"/port/kernel/busybox.config busybox-1.37.0/.config
make -C busybox-1.37.0 -j"$JOBS" ARCH=arm CROSS_COMPILE="$CROSS_COMPILE" oldconfig </dev/null
make -C busybox-1.37.0 -j"$JOBS" ARCH=arm CROSS_COMPILE="$CROSS_COMPILE" busybox

BB="$WORK/busybox-1.37.0/busybox"
if [[ -f "$KIT/payload/busybox" && "${REBUILD_BUSYBOX:-0}" = 0 ]]; then
    echo "e4168a0b90a68263b678b0a5d71f6010a119da3ab19de1e0db70f9e6a8c575cd  $KIT/payload/busybox" | sha256sum -c -
    BB="$KIT/payload/busybox"
fi
cd "$O"
mkdir -p early
cp "$N"/port66/enet66/enet6764.ko "$N"/port66/enet66b/{serdes6764,extsw6764}.ko early/
cp "$BB" early/busybox
python3 -B "$KIT"/installer/boot_template.py > early/init
cp "$KIT"/port/boot/initramfs.list .
touch -d @1794096000 early/* initramfs.list
"$SRC"/scripts/config --file .config --set-str INITRAMFS_SOURCE initramfs.list --disable INITRAMFS_COMPRESSION_LZMA --enable INITRAMFS_COMPRESSION_NONE
km olddefconfig
km Image
"$O"/scripts/dtc/dtc -q -I dts -O dtb -o "$OUT"/fdt.dtb "$KIT"/port/kernel/wr3600.dts
cp "$O"/arch/arm/boot/Image "$OUT"/Image.in
cp "$N"/inputs/kernel-audit/current/abi_probe.ko "$N"/bsp-6.6/compat/bcm_shim.ko "$OUT/"
cp "$BB" "$OUT/busybox"
sha256sum "$OUT"/*
"${CROSS_COMPILE}gcc" -Os -ffunction-sections -fdata-sections -Wl,--gc-sections -s -static "$KIT/port/tools/ubimkvol.c" -o "$OUT/ubimkvol"

ls -l "$OUT/ubimkvol"
mkdir "$WORK/squashfs"
tar -xf "$INPUT/squashfs4-4.7.4.tar.zst" --strip-components=1 -C "$WORK/squashfs"
cd "$WORK/squashfs"
patch -p1 --fuzz=0 < "$KIT"/userspace/squashfs/0001-*.patch
make -j4 -C squashfs-tools LZ4_SUPPORT=0 LZO_SUPPORT=0 ZSTD_SUPPORT=0 GZIP_SUPPORT=1 XZ_SUPPORT=1 LZMA_XZ_SUPPORT=1 XZ_EXTENDED_OPTIONS=1 mksquashfs
cp squashfs-tools/mksquashfs "$OUT/mksquashfs4"
echo "Kernel, native objects, boot template and host compressor built in $WORK."
