#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Both hooks reject the image, including sysupgrade -F's direct write path.
platform_check_image() {
    echo 'BLOCKED: preserve the factory slot; update from stock firmware over Ethernet.' >&2
    return 1
}

platform_do_upgrade() {
    platform_check_image "$@"
}
