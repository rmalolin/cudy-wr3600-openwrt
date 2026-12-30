#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Builds an unqualified generic ARM userspace tree, never a Cudy boot image.
set -eu
prepared=${1:?usage: build_userspace.sh prepared-directory}
tools=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
for command in make gcc g++ git python3; do
    command -v "$command" >/dev/null 2>&1 || { echo "Missing host tool: $command" >&2; exit 1; }
done
export LC_ALL=C TZ=UTC
umask 022
SOURCE_DATE_EPOCH=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["source_date_epoch"])' "$tools/sources.json")
export SOURCE_DATE_EPOCH
cd -- "$prepared/source"
./scripts/feeds update -a
./scripts/feeds install luci-mod-admin-full luci-app-firewall luci-theme-bootstrap rpcd-mod-rrdns
cp .config.seed .config
make -j1 defconfig
python3 "$tools/check_userspace_config.py" .config
# Keep compiler workers within a desktop build host's memory budget.
jobs=4
for stage in tools/install toolchain/install target/linux/compile package/compile package/install; do
    make -j"$jobs" "$stage" V=s
done
echo 'Userspace experiment built in build_dir; NOT qualified for installation.'
