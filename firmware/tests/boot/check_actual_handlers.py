from pathlib import Path
import re, subprocess, tempfile
base = Path(__file__).resolve().parents[2] / 'port/kernel'
body = (base / 'bcm96764.c').read_text()
functions = []
for name in ('bcm96764_reboot', 'bcm96764_panic', 'cudy_boot_success_write'):
    match = re.search(r'static (?:int|ssize_t) ' + name + r'\(.*?\n\}', body, re.S)
    assert match, name
    functions.append(match.group())
source = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <string.h>
#include <sys/types.h>
#include "cudy-boot-policy.h"
#define __user
#define __iomem
#define loff_t long
typedef uint32_t u32;
typedef uint8_t u8;
struct file { int unused; };
struct notifier_block { int unused; };
static u32 reason;
static void *bcm96764_rr = &reason;
static unsigned char watchdog[32];
static int bcm96764_wdt_timer;
static int writes, barriers, logs, logged, copy_fault, timer_stops, watchdog_writes;
#define BCM96764_WDT_PHYS 0
#define BCM96764_WDT_HZ 50000000U
#define BCM96764_WDT_SECS 40U
#define WDT_CTL_REG 4
#define WDT_VAL_REG 8
#define WDT_CTL_START1 0xff00U
#define WDT_CTL_START2 0x00ffU
#define NOTIFY_DONE 0
#define PERIPH_VIRT(x) ((void *)watchdog)
static void del_timer_sync(int *timer) { assert(timer == &bcm96764_wdt_timer); ++timer_stops; }
static u32 readl_relaxed(void *p) { assert(p == &reason); return reason; }
static void writel_relaxed(u32 value, void *p) {
    if (p == &reason) { reason = value; ++writes; }
    else { assert(p == watchdog + WDT_CTL_REG || p == watchdog + WDT_VAL_REG); ++watchdog_writes; }
}
static int copy_from_user(void *out, const void *in, size_t n) { if (copy_fault) return 1; memcpy(out, in, n); return 0; }
static u8 cudy_panic_marker(void *message, u8 stage) { (void)message; (void)stage; return 0xee; }
static void bcm96764_mark(u8 stage) { reason = (reason & 0xffffffU) | ((u32)stage << 24); }
#define dsb(x) (++barriers)
#define pr_info(...) (++logs)
#define pr_info_once(...) (logs += !logged++)
#define pr_emerg(...) ((void)0)
""" + '\n'.join(functions) + r"""
static ssize_t ack(const char *data, size_t n) { long offset = 0; return cudy_boot_success_write(NULL, data, n, &offset); }
static void reset(u32 value) { reason = value; writes = barriers = logs = logged = copy_fault = timer_stops = watchdog_writes = 0; }
int main(void) {
    const char good[2] = {'1', '\n'};
    reset(0x7ef73435U);
    assert(ack(good, 2) == 2);
    assert(reason == 0x7ef73435U && !writes); /* Healthy default-native must still fall back on a runtime hang. */
    for (unsigned upper = 0; upper < 65536; ++upper) {
        u32 normal = (upper << 16) | 0x3400U;
        reset(cudy_boot_entry_reason(normal));
        assert(ack(good, 2) == 2 && (reason & 255U) == 0x35U);
        assert((reason & ~255U) == normal);
        assert(ack(good, 2) == 2 && logs == 1);
        assert(bcm96764_reboot(NULL, 0, NULL) == NOTIFY_DONE);
        assert((reason & 255U) == 0x34U && (reason & ~255U) == normal);
        assert(timer_stops == 1 && watchdog_writes == 5);
        assert(ack(good, 2) == 2 && (reason & 255U) == 0x34U);
        assert(bcm96764_panic(NULL, 0, NULL) == NOTIFY_DONE);
        assert((reason & 255U) == 0x35U); /* Panic during shutdown re-arms fallback. */
        reset(cudy_boot_entry_reason((upper << 16) | 0x100U));
        assert(ack(good, 2) == 2 && (reason & 255U) == 0x34U);
        assert(bcm96764_reboot(NULL, 0, NULL) == NOTIFY_DONE && (reason & 255U) == 0x34U);
        assert(bcm96764_panic(NULL, 0, NULL) == NOTIFY_DONE && (reason & 255U) == 0x34U);
    }
    for (unsigned value = 0; value < 65536; ++value) {
        char data[2] = {value & 255, value >> 8};
        if (data[0] == '1' && data[1] == '\n') continue;
        reset(0x7ef73435U);
        assert(ack(data, 2) == -EINVAL && !writes && !barriers && !logs);
    }
    for (unsigned n = 0; n < 64; ++n) {
        if (n == 2) continue;
        reset(0x7ef73435U);
        assert(ack(good, n) == -EINVAL && !writes);
    }
    reset(0x7ef73435U); copy_fault = 1;
    assert(ack(good, 2) == -EFAULT && !writes);
    return 0;
}
"""
with tempfile.TemporaryDirectory() as tmp:
    binary = Path(tmp) / 'check'
    subprocess.run(['cc', '-std=c11', '-Wall', '-Werror', '-I', base, '-x', 'c', '-',
                    '-o', binary], input=source, text=True, check=True)
    subprocess.run([binary], check=True, timeout=15)
print('Kernel boot policy and ACK checks passed')
