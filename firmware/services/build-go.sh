#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-only
# Build the two static Go services from the source bundle and the pinned Go SDK.
set -euo pipefail
KIT=$(cd "$(dirname "$0")/.." && pwd)
INPUT=$(realpath "${1:?source directory}")
WORK=$(realpath -m "${2:?new build directory}")
(cd "$INPUT"; sha256sum -c "$KIT/sources.sha256")
mkdir "$WORK"
cd "$WORK"
mkdir sing-box AdGuardHome bin
tar -xf "$INPUT"/sing-box-*.tar.gz -C sing-box --strip-components=1
tar -xf "$INPUT"/AdGuardHome-*.tar.gz -C AdGuardHome --strip-components=1
tar -xf "$INPUT"/AdGuardHome_frontend.tar.gz -C AdGuardHome
test -f AdGuardHome/build/static/index.html
test "$(go env GOVERSION)" = go1.27.4
export GOTOOLCHAIN=local GOOS=linux GOARCH=arm GOARM=7,softfloat CGO_ENABLED=0
export GOMAXPROCS=1 SOURCE_DATE_EPOCH=1794096000
export GOFLAGS='-mod=readonly -trimpath -buildvcs=false -p=1 -gcflags=all=-l'
for app in sing-box AdGuardHome; do
  (cd "$app"; go mod download; go mod verify)
done
(cd sing-box; go build -tags=with_utls,with_clash_api,badlinkname,tfogo_checklinkname0 \
  -ldflags='-s -w -buildid= -checklinkname=0 -X github.com/sagernet/sing-box/constant.Version=1.14.4' \
  -o "$WORK/bin/sing-box" ./cmd/sing-box)
(cd AdGuardHome; go build \
  -ldflags='-s -w -buildid= -X github.com/AdguardTeam/AdGuardHome/internal/version.version=v0.107.80 -X github.com/AdguardTeam/AdGuardHome/internal/version.channel=release -X github.com/AdguardTeam/AdGuardHome/internal/version.goarm=7,softfloat' \
  -o "$WORK/bin/AdGuardHome" .)
sha256sum bin/*
