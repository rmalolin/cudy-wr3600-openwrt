/* SPDX-License-Identifier: GPL-2.0-only */
/* R77 board defaults are populated locally from the verified OEM file. */
#ifndef _SHIM_NVRAM_SEED_H
#define _SHIM_NVRAM_SEED_H
struct shim_nvram_seed {
	char name[36];
	char value[144];
};
#define SHIM_NVRAM_SEED_N 461
extern const struct shim_nvram_seed shim_nvram_seed[SHIM_NVRAM_SEED_N];
#endif
