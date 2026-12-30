#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Use the Cortex-A7 soft-float toolchain from the prepared OpenWrt userspace tree.
set -euo pipefail
KIT=$(cd "$(dirname "$0")/.." && pwd)
INPUT=$(realpath "${1:?source directory}")
STAGING=$(realpath "${2:?OpenWrt staging_dir}")
WORK=$(realpath -m "${3:?new build directory}")
(cd "$INPUT"; sha256sum -c "$KIT/sources.sha256")
mkdir "$WORK"
cd "$WORK"
mkdir awg-tools youtube bin
tar -xf "$INPUT"/amneziawg-tools-*.tar.gz --strip-components=2 --wildcards -C awg-tools '*/src/*'
tar -xf "$INPUT"/youtubeUnblock-*.tar.gz --strip-components=1 -C youtube
TC="$STAGING/toolchain-arm_cortex-a7_gcc-14.3.0_musl_eabi/bin/arm-openwrt-linux-muslgnueabi-"
test -x "${TC}gcc"
export PATH="$STAGING/host/bin:$(dirname "$TC"):$PATH"
export STAGING_DIR="$STAGING/target-arm_cortex-a7_musl_eabi" STAGING_DIR_HOST="$STAGING/host"
export CFLAGS=-Os SOURCE_DATE_EPOCH=1794096000 LC_ALL=C TZ=UTC
make -j2 -C awg-tools CC="${TC}gcc" LDFLAGS=-static WITH_WGQUICK=no WITH_BASHCOMPLETION=no WITH_SYSTEMDUNITS=no
"${TC}strip" --strip-all -o bin/awg awg-tools/wg
make -j2 -C youtube CC="${TC}gcc" CCLD="${TC}gcc" LD="${TC}ld" CROSS_COMPILE_PLATFORM=arm-openwrt-linux-muslgnueabi LDFLAGS=-static
"${TC}strip" --strip-all -o bin/youtubeUnblock youtube/build/youtubeUnblock
sha256sum bin/*
