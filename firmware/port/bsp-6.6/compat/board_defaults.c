// SPDX-License-Identifier: GPL-2.0-only
#include "shim_nvram_seed.h"

/* Kept in its own compilation unit so the compiler cannot fold the template. */
const struct shim_nvram_seed shim_nvram_seed[SHIM_NVRAM_SEED_N]
__attribute__((section(".cudy_defaults"))) = {
	{ "WR3600_R77_DEFAULTS_41", "" }
};
