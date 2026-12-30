#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check resolved Kconfig before compiling the unqualified userspace experiment."""
from pathlib import Path
import sys

REQUIRED = ("netifd", "dnsmasq", "firewall4", "nftables-json", "dropbear",
            "luci-base", "luci-mod-admin-full", "luci-app-firewall", "luci-theme-bootstrap",
            "uhttpd", "uhttpd-mod-ubus", "libustream-mbedtls", "px5g-mbedtls", "wireless-regdb", "iw", "wifi-scripts", "wpad-basic-mbedtls")
FORBIDDEN = ("podkop", "sing-box", "openvpn", "wireguard", "kmod-wireguard",
             "tailscale", "zerotier", "strongswan", "mesh11sd", "batctl", "kmod-batman",
             "attendedsysupgrade", "luci-app-attendedsysupgrade", "owut",
             "luci-app-package-manager", "ppp", "luci-proto-ppp")


def check_config(text: str) -> list[str]:
    values = {}
    errors = []
    for line in text.splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            key, value = line.split("=", 1)
        elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
            key, value = line[2:].removesuffix(" is not set"), "n"
        else:
            continue
        if key in values:
            errors.append(f"duplicate Kconfig entry: {key}")
        values[key] = value
    expected = {"CONFIG_CPU_TYPE": '"cortex-a7"', "CONFIG_TARGET_ARCH_PACKAGES": '"arm_cortex-a7"',
                "CONFIG_USE_MUSL": "y", "CONFIG_USE_APK": "y", "CONFIG_SOFT_FLOAT": "y",
                "CONFIG_IMAGEOPT": "y", "CONFIG_VERSIONOPT": "y",
                "CONFIG_VERSION_NUMBER": '"25.12.6-userspace-candidate"',
                "CONFIG_VERSION_CODE": '"64900e756e"',
                "CONFIG_VERSION_REPO": '"file:///srv/cudy-userspace-unqualified"'}
    expected.update({"CONFIG_PACKAGE_" + package: "y" for package in REQUIRED})
    for key, value in expected.items():
        if values.get(key) != value:
            errors.append(f"required {key}={value}")
    for key, value in values.items():
        if key.startswith("CONFIG_PACKAGE_") and value in ("y", "m"):
            package = key.removeprefix("CONFIG_PACKAGE_")
            if package.startswith(FORBIDDEN):
                errors.append(f"excluded from first version: {package}")
    return errors


if __name__ == "__main__":
    errors = check_config(Path(sys.argv[1]).read_text())
    for error in errors:
        print(error, file=sys.stderr)
    raise SystemExit(bool(errors))
