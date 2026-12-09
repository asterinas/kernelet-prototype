# System design

The host tools, endovisor, and vOSTD cooperate to run kernelets inside Linux. runkl creates and configures a sandbox through the endovisor's user-space interface. The endovisor loads the image and supplies Linux tasks to carry its virtual CPUs. Inside the image, vOSTD turns host services into the Rust execution environment used by the kernel proper.

Component design explanations and interface specifications live in [Endovisor](../endovisor/README.md), [vOSTD](../vostd/README.md), and [runkl](../runkl/README.md). This directory supplies the system overview and reading route, retains chapters that span several responsibilities, and collects system-wide evaluation and [design proposals](proposals/README.md). New component explanations follow the directory boundaries in [How to read this book](../README.md#design-explanations-and-interface-specifications).

## Reading route

For motivation, basic concepts, and terminology, read [Why a kernel of your own](../introduction/why-a-kernel-of-your-own.md) first. [The first kernel we will run](../introduction/the-first-kernel-we-will-run.md) explains the example kernel used throughout the design. The route below preserves the order in which the mechanisms build on one another, independently of their directory and sidebar order.

1. [The endovisor UAPI](../endovisor/the-endovisor-uapi.md) explains what a host program can ask of the endovisor and how it creates carriers.
2. [The kernelet ABI](../vostd/the-kernelet-abi.md) introduces the tables exchanged by endovisor and vOSTD, the memory grant, and the first host services.
3. [Carrier hooks and patch overview](../endovisor/carrier-hooks.md) explains Linux's two carrier hooks and the rest of the Linux patch.
4. [Carriers](../endovisor/carriers.md) puts the kernelet on the Linux tasks that run it.
5. [Two stacks](../endovisor/two-stacks.md) explains how a carrier preserves kernelet stacks while obeying Linux's stack requirements.
6. [Into user mode and back](../vostd/into-user-mode-and-back.md) follows vOSTD's user execution API through a system-call round trip to Hello World.
7. [Tasks and virtual CPUs](../vostd/tasks-and-virtual-cpus.md) explains task scheduling and vCPU operations.
8. [Virtual interrupts](../vostd/virtual-interrupts.md) explains delivery, masking, and preemption, including the host mechanisms that support them.
9. [Sharing a processor politely](sharing-a-processor-politely.md) explains cooperation between guest critical sections and Linux scheduling.
10. [Stopping a kernelet](stopping-a-kernelet.md) follows guest shutdown, host termination, and forced eviction.
11. [Tenant memory on Linux's page tables](tenant-memory-on-linux-page-tables.md) explains address spaces, host page-table operations, and their use by vOSTD.
12. [What vOSTD adds on top](../vostd/what-vostd-adds-on-top.md) explains the ownership and synchronization that make those memory operations sound.
13. [What it costs](what-it-costs.md) evaluates the mechanisms together.

For the host runtime's container lifecycle and resource configuration, continue with [runkl design](../runkl/runkl-design.md).
