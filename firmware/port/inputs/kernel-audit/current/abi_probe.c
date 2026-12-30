#include <linux/module.h>
#include <net/cfg80211.h>
#include <linux/pci.h>
#include <linux/sched.h>
#include <linux/skbuff.h>
#include <linux/mm_types.h>

#define SIZE(type, name) const unsigned int cudy_size_##name = sizeof(type)
#define FIELD(type, field, name) const unsigned int cudy_off_##name = offsetof(type, field)
SIZE(struct module, module);
FIELD(struct module, init, module_init);
FIELD(struct module, exit, module_exit);
SIZE(struct device, device);
FIELD(struct device, dma_ops, device_dma_ops);
FIELD(struct device, dma_mask, device_dma_mask);
FIELD(struct device, coherent_dma_mask, device_coherent_dma_mask);
SIZE(struct pci_dev, pci_dev);
FIELD(struct pci_dev, dev, pci_dev_dev);
FIELD(struct pci_dev, irq, pci_dev_irq);
FIELD(struct pci_dev, resource, pci_dev_resource);
FIELD(struct pci_bus, number, pci_bus_number);
SIZE(struct task_struct, task);
FIELD(struct task_struct, alloc_lock, task_alloc_lock);
FIELD(struct task_struct, pi_lock, task_pi_lock);
const unsigned int cudy_pf_no_setaffinity = PF_NO_SETAFFINITY;
const unsigned int cudy_task_size = TASK_SIZE;
FIELD(struct task_struct, flags, task_flags);
FIELD(struct task_struct, stack, task_stack);
FIELD(struct task_struct, thread_info, task_thread_info);
FIELD(struct thread_info, cpu, thread_info_cpu);
FIELD(struct task_struct, cpus_mask, task_cpus_mask);
FIELD(struct task_struct, comm, task_comm);
FIELD(struct task_struct, prio, task_prio);
FIELD(struct task_struct, policy, task_policy);
FIELD(struct task_struct, pid, task_pid);
FIELD(struct task_struct, exit_state, task_exit_state);
SIZE(struct sk_buff, skb);
FIELD(struct sk_buff, len, skb_len);
FIELD(struct sk_buff, data_len, skb_data_len);
FIELD(struct sk_buff, data, skb_data);
FIELD(struct sk_buff, tail, skb_tail);
FIELD(struct sk_buff, end, skb_end);
FIELD(struct sk_buff, head, skb_head);
FIELD(struct sk_buff, cb, skb_cb);
SIZE(struct page, page);
static int __init cudy_probe_init(void) { return 0; }
static void __exit cudy_probe_exit(void) {}
module_init(cudy_probe_init);
module_exit(cudy_probe_exit);
MODULE_LICENSE("GPL");

SIZE(struct wiphy, wiphy);
SIZE(struct wireless_dev, wireless_dev);
FIELD(struct wiphy, registered, wiphy_registered);
FIELD(struct wiphy, vendor_commands, wiphy_vendor_commands);
FIELD(struct wiphy, n_vendor_commands, wiphy_n_vendor_commands);

SIZE(struct resource, resource);
FIELD(struct resource, start, resource_start);
FIELD(struct resource, end, resource_end);
