/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef CUDY_BOOT_POLICY_H
#define CUDY_BOOT_POLICY_H

#define CUDY_BOOT_PREVIOUS_ACTIVATE 0x100
#define CUDY_BOOT_HEALTHY_REASON 0x34
#define CUDY_BOOT_PENDING_REASON 0x35

#ifndef __ASSEMBLY__
static inline unsigned int cudy_boot_entry_reason(unsigned int reason)
{
	/* A onceboot native image must return to the committed factory slot. */
	return (reason & ~255U) | (reason & CUDY_BOOT_PREVIOUS_ACTIVATE ?
		CUDY_BOOT_HEALTHY_REASON : CUDY_BOOT_PENDING_REASON);
}

static inline unsigned int cudy_boot_success_reason(unsigned int reason)
{
	return cudy_boot_entry_reason(reason);
}
static inline unsigned int cudy_boot_reboot_reason(unsigned int reason)
{
    return (reason & ~255U) | CUDY_BOOT_HEALTHY_REASON;
}
#endif
#endif
