# 2026-11-28 Linux mm invariants and tenant page tables

- Status: Draft
- Author(s): Plucky923
- Discussion: First-principles analysis of Linux 6.12 (`x86_64`) user-space virtual memory invariants and concrete in-tree design for updating tenant page tables.
- Affected chapters: [Carrier hooks and patch overview](../carrier-hooks.md), [Carriers](../carriers.md), [Two stacks](../two-stacks.md), [Into user mode and back](../into-user-mode-and-back.md), [Stopping a kernelet](../stopping-a-kernelet.md), [Tenant memory on Linux's page tables](../tenant-memory-on-linux-page-tables.md), and [What vOSTD adds on top](../what-vostd-adds-on-top.md) (related proposal: 2026-11-16 Principles of API virtualization).
- Implementation or experiments: Static entry discovery and Linux 6.12 (`x86_64`) source audits are complete across Layer 3 VMAs, Layer 2 `mm->pgd` page tables, and module-exported APIs; prototyping and benchmarking the proposed `0`-VMA in-tree hardware page-table interface (`kernelet_pgd_apply()`) remain pending.

## Summary

This proposal analyzes how Linux 6.12 (`x86_64`) organizes user-space virtual memory around `struct mm_struct` (Layer 3 VMAs and Layer 2 `mm->pgd` hardware page tables), distinguishes structural designs from brittle workarounds, and specifies an in-tree design for realizing OSTD's `VmSpace` and `CursorMut` without hardware virtualization.

First-principles analysis eliminates three classes of approaches: writing `CR3` directly outside `struct mm_struct` violates **Linux Invariant 1**; relying solely on Linux's existing driver-oriented module exports cannot match OSTD's `CursorMut` semantics at near-native performance; and writing `mm->pgd` directly out of tree (both with a VMA and with `0` VMAs) breaks **Linux Invariant 3** (and **Linux Invariant 2** under `0` VMAs) and drifts silently across LTS releases. Because Linux must remain the sole in-tree writer of `mm->pgd`, only two viable in-tree batched designs remain inside `mm/kernelet_mm.c`: a **`0`-VMA direct hardware page-table interface** (`kernelet_pgd_apply()`) and an **in-VMA batched interface** over one dedicated `VM_PFNMAP` VMA (`kernelet_vm_apply()`).

We propose the **`0`-VMA + `kernelet_pgd_apply()`** design (with the single-VMA interface as a parallel alternative): marking Kernelet address spaces with a single `MMF_KERNELET` bit in `mm->flags`, isolating batched page-table updates and TLB flushing in `mm/kernelet_mm.c` (with no `mmap_lock` on any page-table edit, page-table pages drawn from a sandbox-owned pool so that applying changes never sleeps, and RCU reclamation of PTE pages that `UNMAP` empties), keeping direct hardware user copies via validated exception tables, and touching existing core files in only three small places (`coredump.h` for `MMF_KERNELET`, `exit_mmap()` in `mm/mmap.c`, and `do_user_addr_fault()` in `arch/x86/mm/fault.c`). Accepted Design and `prototype/` remain unchanged pending review and prototype benchmarks.

## Problem and motivation

### Two kernels sharing one machine

Hardware virtualization keeps two operating systems apart with CPU-enforced boundaries: virtual CPUs, two-dimensional page tables, and an isolated guest physical address space. **Removing hardware virtualization removes those boundaries.** Kernelet runs a second OS kernel inside Linux's kernel address space, so both kernels must share the **same hardware address translation, physical RAM, and host threads**. Because Linux is designed as the **sole owner** of these resources, letting both kernels coexist safely and efficiently is the root problem this proposal addresses.

### What the design must achieve

In this shared environment, the guest kernel keeps its own virtual-memory policies above OSTD's narrow mechanism interface (centered on the **non-sleeping page-table cursor `CursorMut`**, TLB flushes, and bounded physical frame allocation). Realizing that interface requires three goals:

- **Isolation:** confine each tenant strictly to its assigned physical memory and execution domain.
- **Host invariant safety across Linux LTS releases:** preserve Linux's internal kernel invariants with minimal host kernel changes so the host remains sound across kernel versions.
- **Near-native performance:** keep frequent memory operations competitive with hardware virtualization, which justifies forgoing it.

### Why these three goals conflict

With **isolation** fixed as a non-negotiable baseline, the tradeoff falls between **near-native performance** and **preserving Linux invariants across LTS releases**:

- **Staying on Linux's exported APIs preserves invariants, but hurts performance:** Linux's high-level virtual-memory APIs (VMA management under sleepable `mmap_lock`) preserve Linux's sole ownership of kernel state and cross-LTS stability automatically, yet add a redundant virtual-memory policy layer beneath the guest kernel and force OSTD's non-sleeping `CursorMut` through sleeping locks and host crossings.
- **Stepping below exported APIs recovers performance, but risks breaking Linux:** Operating directly on shared page tables or physical memory avoids those redundant layers and sleeping locks, yet breaks Linux's sole-owner assumption; other host subsystems continue acting on those structures as if Linux alone controlled them, putting host soundness and cross-LTS stability at risk.

Any design that steps below Linux's high-level interfaces to pursue near-native performance must therefore understand and uphold **Linux's internal shared-resource invariants**.

### Why Linux invariants are hard to know and maintain

Breaking Linux's sole-owner assumption exposes four orthogonal challenges around every shared resource:

- **Reachability:** Linux has no central internal gatekeeper; unrelated subsystems across the kernel can reach shared page tables and physical frames independently of the kernelet's call graph.
- **Implicitness:** Hardware validity does not imply Linux software validity; undocumented conventions are layered onto hardware bits, frame metadata, and kernel accounting.
- **Concurrency:** Synchronization goes far beyond ordinary locks, spanning lockless and NMI readers, cross-CPU TLB caching, RCU grace periods, asynchronous teardown, and atomic-context rules.
- **Drift:** Linux offers no internal stability guarantee across `.config` options or LTS releases, so paths and internal assumptions shift silently without compile-time errors.

### The need for a systematic analysis framework

Because of these four challenges, ad-hoc source inspection and routine testing cannot ensure completeness or track cross-version drift. Preserving Linux invariants safely requires a **systematic analysis framework**: first understanding Linux's memory subsystem as a coherent system (from kernel documentation and core source) to derive invariants from first principles, and then using whole-kernel static analysis as evidence that no hidden host paths or configuration branches are missed.

## Proposed change

This proposal focuses on **user-space virtual memory management**. Following Linux's sole-owner premise, invariant risks arise only where Kernelet steps below Linux's exported APIs to modify shared internal state. Two parts of Linux memory management stay outside that boundary and are set aside here:

- **Kernel high-half mappings:** Linux owns and maintains the shared kernel high half (direct map, `vmalloc`, and `vmemmap`); Kernelet never modifies high-half page tables.
- **Physical memory management:** Linux retains whole-machine physical memory allocation, reclaim, and compaction through its exported allocator; Kernelet touches only its own allocated frames and does not modify Linux's physical-memory internals (discussed separately).

With these two Linux-owned areas set aside, we examine how Linux organizes memory and trace the remaining paths around a process's user address space.

### 1. How Linux organizes user-space virtual memory

Throughout this section, **`Linux:`** boxes explain background concepts, while **`Linux Invariant`** boxes state structural rules that Linux relies on for correctness and that any Kernelet design must preserve.

<div class="background">

**Linux Invariant 1: Every user-mode task must own a valid `struct mm_struct` (`task->mm != NULL`, with `task->active_mm == task->mm`), and Linux must remain in charge of loading its `CR3` from `mm->pgd`.** Linux uses `task->mm` as the sole software handle binding a user task to its hardware address space across the full lifecycle of `CR3` ([`active_mm.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/mm/active_mm.rst#L44)):

- **Switch:** In [`context_switch()`](https://elixir.bootlin.com/linux/v6.12/source/kernel/sched/core.c#L5294), `!next->mm` marks a kernel thread (keeping the previous task's `active_mm` in `CR3` without reloading it, known as lazy TLB); every runtime `CR3` switch converges on [`switch_mm_irqs_off()`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/mm/tlb.c#L498) reading `mm->pgd`.
- **Coherence:** Per-CPU `cpu_tlbstate`, PCID slots, PTI user-return root switching, and cross-CPU TLB shootdowns (`mm_cpumask(mm)`) all track hardware `CR3` through `mm_struct` ([`tlb.c`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/mm/tlb.c#L524)).
- **Entry:** User faults ([`do_user_addr_fault()`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/mm/fault.c#L1272)), NMI user checks ([`nmi_uaccess_okay()`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/mm/tlb.c#L1278)), and all user-VM syscalls or inspection paths locate the address space only through `task->mm`.
- **Teardown:** `exit_mm()` and `mm_count` (including kernel threads borrowing the `mm` via lazy TLB) keep `mm->pgd` alive until no CPU's `CR3` references it.

</div>

**Why Kernelet cannot write `CR3` directly outside `struct mm_struct` (Rejected):** Managing `CR3` directly would bypass Linux's virtual-memory layer, but breaks Linux Invariant 1 across scheduling, TLB/PCID/PTI tracking, fault entry, and teardown. Keeping that safe would require invasive host patches across LTS releases, so **every user-mode carrier thread must use a Linux-managed `struct mm_struct`**.

Given that every user carrier must use a `struct mm_struct`, notice that it pairs **two core structures**: a **software VMA tree (`mm->mm_mt`)** describing what virtual ranges *should* be mapped (permissions, backing store, and policies, guarded by sleepable VMA locks), and a **hardware page table (`mm->pgd`)** holding the *currently active* per-page translations walked by the CPU MMU (guarded by non-sleeping page-table spinlocks). Its relevant fields fall into four groups:

*Adapted from Linux v6.12 [`include/linux/mm_types.h`](https://elixir.bootlin.com/linux/v6.12/source/include/linux/mm_types.h#L790): `struct mm_struct`.*

```c
struct mm_struct {
	// 1. Software virtual-range view (VMA tree) and VMA locks
	struct maple_tree mm_mt;                        // VMA tree indexing `[vm_start, vm_end)`
	int map_count;                                  // Number of VMAs in `mm_mt`
	unsigned long task_size;                        // Upper bound of user virtual address space
	struct rw_semaphore mmap_lock;                  // Sleepable rwlock guarding reads/writes of `mm_mt`, `map_count`, and VMAs
	int mm_lock_seq;                                // Sequence counter paired with `mmap_lock` for per-VMA read locks

	// 2. Hardware page-table root, accounting, and page-table locks
	pgd_t *pgd;                                     // Root page table loaded into `CR3` (allocated once, freed when `mm_count == 0`)
	spinlock_t page_table_lock;                     // Guards upper table entries (`PGD`/`P4D`/`PUD`); PMD/PTE use split `ptdesc->ptl`
	pgtable_t pmd_huge_pte;                         // THP deposit list under `page_table_lock` (`!CONFIG_SPLIT_PMD_PTLOCKS`; `check_mm()` asserts `NULL`)
	seqcount_t write_protect_seq;                   // Serializes `fork()` PTE write-protection against lockless `gup_fast()` reads
	atomic_long_t pgtables_bytes;                   // Atomic total bytes of page-table pages (`check_mm()` asserts `0` on free)
	struct percpu_counter rss_stat[NR_MM_COUNTERS]; // Per-CPU resident page counters (`check_mm()` asserts `0` on free)

	// 3. Hardware TLB context and lifecycle (atomics and bitops)
	mm_context_t context;                           // Arch TLB/PCID state (immutable `ctx_id`, atomic `tlb_gen`)
	atomic_t tlb_flush_pending;                     // Atomic indicator of an active batched TLB flush
	atomic_t tlb_flush_batched;                     // Atomic reclaim-unmap batched TLB flush state (flushed under `ptdesc->ptl` before PTE reuse)
	atomic_t mm_users;                              // Atomic active-user count (`0` triggers `exit_mmap()`)
	atomic_t mm_count;                              // Atomic structural refcount incl. lazy TLB (`0` frees `pgd`)
	struct work_struct async_put_work;              // Runs `exit_mmap()` / `mmdrop()` on a kernel worker thread when dropped via `mmput_async()`
	unsigned long cpu_bitmap[];                     // Atomic `mm_cpumask(mm)` bitmask for cross-CPU TLB shootdowns

	// 4. Cross-subsystem hooks and atomic state flags
	unsigned long flags;                            // Atomic `MMF_*` bits (`MMF_UNSTABLE`, `MMF_OOM_SKIP`, `MMF_HAS_PINNED`, `MMF_VM_HUGEPAGE`)
	struct task_struct __rcu *owner;                // RCU canonical task for `memcg` charging (mutated under `alloc_lock`)
	struct mmu_notifier_subscriptions *notifier_subscriptions; // Secondary MMUs (attached under `mmap_lock` write lock)
	struct iommu_mm_data *iommu_mm;                 // IOMMU shared-virtual-addressing binding
	unsigned long numa_next_scan;                   // NUMA balancing VMA scan state
	struct { struct list_head list; unsigned long bitmap; } lru_gen; // MGLRU scan hook (linked under `lru_gen` lock)
};
```

Omitted fields cover process-loading metadata, VMA allocation hints and counters not checked by [`check_mm()`](https://elixir.bootlin.com/linux/v6.12/source/kernel/fork.c#L818), and optional feature-specific state that introduces no extra user page-table invariants.

The figure below shows how these two halves of `struct mm_struct` work together and how Linux paths reach them:

![High-level view of struct mm_struct showing VMA (software view), mm->pgd (hardware page tables), their locks, and normal vs. VMA-bypassing access paths](2026-11-28-linux-mm-invariants-mm-overview.png)

Below we first explain the locks on both halves, then trace paths that go through VMAs (Layer 3) and paths that bypass VMAs (Layer 2).

#### Locking Part 1: `mm_struct` and VMA locks (`mm->mmap_lock` and `vma->vm_lock`)

Linux protects a process's VMA tree (`mm->mm_mt`) with **two sleepable read-write locks**: one **process-wide `mm->mmap_lock`** and one **per-VMA `vma->vm_lock`** ([`mm_types.h`](https://elixir.bootlin.com/linux/v6.12/source/include/linux/mm_types.h#L876)). Both must be sleepable because callers may wait on disk I/O or memory allocation. Adding a per-VMA lock keeps frequent page faults from stalling behind one process-wide lock.

![Two-level VMA locking in struct mm_struct and how a writer editing VMA 1 interacts with concurrent readers and page faults](2026-11-28-linux-mm-invariants-vma-locks.png)

Every access to `mm->mm_mt` and its VMAs depends on two questions: **shared read or exclusive access**, and **one VMA or the whole `mm`**:

- **Read one VMA:** Take only that VMA's `vma->vm_lock` ([`lock_vma_under_rcu()`](https://elixir.bootlin.com/linux/v6.12/source/mm/memory.c#L6231), e.g., page faults), falling back to `mmap_read_lock(mm)` if that VMA is being edited.
- **Read multiple VMAs or the whole `mm`:** Take only `mmap_read_lock(mm)` (e.g., `/proc`; background memory reclaim uses non-blocking `mmap_read_trylock(mm)`).
- **Hold exclusive whole-`mm` access without changing VMAs:** Take only `mmap_write_lock(mm)` to exclude other `mmap_lock` users (e.g., `ptdump` or attaching an `mmu_notifier`).
- **Change any VMA:** Because single-VMA readers skip `mmap_lock` and whole-`mm` readers skip `vma->vm_lock`, a VMA writer (`mmap`, `munmap`, `mprotect`) must take **both** in order: `mmap_write_lock(mm)` first, then [`vma_start_write(vma)`](https://elixir.bootlin.com/linux/v6.12/source/include/linux/mm.h#L750) on each VMA it changes (untouched VMAs can still handle page faults in parallel).

#### Locking Part 2: Page-table locks (`mm->page_table_lock` and `ptdesc->ptl`)

Because the outer read locks from Part 1 allow multiple CPUs to access the same VMA at once, Linux uses **inner non-sleeping spinlocks** to protect updates to the page tables themselves ([`split_page_table_lock.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/mm/split_page_table_lock.rst#L10)).

<div class="background">

**Linux: `struct ptdesc` and page-table accounting.** A 4 KiB PTE page holds `512 × 8` bytes of hardware PTEs, leaving zero room inside the page for a lock. Instead, Linux stores each table's per-2 MiB split spinlock (`ptdesc->ptl`, enabled by default whenever `NR_CPUS >= 4`) in that physical page's companion 64-byte kernel descriptor (called `struct page` for data pages, and reinterpreted as **`struct ptdesc`** for page-table pages since Linux 6.6, [`mm_types.h`](https://elixir.bootlin.com/linux/v6.12/source/include/linux/mm_types.h#L457)). A page-table page is therefore bound to Linux's allocator across its whole lifetime:

- **On allocation (`pagetable_*_ctor()`):** Linux tags the 64-byte `struct ptdesc` as a page table, initializes `ptdesc->ptl` (embedded directly inside those 64 bytes on standard builds, or dynamically `kmalloc`'d as a pointer under `ALLOC_SPLIT_PTLOCKS` on lock-debug builds, [`mm_types.h`](https://elixir.bootlin.com/linux/v6.12/source/include/linux/mm_types.h#L478)), and adds `4096` to `mm->pgtables_bytes`.
- **On teardown (`free_pgtables()` / `pagetable_*_dtor()`):** Linux runs the exact reverse: clears the page-table tag, `kfree`s `ptdesc->ptl` if dynamically allocated, subtracts `4096` from `mm->pgtables_bytes`, returns the 4 KiB page to Linux's allocator, and asserts `mm->pgtables_bytes == 0` in [`check_mm()`](https://elixir.bootlin.com/linux/v6.12/source/kernel/fork.c#L818).
- **Why externally allocated table pages break:** If an ordinary 4 KiB page is inserted into `mm->pgd` without `pagetable_*_ctor()`, any Linux path that follows `*pmdp` to lock or free it treats the page's ordinary `struct page` bytes as `ptdesc->ptl`, causing spinlock deadlocks or metadata corruption on standard builds, invalid-pointer crashes under `ALLOC_SPLIT_PTLOCKS`, and negative `check_mm()` counts or double-frees on exit.

</div>

![Linux 6.12 page-table locks: which spinlock guards each page-table level, one-level-at-a-time updates, and why freeing page-table pages relies on outer locks plus TLB and RCU](2026-11-28-linux-mm-invariants-page-table-locking.png)

Inside the outer sleepable lock, inner spinlocks are acquired one level at a time (never the reverse, because sleeping inside a spinlock is forbidden; [`rmap.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/rmap.c#L21)):

- **Inserting a new `P4D`, `PUD`, or `PMD` table:** Allocate the zeroed page outside the lock, then lock `mm->page_table_lock`, write its address into the parent entry, and unlock.
- **Inserting a new `PTE` table or updating a 4 KiB mapping:** Lock the PMD page's `ptdesc->ptl` to set the parent PMD entry, or lock the PTE page's own `ptdesc->ptl` to update a 4 KiB PTE (each PTE page covers 2 MiB and has its own spinlock, so updates to different 2 MiB ranges do not block each other).
- **Freeing page-table pages:** [`free_pgd_range()`](https://elixir.bootlin.com/linux/v6.12/source/mm/memory.c#L189) frees lower page-table pages **without** acquiring `mm->page_table_lock` or `ptdesc->ptl` ([`pgtable-generic.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/pgtable-generic.c#L359)); instead, it relies on the outer `mmap_lock`, a TLB flush across all CPUs, and an RCU grace period ([`mmu_gather.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/mmu_gather.c#L268)).

#### Accessing PTEs through VMAs (Layer 3)

Normal Linux paths reach a user PTE through `mm->mm_mt`: they look up the covering [`struct vm_area_struct`](https://elixir.bootlin.com/linux/v6.12/source/include/linux/mm_types.h#L667), check whether the address is valid and what kind of memory it maps, and only then descend into `mm->pgd`.

Each `struct vm_area_struct` records the range boundaries, mapping flags, backing store, and callbacks ([`struct vm_operations_struct`](https://elixir.bootlin.com/linux/v6.12/source/include/linux/mm.h#L598)) that decide how Linux handles addresses in that range:

*Adapted from Linux v6.12 [`include/linux/mm_types.h`](https://elixir.bootlin.com/linux/v6.12/source/include/linux/mm_types.h#L667): `struct vm_area_struct`.*

```c
struct vm_area_struct {
	unsigned long vm_start;                    // Inclusive start address in `mm->mm_mt`
	unsigned long vm_end;                      // Exclusive end address in `mm->mm_mt`
	struct mm_struct *vm_mm;                   // Owning `mm_struct`
	pgprot_t vm_page_prot;                     // Default hardware page-table protection bits
	const vm_flags_t vm_flags;                 // Mapping flags (`VM_PFNMAP`, `VM_IO`, `VM_DONTCOPY`, etc.)
	struct file *vm_file;                      // Mapped file (`NULL` for anonymous memory)
	const struct vm_operations_struct *vm_ops; // Page-fault and lifecycle callbacks (`open`, `close`, `fault`)
};
```

The figure below traces all VMA-based access paths from their entry points through `mm->mm_mt` to `mm->pgd`:

![How Linux accesses page tables through VMAs: entry points, VMA lookup, and which paths reach mm->pgd](2026-11-28-linux-mm-invariants-vma-paths.png)

<div class="background">

**Linux: `VM_PFNMAP` and `_PAGE_SPECIAL`.** When Linux maps memory for a process, two kinds of 4 KiB physical pages are involved: the **data pages** that hold actual data, and the **page-table pages** that hold the PTEs pointing to them.

- **Ordinary memory (such as `malloc()` memory or a mapped file):** Linux owns the data pages and tracks each one with a `struct page` descriptor so it can reclaim, swap, migrate, or free them.
- **Externally managed memory (such as GPU memory, device registers, or externally managed RAM):** Linux does not own those data pages and must never reclaim or free them. To mark that boundary, Linux sets **`VM_PFNMAP`** on the VMA and **`_PAGE_SPECIAL`** on each leaf PTE. When kernel paths check a PTE with [`vm_normal_page()`](https://elixir.bootlin.com/linux/v6.12/source/mm/memory.c#L598), those flags make it return `NULL`, telling Linux to leave the **data pages** untouched.
- **Page-table pages are still owned by Linux:** `VM_PFNMAP` and `_PAGE_SPECIAL` exempt only the **data pages**, not the **page-table pages** underneath the VMA. As long as the VMA exists, Linux still walks those tables to read PTEs (outcome C above) and frees every lower page-table page when the process exits.

</div>

Tracing the three entry points shows what Linux still touches in `mm->pgd` under a `VM_PFNMAP` VMA compared with `0` VMAs:

**1. Same task (`current->mm`).** A task accesses its own address space through `current->mm` in two main ways:

- **VM syscalls (`mmap`, `munmap`, `mprotect`) and user page faults (`#PF`):** All of them look up the target address in `mm->mm_mt` first. With `0` VMAs, a user page fault stops at VMA lookup and delivers `SIGSEGV` without touching `mm->pgd`; with a VMA present, a fault allocates any missing upper page-table pages and calls `vma->vm_ops->fault`.
- **Process exit ([`exit_mmap()`](https://elixir.bootlin.com/linux/v6.12/source/mm/mmap.c#L1896)):** Even if no VM syscalls or host page faults ever run, dropping the last `mm_users` reference always enters `exit_mmap()`, which branches on whether `mm->mm_mt` has any VMA:
  - **With a VMA (including `VM_PFNMAP`):** Linux skips only the mapped data frames; it still clears leaf PTEs, tears down all lower page-table pages via [`free_pgtables()`](https://elixir.bootlin.com/linux/v6.12/source/mm/memory.c#L364), flushes TLBs across all CPUs, waits for RCU, and frees every lower page-table page before [`check_mm()`](https://elixir.bootlin.com/linux/v6.12/source/kernel/fork.c#L834) verifies zero remaining accounting. Every PTE and lower page-table page under a VMA must therefore follow Linux's format and accounting.
  - **With `0` VMAs:** Seeing no VMA, `exit_mmap()` skips all user page-table cleanup and frees only the root PGD page ([`mmap.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/mmap.c#L1911)). Any user page tables populated without a VMA must therefore be cleared and freed explicitly (with TLB flushes across all CPUs and an RCU grace period) before the `mm_struct` is freed.

![Path 1 (same task): how exit_mmap() tears down user page tables with a VMA vs. 0 VMAs](2026-11-28-linux-mm-invariants-exit-mmap.png)

**2. Another task (`task_struct -> mm`).** Other processes and kernel threads can look up a live task's `mm_struct` and inspect `mm->mm_mt`. How far they go depends on what covers the target address:

- **With `0` VMAs:** Every cross-task caller stops at VMA lookup and never enters `mm->pgd`.
- **With a `VM_PFNMAP` VMA:** All cross-task PTE writers (such as OOM reclaim [`oom_kill.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/oom_kill.c#L525) and page migration) stop at the VMA check, leaving `0` external writers. Read-only stats paths (`/proc/<pid>/{smaps,numa_maps}` and `move_pages()` queries) still walk `mm->pgd` to read leaf PTEs, while paths such as `cpuset` and `/proc/<pid>/clear_refs` stop at the VMA layer.
- **With ordinary VMAs:** External callers can both modify VMAs and rewrite leaf PTEs.

![Path 2 (another task): how cross-task callers reach mm->pgd under 0 VMAs, VM_PFNMAP, and ordinary VMAs](2026-11-28-linux-mm-invariants-cross-task.png)

**3. Background scanners and reverse mapping.** Unlike Paths 1 and 2, these kernel threads do not start from a specific task's syscall or PID:

- **Background scanners** (for example, reclaiming cold pages, compacting fragmented RAM, or merging 4 KiB pages into 2 MiB huge pages) walk internal lists of `mm_struct`s that have ordinary user mappings, inspect their VMAs, and update PTEs.
- **Reverse mapping** starts from a physical data page instead of a virtual address: when Linux needs to reclaim a physical page or truncate a mapped file, it follows links from that page's `struct page` back to every VMA and PTE mapping it so Linux can unmap it.
- **Effect of `VM_PFNMAP` and `0` VMAs:** Because both mechanisms operate only on ordinary Linux-managed data pages (`struct page`), they skip both `0` VMAs and `VM_PFNMAP` VMAs.

<div class="background">

**Linux Invariant 2: Every persistent user-space page-table mapping under `mm->pgd` must belong to a live VMA in `mm->mm_mt`.** Linux treats `mm->mm_mt` as the single source of truth for a process's user-space virtual memory layout, and relies on it in three ways:

- **Address allocation, copying, and teardown (Path 1):** Linux checks `mm->mm_mt` to know which user-space virtual addresses are in use, which mappings to copy on `fork()`, and which page tables to clear and free in [`exit_mmap()`](https://elixir.bootlin.com/linux/v6.12/source/mm/mmap.c#L1911) before [`check_mm()`](https://elixir.bootlin.com/linux/v6.12/source/kernel/fork.c#L834) verifies that `mm->pgtables_bytes` is zero. An empty VMA tree tells Linux that the entire user address space is free and has no user page tables to clean up.
- **Memory types and page faults (Path 1):** Linux uses the covering VMA's flags and callbacks (`VM_PFNMAP`, `vm_ops`) to tell normal Linux pages apart from externally managed frames ([`vm_normal_page()`](https://elixir.bootlin.com/linux/v6.12/source/mm/memory.c#L598)) and to handle user page faults. Any user fault outside a VMA raises `SIGSEGV`.
- **Cross-task access and background scans (Paths 2 and 3):** Other tasks, background scanners, and reverse mapping all inspect `mm->mm_mt` under `mmap_lock` or `vma->vm_lock` before deciding whether to skip or walk `mm->pgd`. Linux allows user PTEs without a covering VMA only during the brief teardown step inside `munmap()` while `mmap_lock` is held, never as a permanent state.

Keeping a covering VMA stays inside Linux's normal contract (so Linux still reads and frees the page tables beneath it). Keeping persistent user page tables with `0` VMAs stops all VMA-based paths in Paths 2 and 3, but breaks the Path 1 assumptions above, so it requires an explicit in-tree exception to keep `mm->mm_mt` empty, handle user faults, and tear down page tables on exit. Even then, Linux still has paths that read `mm->pgd` directly without checking VMAs, covered next.

</div>

#### Accessing PTEs directly (Layer 2)

In an operating system, a process's address space has two layers: **virtual-memory metadata** (protected by sleepable locks) and the **hardware page table (`mm->pgd`)** that the CPU MMU (and, when enabled, a device IOMMU sharing the address space) walks directly without locks. Beyond hardware translation itself, three read-only Linux paths must walk `mm->pgd` directly rather than going through VMAs: reading an active mapping needs only the hardware PTE, whereas creating, changing, or removing a mapping must update virtual-memory metadata, permissions, and accounting. Because none of these direct readers hold page-table spinlocks, each one imposes concrete requirements on every page-table writer.

**1. Interrupts, exceptions, and crash dumps (no blocking, no spinlocks).**

A kernel does not always run in normal process context. A non-maskable interrupt (NMI) or low-level hardware exception can preempt a CPU while it already holds address-space or page-table locks, and a crash handler runs after kernel lock state can no longer be trusted. Taking a sleepable lock or spinlock there risks deadlock or another crash, so inspecting an active mapping must walk `mm->pgd` without locks.

<div class="background">

**Linux: `perf` page-size sampling in NMI context.** When diagnosing TLB misses in a large-memory program (such as a database), developers can run `perf record --data-page-size` to see whether hot virtual addresses are mapped with 4 KiB pages or 2 MiB / 1 GiB huge pages. Linux configures a CPU hardware counter to interrupt execution periodically via a **non-maskable interrupt (NMI)**, which can preempt even IRQ-disabled kernel code so profiling has no blind spots. Because the hardware reports only the accessed virtual address and not its page size, the NMI handler must walk `current->mm->pgd` on the spot to see which page-table level holds the leaf mapping.

</div>

*Case study: [`perf_get_pgtable_size()`](https://elixir.bootlin.com/linux/v6.12/source/kernel/events/core.c#L7700).* On each hardware-counter NMI, `perf` invokes `perf_get_page_size(addr)`, which skips VMAs completely and walks `current->mm->pgd` directly from top to bottom. The figure below shows the four steps of that NMI walk alongside the three safeguards a concurrent page-table writer must maintain:

![Case study: NMI perf_get_pgtable_size() lockless walk on CPU B and the three concurrent safeguards required from a page-table writer on CPU A](2026-11-28-linux-mm-invariants-nmi-perf.png)

*Adapted from Linux v6.12 [`kernel/events/core.c`](https://elixir.bootlin.com/linux/v6.12/source/kernel/events/core.c#L7700): `perf_get_page_size()` and `perf_get_pgtable_size()`.*

```c
static u64 perf_get_page_size(unsigned long addr)
{
	local_irq_save(flags);
	mm = current->mm ? current->mm : &init_mm; // Never looks up a VMA in `mm->mm_mt`
	size = perf_get_pgtable_size(mm, addr);
	local_irq_restore(flags);
	return size;
}

static u64 perf_get_pgtable_size(struct mm_struct *mm, unsigned long addr)
{
	u64 size = 0;

	// Walks `pgd -> p4d -> pud -> pmd` with plain lockless reads (`READ_ONCE()`).
	// Returns early if any level is empty or maps a huge page (1 GiB / 2 MiB).
	pgdp = pgd_offset(mm, addr);
	pgd = READ_ONCE(*pgdp);
	// ... same lockless step for `p4d` and `pud` ...
	pmdp = pmd_offset_lockless(pudp, pud, addr);

again:
	pmd = pmdp_get_lockless(pmdp);
	if (!pmd_present(pmd))
		return 0;
	if (pmd_leaf(pmd))
		return pmd_leaf_size(pmd);

	// Passes the address of the local variable `pmd` (not `*pmdp` in memory).
	// Inside, `pte_offset_map()` enters an RCU read section and checks `pmd_bad()`.
	ptep = pte_offset_map(&pmd, addr);
	if (!ptep)
		goto again;

	// Reads the leaf PTE to get the page size; never checks `_PAGE_SPECIAL`.
	pte = ptep_get_lockless(ptep);
	if (pte_present(pte))
		size = __pte_leaf_size(pmd, pte);
	pte_unmap(ptep);
	return size;
}
```

**Concurrent page-table edits during an NMI walk.** In any multi-threaded process, two threads share `mm->pgd` on different CPUs: Thread 1 on CPU A may modify the page table while Thread 2 on CPU B is interrupted by a `perf` NMI walking it. On a pointer tree like `mm->pgd`, any write falls into one of three exhaustive operations, each guarded by one rule:

1. **Updating a single entry (leaf PTE or parent entry):**
   - *Problem:* If the writer updates the 64-bit entry non-atomically, or if the compiler loads `*pmdp` twice on the reader side while `munmap()` clears it to `0` or `khugepaged` turns it into a 2 MiB huge page, the NMI can pass a check on the old value and then dereference the new value (`0` or user data) as a page table ([`mmu.c`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/kvm/mmu/mmu.c#L3107)).
   - *Fix:* Use one atomic 64-bit store on the writer side and one `READ_ONCE()` load per level on the reader side.
2. **Inserting a new lower page-table page (page fault or huge-page split):**
   - *Problem:* A newly allocated 4 KiB page may still contain old bytes. If the new parent entry becomes visible before the page is zeroed, the NMI follows the pointer into garbage bytes and crashes.
   - *Fix:* Zero the new page first, run `smp_wmb()` ([`pmd_install()`](https://elixir.bootlin.com/linux/v6.12/source/mm/memory.c#L439)) so zeroing cannot be reordered after publication, and only then write the page's address into the parent entry.
3. **Freeing an old lower page-table page (`munmap()` or huge-page collapse):**
   - *Problem:* An NMI that just read the parent entry already holds the address of the old table page `P`. If `P` is freed immediately and reused for ordinary user data, the NMI parses those data bytes as page-table entries and crashes.
   - *Fix:* Clear the parent entry, flush TLBs across all CPUs using or borrowing that `mm`, and wait for an **RCU grace period** ([`NMI-RCU.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/RCU/NMI-RCU.rst#L94), [`mmu_gather.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/mmu_gather.c#L232)) before freeing or reusing `P`.

The first two operations are solved purely by **atomic 64-bit accesses and compiler/memory barriers**, while only the third (**freeing intermediate page-table pages**) requires runtime **TLB + RCU** synchronization.

<div class="background">

**Linux: Read-Copy-Update (RCU).** Many kernel structures are read constantly across many CPUs and updated rarely, such as routing tables and directory caches ([`whatisRCU.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/RCU/whatisRCU.rst#L27)). A traditional read-write lock adds reader-side lock overhead and can deadlock inside an NMI. RCU avoids reader-side blocking locks by running a **four-step protocol** that splits every update into **removal** first and **reclamation** later ([`whatisRCU.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/RCU/whatisRCU.rst#L76)):

1. **Step 1: Readers read without blocking.** A reader loads the shared pointer and reads the object it points to, promising not to sleep until it finishes. *In Linux:* normal preemptible readers wrap this section in `rcu_read_lock()` / `rcu_read_unlock()` and load the pointer with `rcu_dereference()` ([`whatisRCU.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/RCU/whatisRCU.rst#L165)).
2. **Step 2: Writer swaps the pointer first, leaving `old` intact (Removal).** Instead of overwriting or freeing `old` (`0x1000`) in place, the writer prepares any replacement `new` (`0x2000`) in fresh memory and atomically swaps the shared pointer to `new` (or `NULL` to delete) at time `t = T`. Every reader arriving after `T` sees only `new` (or `NULL`), while older readers that loaded `0x1000` before `T` keep reading `old` safely. *In Linux:* writers publish the swap with `rcu_assign_pointer()` (or an atomic entry write for hardware page tables).
3. **Step 3: Wait for every CPU to pass a quiescent state (RCU grace period).** Because readers that started before `T` cannot sleep, once a CPU switches tasks, enters idle, or returns to user mode (called a **quiescent state**), every older reader on that CPU must have exited ([`whatisRCU.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/RCU/whatisRCU.rst#L762)). Linux tracks this with **one global per-CPU bitmap** shared across all RCU pointers, one round at a time:
   - At the start of Round `N`, every online CPU's bit is `1` (`[1, 1, 1, 1]`). Each CPU clears its bit to `0` once it passes a quiescent state (or RCU clears it directly if that CPU is already idle or in user mode).
   - Removals that happen after Round `N` has already started wait for the next round (`Round N + 1`), because some CPUs may have already cleared their Round `N` bit before reading the newly detached object ([`whatisRCU.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/RCU/whatisRCU.rst#L223)).
   - *In Linux:* a writer calls `synchronize_rcu()` to sleep until its round finishes, or `call_rcu()` to append `old` (via an embedded `struct rcu_head`) to the local CPU's callback list for that round without sleeping ([`whatisRCU.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/RCU/whatisRCU.rst#L199), [`whatisRCU.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/RCU/whatisRCU.rst#L536)).
4. **Step 4: Free all Round `N` objects safely (Reclamation).** Once the global bitmap reaches `[0, 0, 0, 0]`, the grace period ends and zero readers can still hold any object detached before Round `N`. *In Linux:* RCU wakes writers sleeping in `synchronize_rcu()` to run `kfree(old)` and executes each CPU's queued Round `N` callbacks to free the batch together. If Round `N + 1` has pending objects, RCU resets the bitmap to `[1, 1, 1, 1]` and starts Round `N + 1`.

```c
// Step 1 (Reader): no blocking lock; cannot sleep inside this section
rcu_read_lock();
p = rcu_dereference(global_ptr);         // Loads 0x1000 (old) or 0x2000 (new)
val = p->timeout;
rcu_read_unlock();

// Steps 2-4 (Writer): swap first -> wait for Round N -> free old
new_obj = kmalloc(...);                  // Copy: build replacement at 0x2000
new_obj->timeout = 10;
old_obj = global_ptr;
rcu_assign_pointer(global_ptr, new_obj); // Step 2 (t = T): atomic swap (or NULL)
synchronize_rcu();                       // Step 3: wait until global bitmap is [0,0,0,0]
kfree(old_obj);                          // Step 4: safe to free 0x1000 (or via call_rcu())
```

</div>

![Linux RCU four-step protocol: memory snapshots before, during, and after the atomic swap alongside the timeline and shared global Round N CPU bitmap](2026-11-28-linux-mm-invariants-rcu-bitmap.png)

<div class="background">

**Linux: RCU-managed page-table freeing.** Every detached 4 KiB lower page-table page (`PTE`, `PMD`, `PUD`, or `P4D` page) must be freed through Linux's global RCU grace period:

- **Why RCU is required:** Hardware page tables are walked concurrently by lockless readers in contexts that cannot take sleepable locks or spinlocks (such as NMIs and IRQ-disabled lookups).
- **Why RCU covers them automatically:** A CPU clears its bit in the global bitmap only when it passes a quiescent state (context switch, idle, user mode, or `cond_resched()`). While a CPU has interrupts disabled, preemption disabled, or is running an NMI, it cannot pass any quiescent state, so its bit stays `1` until it exits that section and reaches a quiescent state (for example, returning to user mode or switching tasks). On preemptible kernels, any explicit `rcu_read_lock()` thread preempted mid-read is tracked separately until `rcu_read_unlock()`, so one unified RCU grace period waits for all four reader types at once ([`NMI-RCU.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/RCU/NMI-RCU.rst#L94)).
- **Why freeing requires both TLB flush and RCU (hardware vs. software):** Clearing an 8-byte leaf PTE needs only a TLB flush (batched once per range before freeing the data pages) and no RCU wait. Freeing any detached 4 KiB lower page-table page (`PTE`, `PMD`, `PUD`, or `P4D` page) must clear its parent entry and then complete **both** steps before freeing or reusing the page ([`mmu_gather.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/mmu_gather.c#L232), [`mmu_gather.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/mmu_gather.c#L306)):
  - **Flush TLBs (for hardware MMUs):** `x86_64` CPUs cache intermediate page-table addresses in hardware paging-structure caches; flushing TLBs across all CPUs using or borrowing that `mm` ensures no hardware MMU walks into a freed table page.
  - **Wait for one RCU grace period (for software walkers):** Software walkers such as `perf` NMIs read page-table memory directly without using the TLB. Even though bare-metal TLB shootdown IPIs happen to wait for an in-flight NMI to exit, virtualized TLB flushes (`CONFIG_PARAVIRT`) can skip hardware IPIs, so RCU is what guarantees every software walker has exited.

</div>

**Beyond hardware rules: Linux's page-table format is a private, evolving in-tree contract.** Even if a page table strictly obeys the `x86_64` hardware manual, Linux's own readers assume every entry and table page was created by Linux's unified writers (`*_alloc()`, `*_populate()`, `set_pte_at()`), whose exact bit masks, metadata, and reclamation rules change across kernel versions and configurations:

- **Non-leaf flags (`_PAGE_DIRTY`):** `x86_64` hardware lets a non-leaf PMD omit `_PAGE_DIRTY`, but Linux's `*_populate()` always sets it (`_PAGE_TABLE`, [`pgtable_types.h`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/include/asm/pgtable_types.h#L221)) and `pmd_bad()` rejects entries without it ([`pgtable.h`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/include/asm/pgtable.h#L1099)); since Linux 6.5, omitting it traps `perf_get_pgtable_size()` in an infinite `goto again;` loop ([`core.c`](https://elixir.bootlin.com/linux/v6.12/source/kernel/events/core.c#L7736)).
- **Leaf software bits (`_PAGE_SPECIAL`):** `x86_64` hardware ignores software-reserved PTE bits, while Linux uses them for internal state such as `_PAGE_SPECIAL`, `_PAGE_SOFT_DIRTY`, and `_PAGE_UFFD_WP` ([`pgtable_types.h`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/include/asm/pgtable_types.h#L32)); omitting `_PAGE_SPECIAL` on external pages breaks `gup_fast()` (Part 2).
- **Security-feature bits (PTI and `_PAGE_ENC`):** Under Page Table Isolation (`PTI`), `mm->pgd` is an 8 KiB twin root whose top-level user entries must be mirrored across both roots with `_PAGE_NX` on the kernel copy ([`pti.c`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/mm/pti.c#L124)); under memory encryption (AMD SEV / Intel TDX), entries must also carry the runtime `_PAGE_ENC` mask ([`pgtable_types.h`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/include/asm/pgtable_types.h#L177)).
- **Table metadata and reclamation (`ptdesc` and RCU):** Linux pairs each allocated table page with initialized `struct ptdesc` metadata, split locks, and `mm->pgtables_bytes` accounting ([`pgalloc.h`](https://elixir.bootlin.com/linux/v6.12/source/include/asm-generic/pgalloc.h#L73)), and even its freeing policy shifts across releases (from `CONFIG_PARAVIRT`-only RCU freeing on `x86_64` in 6.12 to unconditional RCU freeing in 6.14).

Crash log dumps ([`dump_pagetable()`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/mm/fault.c#L352), [`show_fault_oops()`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/mm/fault.c#L522)) and AMD SEV confidential-VM handlers ([`vc_slow_virt_to_phys()`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/coco/sev/core.c#L526), [`snp_dump_hva_rmpentry()`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/virt/svm/sev.c#L375)) read `CR3` and walk `mm->pgd` with the same lockless pattern.

**2. High-frequency hot-path address translation (IRQ-off + RCU, no VMA or page-table locks).**

Unlike Part 1 (where NMIs *cannot* acquire locks), hot kernel paths skip VMA and page-table locks for *scalability*: looking up the physical page behind an already-mapped user address on every I/O or lock operation would serialize cores behind `mmap_lock`. Instead, Linux disables local interrupts (`local_irq_save()`), walks `mm->pgd` directly, and falls back to the VMA path only on a miss or special entry.

<div class="background">

**Linux: `gup_fast()` for Direct I/O, `io_uring`, and `futex`.** Two common operations must translate a user virtual address `buf` straight to its physical `struct page`:

- **Direct I/O (`O_DIRECT`) and `io_uring`:** Storage DMA writes directly to physical memory, so the kernel must look up `buf`'s physical `struct page` and increment its reference count ("pin" it) so Linux cannot swap or reclaim that page during DMA.
- **`futex` (user-space locks):** Shared locks can be mapped at different virtual addresses in different processes, so the kernel resolves the lock's user address to its underlying physical page to identify it uniquely.

`gup_fast()` (the lockless fast path of `get_user_pages()`) serves these lookups without `mmap_lock` or page-table spinlocks, falling back to the slow VMA path only when a page is unmapped or marked special.

</div>

*Adapted from Linux v6.12 [`mm/gup.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/gup.c#L3342) and [`mm/gup.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/gup.c#L2887): `gup_fast()` and `gup_fast_pte_range()`.*

```c
static unsigned long gup_fast(unsigned long start, unsigned long end,
		unsigned int gup_flags, struct page **pages)
{
	local_irq_save(flags);  // Implicit RCU read section + blocks TLB IPIs
	gup_fast_pgd_range(start, end, gup_flags, pages, &nr_pinned);
	local_irq_restore(flags);
	return nr_pinned;
}

static int gup_fast_pte_range(pmd_t pmd, pmd_t *pmdp, unsigned long addr, ...)
{
	ptep = pte_offset_map(&pmd, addr);
	pte = ptep_get_lockless(ptep);           // Single atomic read (`READ_ONCE()`)
	if (pte_special(pte))                    // Sole gatekeeper before touching `struct page`
		goto pte_unmap;                      // Stops immediately and falls back to VMA path

	folio = try_grab_folio_fast(pte_page(pte), 1, flags); // Increments `struct folio` refcount
	if (pmd_val(pmd) != pmd_val(*pmdp) || pte_val(pte) != pte_val(ptep_get(ptep))) {
		gup_put_folio(folio, 1, flags);      // Undo and fall back if PTE changed concurrently
		goto pte_unmap;
	}
	...
}
```

As another example of the same pattern, KVM's [`host_pfn_mapping_level()`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/kvm/mmu/mmu.c#L3105) calls `local_irq_save()` and walks `kvm->mm->pgd` with `READ_ONCE()` during guest page faults to check whether the host maps a VM's backing memory as 4 KiB, 2 MiB, or 1 GiB (only triggered if a process runs a KVM virtual machine).

**What Part 2 adds beyond Part 1:**

1. **Mark externally managed leaf PTEs with `_PAGE_SPECIAL`:** Unlike `perf_get_pgtable_size()` in Part 1 (which only reads the page size and ignores `_PAGE_SPECIAL`), `gup_fast()` attempts to increment a `struct page` / `struct folio` reference count on every ordinary leaf PTE *before* consulting any VMA ([`gup.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/gup.c#L2925)).
   - *Problem:* Ordinary Linux memory (`malloc()`, mapped files) leaves `_PAGE_SPECIAL` clear so `gup_fast()` can pin it at full speed. If externally managed data pages (device MMIO, GPU RAM, or Kernelet-owned guest frames) also omit `_PAGE_SPECIAL`, any `gup_fast()` lookup on that address will treat them as Linux-managed `struct page`s and corrupt reference counts or crash.
   - *Fix:* Always write externally managed leaf PTEs atomically with **`_PAGE_SPECIAL`** set (`pte_mkspecial()`), so `gup_fast()` stops immediately and falls back to the VMA path (cleanly returning `-EFAULT` under both `0` VMAs and `VM_PFNMAP`, [`gup.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/gup.c#L3418)).
2. **Same page-table concurrency and format rules as Part 1:** Because `local_irq_save()` places the CPU in an implicit RCU read section, `gup_fast()` and KVM rely on the exact same page-table safeguards from Part 1 (atomic 64-bit entry writes, zero + `smp_wmb()` on new table pages, TLB flush + RCU grace period on freed lower table pages, and valid Linux non-leaf flags such as `_PAGE_DIRTY`).

**3. Raw hardware page-table inspection (`mmap_write_lock`, no page-table spinlocks).**

Debugging and security-audit tools sometimes need to dump what the CPU MMU can *actually* translate in `mm->pgd`, without filtering through upper-level VMA metadata (otherwise mismatches between VMAs and hardware entries would go unseen). On Linux, reading `/sys/kernel/debug/page_tables/current_kernel` or `current_user` invokes **`ptdump`** ([`debug_pagetables.c`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/mm/debug_pagetables.c#L54)), which walks `current->mm->pgd` directly via [`walk_page_range_novma()`](https://elixir.bootlin.com/linux/v6.12/source/mm/pagewalk.c#L518) while formatting output into a `seq_file` buffer.

*Adapted from Linux v6.12 [`mm/ptdump.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/ptdump.c#L152): `ptdump_walk_pgd()`.*

```c
void ptdump_walk_pgd(struct ptdump_state *st, struct mm_struct *mm, pgd_t *pgd)
{
	mmap_write_lock(mm); // Sleepable lock: `seq_file` output may sleep, so spinlocks/RCU cannot wrap the walk
	while (range->start != range->end) {
		walk_page_range_novma(mm, range->start, range->end, &ptdump_ops, pgd, st);
		range++;
	}
	mmap_write_unlock(mm);
}
```

**What Part 3 adds beyond Parts 1 and 2:**

1. **Hold `mmap_lock` before freeing lower page-table pages while the address space is live (`mm_users > 0`):**
   - *Problem:* Because `ptdump` may sleep while formatting text output, it cannot disable interrupts, hold page-table spinlocks, or rely on RCU across the walk (sleeping triggers a context switch, letting an RCU grace period finish while `ptdump` is still mid-walk). Instead, `ptdump` takes **`mmap_write_lock(mm)`** (a read lock is insufficient because `munmap()` downgrades to `mmap_read_lock(mm)` before running `free_pgtables()`, [`pagewalk.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/pagewalk.c#L520)). If another thread freed a detached 4 KiB lower page-table page using only RCU without holding `mmap_lock`, `ptdump` could wake up holding a freed table pointer.
   - *Fix:* Any path that **frees** a 4 KiB lower page-table page while the address space is still live (`mm_users > 0`) must hold `mmap_lock` (read or write) so it is mutually exclusive with `ptdump`'s `mmap_write_lock(mm)`. By contrast, **inserting new lower table pages** or **updating/clearing 8-byte leaf PTEs** never frees a table page `ptdump` is walking, so those operations remain safe without `mmap_lock` (and once `mm_users` drops to `0` at `exit_mmap()`, no `ptdump` can open the `mm`).
2. **Same format rules as Part 1:** `walk_page_range_novma()` runs Linux's `*_bad()` checks on non-leaf entries (clearing entries it considers corrupted), and under `x86_64` PTI, `debugfs` can dump both `current_kernel` and `current_user`, requiring mirrored 8 KiB twin-root PGD entries ([`pti.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/arch/x86/pti.rst#L36), [`__pti_set_user_pgtbl()`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/mm/pti.c#L124)).

<div class="background">

**Linux Invariant 3: Even with `0` VMAs, `mm->pgd` remains a shared kernel page table read directly by Linux, so every update and teardown must follow Linux's internal rules.** Because `perf` NMIs, `gup_fast()`, and `ptdump` walk `mm->pgd` without page-table spinlocks, every writer must preserve three things:

- **Table allocation:** Allocate and link each lower page-table page the way Linux expects (with its `struct ptdesc` lock and accounting, and cleared before other CPUs can see it).
- **Entry format:** Write every entry atomically using Linux's own flags, not just what the CPU hardware requires (such as `_PAGE_SPECIAL` on external frames and Linux's required non-leaf flags).
- **Safe freeing:** Free a lower page-table page only after blocking sleepable walkers (`mmap_lock` while live), flushing TLBs across CPUs, and waiting for a global RCU grace period.

Because Linux changes these internal layouts, flags, and freeing rules across releases and build options, modifying `mm->pgd` outside Linux's own in-tree writers violates this invariant.

</div>

### 2. Deriving the design

#### What `CursorMut` requires and why existing exported APIs fall short

Section 1 established what Linux requires from any writer to `mm->pgd`. On the guest side, Asterinas splits virtual memory into two layers: the guest kernel (`Vmar` / `VmMapping`) owns all VMA policy (address allocation, file or anonymous backing, and copy-on-write policy), while OSTD's **`VmSpace` / `CursorMut`** abstracts only the hardware page table. A `CursorMut` locks a virtual address range and moves a current position (`va`) across 4 KiB slots to query and edit hardware PTEs:

*Adapted from Asterinas upstream (`ostd/src/mm/vm_space.rs` and `kernel/core/src/vm/vmar/vm_mapping.rs`): `handle_page_faults_around`, `handle_single_page_fault`, and `VmMapping::protect`.*

```rust
// 1. Multi-page fault-around: lock up to 16 pages and map scattered 4 KiB frames in a loop.
let preempt_guard = disable_preempt();
let mut cursor = vm_space.cursor_mut(&preempt_guard, &(start_addr..end_addr))?;
// Executed once per 4 KiB slot inside `start_addr..end_addr`:
if let (_, None) = cursor.query()? {
    cursor.map(frame.into(), page_prop);          // Maps 1 scattered 4 KiB frame at `va`, then `va += 4 KiB`
} else {
    cursor.jump(cursor.virt_addr() + PAGE_SIZE)?; // Skips an already-mapped slot inside the locked range
}

// 2. Copy-on-write on 1 page: unmap the old slot and map a fresh frame inside one locked session.
cursor.unmap(PAGE_SIZE);
cursor.jump(va.start)?;
cursor.map(new_frame.into(), prop);               // Must fail if the slot is still occupied
cursor.flusher().sync_tlb_flush();

// 3. `mprotect` over a whole `VmMapping`: update mapped slots in place, then flush TLBs once.
let mut cursor = vm_space.cursor_mut(&preempt_guard, &range)?;
while let Some(va) = cursor.protect_next(range.end - cursor.virt_addr(), op) {
    cursor.flusher().issue_tlb_flush(TlbFlushOp::for_range(va)); // Deferred: no per-page TLB shootdown
}
cursor.flusher().dispatch_tlb_flush();            // One batched TLB flush before dropping the lock
cursor.flusher().sync_tlb_flush();
```

From these call patterns, three core requirements define what the host page-table interface must support:

- **Locked range with a movable cursor:** Creating a `CursorMut` exclusively locks a virtual address range and tracks a current slot (`va`). Within one session, guest code combines reads (`query()`, `find_next()`, `jump()`) with writes, while `vOSTD` holds its own range lock and reads page tables directly without holding Linux locks back in guest code.
- **Scattered 4 KiB page-table edits:**
  - `map(frame, prop)` installs **one** 4 KiB physical frame at `va`, advances `va` by 4 KiB, and must fail if the slot is already mapped (never silently skipping it). Multi-page paths (`handle_page_faults_around`, `fork()`, `mremap()`) call `map()` in a loop with physically scattered frames.
  - `protect_next(len, op)` skips unmapped holes and updates the next mapped 4 KiB slot's RWX permissions in place atomically, keeping `_PAGE_SPECIAL` and hardware Accessed/Dirty bits intact.
  - `unmap(len)` clears all present mappings across `[va, va + len)`; single-page `unmap` is also paired directly with `map()` during copy-on-write and `mremap()`.
- **Decoupled, batched TLB flushing:** `map()` and `protect_next()` do not flush TLBs immediately; callers record affected ranges on `cursor.flusher()` and issue one batched range (or full-space) TLB flush before dropping the cursor lock, while `unmap()` flushes before freeing frames.

From first principles, the first question is whether Linux 6.12's existing module-exported VMA and `VM_PFNMAP` helpers can satisfy this contract directly. Because those helpers keep every lock and page table inside Linux, they preserve host invariants automatically, but they mismatch `CursorMut` in three ways:

![Mismatch between OSTD CursorMut operations and the VMA/PTE APIs Linux 6.12 exports to kernel modules](2026-11-28-linux-mm-invariants-exported-apis.png)

- **No matching granularity or overlap reporting:** Exported helpers sit at two extremes: **too coarse** (`vm_mmap()`, `vm_munmap()`, and `remap_pfn_range()` operate on whole VMAs or physically contiguous frames under **2 sleepable write locks**) or **too fine** (`vmf_insert_pfn_prot()` maps **one 4 KiB page per call** and silently succeeds on an already-mapped slot, turning an `N`-page edit into `N` boundary crossings, `N` lock acquisitions, `N` four-level walks, and `N` post-walk verification checks).
- **Missing permission-update and range TLB-flush APIs:** Linux 6.12 exports neither a batched permission-update helper nor a range TLB-flush helper (`flush_tlb_mm_range()`) to modules, forcing per-page callbacks through `apply_to_page_range()` plus a custom kernel export for TLB flushing.
- **No cross-operation batching:** `zap_vma_ptes()` takes `mmap_read_lock(mm)` and flushes the TLB on every call, so mixed cursor loops such as copy-on-write (`unmap` + `map`) or `mremap()` cannot combine `MAP`, `PROTECT`, and `UNMAP` edits under one lock acquisition per 2 MiB PTE table and one merged TLB flush.

#### Narrowing the design space

Combining Section 1's three Linux invariants with the `CursorMut` requirements above narrows the design space in four steps:

1. **Who manages `CR3`? (Linux `struct mm_struct` only)**
   By **Linux Invariant 1**, scheduling, TLB/PCID/PTI tracking, faults, and teardown all depend on `task->mm`. Self-managed `CR3` is a hard boundary and is ruled out.

2. **Who writes `mm->pgd`? (Linux in-tree code only)**
   Even when the caller is trusted, writing `mm->pgd` outside Linux `mm/` (with or without a VMA) creates **two fundamental architectural conflicts**:
   - **Shared private data without a stable contract:** `mm->pgd` is continuously read by Linux itself (under any VMA via `/proc` and teardown, and even with `0` VMAs via `perf` NMIs, `gup_fast()`, and `ptdump`; **Linux Invariant 3**). Because Linux treats page-table format, per-table metadata, and locks as private internals that evolve freely across kernel versions and configurations, out-of-tree writers are modifying another OS's private memory structure with no stable ABI and no compiler checks.
   - **Split control of concurrency and lifetime:** Safely freeing or reusing any lower page-table page depends on host-wide state that only Linux controls: waiting for in-flight readers across all host CPUs (via Linux's global RCU grace period and TLB flushes) and tearing down all tables if the host forcibly kills the process (`SIGKILL` or OOM, which also depends on **Linux Invariant 2** when no VMA covers those tables). Moving page-table writes outside Linux splits one shared resource's lifetime across two kernels.

   Keeping all page-table allocation, updates, and freeing inside Linux `mm/` avoids both conflicts and matches Linux's own kernel rule (Linux guarantees no stable internal kernel interface, [`stable-api-nonsense.rst`](https://elixir.bootlin.com/linux/v6.12/source/Documentation/process/stable-api-nonsense.rst#L10)): Linux remains the sole writer of `mm->pgd`, using its own locks, flags, and reclamation helpers under compile-time checks.

3. **Why must Linux provide a new batched interface? (in-tree ownership + `CursorMut` mismatch)**
   Because out-of-tree code cannot safely write `mm->pgd` directly (Decision 2), every `CursorMut` edit must go through Linux `mm/`. As the previous subsection showed, Linux 6.12's existing module-exported helpers preserve invariants automatically, but lack scattered 4 KiB batching, overlap detection, batched permission updates, and range TLB flushing. Achieving both host-invariant safety and near-native performance therefore requires Linux `mm/` to provide **one narrow batched interface** tailored to `CursorMut`'s `MAP`, `PROTECT`, and `UNMAP` edits.

4. **Which layer should that batched interface sit on? (`0` VMAs vs. one static `VM_PFNMAP` VMA)**
   Only two viable in-tree designs remain. Both preserve the two hard boundaries (**Linux Invariant 1** and **Linux Invariant 3**) by keeping Linux `mm/` as the sole writer of `mm->pgd` and batching `CursorMut` edits into a single crossing. They differ on **Linux Invariant 2**: whether to remove the redundant synthetic VMA layer and handle each side effect inside Linux (**Path A**, Layer 2) or keep one static `VM_PFNMAP` VMA to stay fully inside Linux's VMA model (**Path B**, Layer 3):

![Deriving the design: eliminating invalid paths down to the only two viable in-tree interfaces](2026-11-28-linux-mm-invariants-design.png)

Comparing the two viable in-tree paths directly:

- **Path A (Proposed: `0` VMAs + `kernelet_pgd_apply()`, Layer 2):**
  - *Why we choose it:* Guest `Vmar` already owns virtual-memory areas and range locking above `CursorMut`. Removing the redundant synthetic VMA layer underneath it avoids extra VMA lookups and shared `mmap_lock` / `vma->vm_lock` locking on every batch commit, and stops external `/proc` or `cpuset` paths from reaching or blocking the address space.
  - *Side effects of breaking Linux Invariant 2 (enumerable and solvable in tree):* Deliberately departing from Linux Invariant 2 introduces concrete side effects rather than an unsolvable conflict: adding a dedicated `MMF_KERNELET` flag in `mm->flags` (verifying `mm->map_count == 0` at entry; no VMA-insertion hooks are needed because Linux 6.12 has no cross-task or implicit path that inserts VMAs into a `0`-VMA Kernelet `mm`), handling tenant user faults and direct user-copy faults without `vm_ops->fault`, clearing the remaining entries and returning every page-table page to the sandbox's pool under `mmap_write_lock(mm)` in `exit_mmap()`, reclaiming emptied 4 KiB PTE pages under `mmap_read_trylock()` and RCU (while keeping upper directories until `exit_mmap()`), and re-auditing empty-VMA assumptions across major kernel upgrades. Section 3 solves each of these side effects explicitly inside Linux `mm/`.
- **Path B (Alternative: one static `VM_PFNMAP` VMA + `kernelet_vm_apply()`, Layer 3):**
  - *Strengths:* Preserves all three Linux invariants (**Invariants 1, 2, and 3**) natively with zero hooks in `mm/mmap.c` or `exit_mmap()`, so process exit, `CONFIG_PAGE_TABLE_CHECK`, and future kernel upgrades stay inside Linux's standard VMA model while delivering the same per-batch crossing and per-2 MiB `ptdesc->ptl` locking as Path A (modeled on [`insert_pages()`](https://elixir.bootlin.com/linux/v6.12/source/mm/memory.c#L2099)).
  - *Tradeoff:* Keeps a redundant Layer 3 VMA (`VM_PFNMAP | VM_IO | VM_DONTEXPAND | VM_DONTDUMP | VM_DONTCOPY | VM_SEALED`) underneath guest `Vmar`, adding a VMA lookup and a shared lock (`mmap_read_lock(mm)` or single-VMA read lock) on every batch commit, along with exposure to external `/proc` and `cpuset` paths.

### 3. Proposed design: `0`-VMA in-tree hardware page-table interface

#### 3.1 Architecture and ownership contract

The design separates page-table management cleanly across three layers:

- **Guest kernel and `vOSTD`:** Own virtual-memory policy, cursor range locking, per-cursor batching, direct-map cursor reads (requiring no host locks), and hardware user copies. They never write `mm->pgd` directly.
- **Host `endovisor`:** Pre-allocates each sandbox's page-table pool from Linux (charged to the sandbox's `memcg`), then forwards each array of recorded changes and each TLB flush to Linux.
- **Linux `mm/`:** Remains the sole allocator, writer, and reclaimer of `struct mm_struct` and `mm->pgd`, owning page-table locks, TLB flushes, and process-exit teardown.

![Proposed 0-VMA in-tree design showing end-to-end control flow and ownership boundaries across Kernelet, endovisor, Linux mm/, and mm->pgd](2026-11-28-linux-mm-invariants-architecture.png)

#### 3.2 Abstraction and interface

**Core idea: record the edits, then let Linux apply them together.** `vOSTD` keeps OSTD's `CursorMut` API, but its write operations `map`, `protect_next`, and `unmap` no longer change the page table themselves. Each one only records which entry should change, and how, in an array the cursor owns. When the changes must take effect, `vOSTD` hands the whole array to Linux in one `vm_apply` service call, and Linux applies every change in it. Two constraints lead to this design:

- **Only Linux writes the page table** (Section 2), so every change has to reach Linux.
- **One host call per page is too slow:** a call costs about 780 cycles ([What it costs](../what-it-costs.md)). Recording first and calling once pays that cost once for many pages.

**When the array is handed to Linux.** Usually when the cursor is dropped, when the cursor flushes the TLB, or when the array is full. Two cases cannot wait:

- **Before `unmap` returns:** the array is applied and the TLB flushed, because the guest kernel frees the unmapped frames right after `unmap` returns.
- **Before reading an address that still has a recorded change:** for example, `query` first hands over the array, so the cursor sees its own changes.

**What Linux sees.** Each Kernelet address space is an ordinary Linux `struct mm_struct` with three differences:

- **No VMAs:** the guest kernel's `Vmar` already records the mappings, so Linux keeps no second copy, and changing the page table needs no `mmap_lock`.
- **A marker bit, `MMF_KERNELET`:** Linux uses it to reclaim the page tables when the address space exits.
- **Page-table pages come from the sandbox's own pool:** when the sandbox is created, Linux pre-allocates a fixed pool of order-0 page-table pages charged to the sandbox's `memcg` (separate from the contiguous data grant, so every page is a genuine order-0 `struct ptdesc` page). At run time Linux takes page-table pages only from this pool and returns them to it, never asking the host allocator. Changing the page table therefore never sleeps, host memory pressure cannot stall the kernelet, and only an exhausted pool (the kernelet's own page-table budget running short) makes a change fail. The sandbox's page-table memory also has a fixed upper bound.

**The interface.** Each recorded change mirrors one `CursorMut` write operation:

*Proposed in-tree interface in `include/linux/kernelet_mm.h`.*

```c
// The kind of one recorded change, mirroring one `CursorMut` write operation.
enum kernelet_pte_op_kind {
	KERNELET_PTE_MAP,      // Map one 4 KiB frame into an empty slot
	KERNELET_PTE_PROTECT,  // Change the permissions of one mapped slot
	KERNELET_PTE_UNMAP,    // Clear every mapping in `[vaddr, vaddr + len)`
};

// One recorded page-table change.
struct kernelet_pte_op {
	enum kernelet_pte_op_kind kind;
	unsigned long vaddr;  // Target user virtual address
	unsigned long pfn;    // `KERNELET_PTE_MAP`: frame to map
	unsigned long len;    // `KERNELET_PTE_UNMAP`: bytes to clear
	unsigned int prot;    // `KERNELET_PTE_MAP` and `KERNELET_PTE_PROTECT`: read, write, execute
};

// Pre-allocates a pool of `nr` order-0 page-table pages charged to the caller's `memcg`.
struct kernelet_pt_pool *kernelet_pt_pool_create(unsigned int nr);

// Frees the pool once every page-table page has returned to `pool`.
void kernelet_pt_pool_destroy(struct kernelet_pt_pool *pool);

// Creates an address space with no VMAs whose page tables come from `pool`.
struct mm_struct *kernelet_mm_alloc(struct task_struct *owner, struct kernelet_pt_pool *pool);

// Applies `nr` changes in order, then flushes the TLB for `[start, end)` once.
// Applies all changes or, on `-ENOMEM`, none, and flushes in either case.
// Never sleeps; fails only when the pool has too few page-table pages.
int kernelet_pgd_apply(struct mm_struct *mm, const struct kernelet_pte_op *ops,
		       unsigned int nr, unsigned long start, unsigned long end);
```

The flush is part of the same call so that one flush covers both the changed entries and any page-table page the call detaches. A cursor that only needs a flush passes an empty array. An address space is released with Linux's usual `mmput()` or non-sleeping `mmput_async()`. When the last reference drops, a hook in `exit_mmap()` returns its page-table pages to the pool; the last reference may belong to a carrier rather than to `endovisor`, so `kernelet_mm_alloc()` records inside `mm/kernelet_mm.c` which pool each address space uses.

**Who calls it.** `endovisor` is part of the Linux kernel. When it creates a sandbox, it calls `kernelet_pt_pool_create()` to pre-allocate the page-table pool; its `vm_apply` service then passes the array and the flush range straight to `kernelet_pgd_apply()`. It does not check the frames: Section 3.5 explains why every frame that reaches it already belongs to the sandbox.

**Changes to existing Linux code.** All new logic lives in `include/linux/kernelet_mm.h` and `mm/kernelet_mm.c`, built under `CONFIG_KERNELET`. Existing files change in three small places: 1 line in `include/linux/sched/coredump.h` defines `MMF_KERNELET`, 2 lines in `exit_mmap()` (`mm/mmap.c`) call the teardown hook, and two 3-line hooks in `do_user_addr_fault()` (`arch/x86/mm/fault.c`) handle tenant user faults and direct user-copy faults before VMA lookup (Section 3.4). VMA-creation paths need no hook, because an audit of Linux 6.12 found no path that adds a VMA to a Kernelet address space from outside the tenant.

#### 3.3 From `CursorMut` to the page table

The guest kernel keeps calling OSTD's `VmSpace` and `CursorMut` APIs unchanged. Two typical cursor sessions show how the layers of Section 3.2 work together. `endovisor` only forwards the call, so the diagrams draw it together with Linux.

**Example 1: mapping 16 pages on a page fault.** Asterinas's `handle_page_faults_around` maps 16 neighboring 4 KiB pages under one cursor:

```rust
let mut cursor = vm_space.cursor_mut(&guard, &(start..start + 16 * PAGE_SIZE))?;
for frame in frames {
    cursor.map(frame, prop); // Called 16 times
}
drop(cursor);
```

```mermaid
sequenceDiagram
    participant G as Guest kernel
    participant V as vOSTD (CursorMut)
    participant L as Linux (via endovisor)

    G->>V: cursor_mut(range)
    Note over V: Take the vOSTD range lock
    loop 16 times
        G->>V: map(frame, prop)
        Note over V: Record one MAP in the array
    end
    G->>V: drop(cursor)
    V->>L: vm_apply (16 MAPs, no flush range)
    Note over L: Take a page-table page from the pool if needed
    Note over L: Lock the PTE page once, write 16 entries, unlock
    L-->>V: return
    Note over V: Release the range lock
```

The 16 `map()` calls only record changes, so the whole session costs one host call. The 16 pages lie in one 2 MiB span, which one PTE page covers, so Linux takes that page's lock once. No TLB flush is needed, because x86 needs none when an empty entry becomes valid.

**Example 2: unmapping 2 MiB.** The guest kernel unmaps an aligned 2 MiB range whose 512 pages are all mapped:

```rust
let len = 512 * PAGE_SIZE; // 2 MiB
let mut cursor = vm_space.cursor_mut(&guard, &(start..start + len))?;
cursor.unmap(len);
```

```mermaid
sequenceDiagram
    participant G as Guest kernel
    participant V as vOSTD (CursorMut)
    participant L as Linux (via endovisor)

    G->>V: unmap(2 MiB)
    Note over V: Read the 512 mapped frames from the page table
    V->>L: vm_apply (1 UNMAP, flush range)
    Note over L: Lock the PTE page once, clear 512 entries, unlock
    Note over L: The PTE page is now empty: detach it
    Note over L: Flush the TLB once
    Note over L: Return the PTE page to the pool after RCU
    L-->>V: return
    Note over V: Release the 512 frames
```

`unmap()` cannot wait for the cursor to be dropped: the guest kernel frees the frames as soon as it returns, so `vOSTD` collects their addresses into a per-vCPU fixed-size buffer (zero heap allocation; ranges with more mapped pages than the buffer holds run in chunks) and hands over the array at once, together with the range to flush. When the call returns, the TLB has been flushed, so `vOSTD` releases the 512 frames immediately (Section 3.5). The emptied PTE page goes back to the pool only after an RCU grace period, because Linux's lockless walkers may still be reading it.

**Inside `kernelet_pgd_apply()`.** Both examples go through the same four phases:

*Proposed `kernelet_pgd_apply()` in `mm/kernelet_mm.c` (simplified).*

```c
int kernelet_pgd_apply(struct mm_struct *mm, const struct kernelet_pte_op *ops,
		       unsigned int nr, unsigned long start, unsigned long end)
{
	struct kernelet_pt_pool *pool = kernelet_mm_pool(mm);
	LIST_HEAD(tables);
	LIST_HEAD(emptied);
	int err = 0;

	// 1. Take every page-table page the changes need, or change nothing.
	if (kernelet_pool_take(pool, kernelet_tables_needed(mm, ops, nr), &tables)) {
		err = -ENOMEM;
		goto flush;
	}

	// 2. Write the entries one 2 MiB span at a time, under the lock of its PTE page.
	for_each_span(span, ops, nr) {
		pte = kernelet_pte_lock(mm, span, &tables, &ptl); // Installs a taken page if missing
		kernelet_write_span(mm, pte, span);               // `MAP`, `PROTECT`, or `UNMAP`
		pte_unmap_unlock(pte, ptl);
	}
	kernelet_pool_put(pool, &tables); // Pages taken but not needed

	// 3. Detach the PTE pages that `UNMAP` emptied, unless `ptdump` is walking the table.
	if (kernelet_has_unmap(ops, nr) && mmap_read_trylock(mm)) {
		kernelet_detach_empty(mm, ops, nr, &emptied);
		mmap_read_unlock(mm);
	}

flush:
	// 4. Flush once for the requested range and the detached pages,
	//    then return the detached pages to the pool after an RCU grace period.
	kernelet_flush(mm, start, end, &emptied);
	kernelet_pool_put_after_rcu(pool, &emptied);
	return err;
}
```

Each phase follows from a Linux rule or from a Linux reader of the page table (Section 1):

| What Linux does | Why |
|---|---|
| Takes all page-table pages it needs before writing anything | Writing entries holds spinlocks, so nothing may be allocated then; taking the pages first also means a failed call changes nothing |
| Writes each 2 MiB span under the lock of its PTE page | Linux requires this lock to change an entry, and two cursors may install the same upper-level table at once. One PTE page covers 2 MiB, so the 16 pages in the example take the lock once |
| Sets `_PAGE_SPECIAL` on every mapping | Tells `gup_fast()` that the frame is not a Linux-managed page |
| Detaches an emptied PTE page only under `mmap_read_trylock()` | `ptdump` may sleep while walking the table, so only `mmap_lock` keeps it out; while it walks, the page stays and is reclaimed later |
| Flushes the TLB once, after all changes | One round of cross-CPU flushes covers the requested range and every detached PTE page, whose cached page-table entries the CPU must also drop |
| Reuses a detached PTE page only after a TLB flush and an RCU grace period | The CPU and Linux's lockless walkers (`perf` and `gup_fast()`) may still be reading it, as in Linux's own [`retract_page_tables()`](https://elixir.bootlin.com/linux/v6.12/source/mm/khugepaged.c#L1744) |

Writing entries never takes `mmap_lock`, because that lock protects VMAs, which a Kernelet address space does not have; only reclaiming an emptied PTE page tries it, to keep `ptdump` out.

**TLB flushing and `TlbFlusher`.** `vOSTD` cannot flush TLBs with bare `invlpg` and `VmSpace::cpus`, because only Linux tracks which physical CPUs cached the `mm` (`mm_cpumask(mm)`), which PCIDs remain live for switched-out threads, and which user-root entries PTI separates from kernel mode. Every flush therefore runs in `kernelet_pgd_apply()` via Linux's synchronous, non-sleeping `flush_tlb_mm_range()` (expanding `[start, end)` with `freed_tables = true` when PTE pages were detached, skipping when empty, and auto-promoting large spans to a full flush):

*Proposed `TlbFlusher` integration in `vOSTD` (`tlb.rs`, simplified).*

```rust
impl TlbFlusher<'_> {
    pub fn issue_tlb_flush(&mut self, op: TlbFlushOp) {
        // Merge into one range `[flush_start, flush_end)`;
        // promote to `0..TASK_SIZE_MAX` at >= 32 pages or `TlbFlushOp::for_all()`.
        self.merge_range(op);
    }

    pub fn dispatch_tlb_flush(&mut self) {
        if self.is_empty() { return; }
        // Send pending cursor edits and the merged flush range in one `vm_apply` call
        // (passes an empty array when only a flush is needed).
        vm_apply(self.space, self.take_pending_ops(), self.take_flush_range());
        self.drop_queued_frames(); // Flush is synchronous; no RCU wait needed
    }

    pub fn sync_tlb_flush(&mut self) {} // Already synchronous
}
```

`CursorMut::unmap()` folds any pending flusher range into its own `vm_apply` call so a cursor session never pays two flushes in a row. Nothing on the path sleeps except a wait for a contended `vOSTD` range lock, as today. Benchmarks have not yet measured this path.

#### 3.4 Lifecycle, faults, and direct user copies

**Creation and activation.** When `endovisor` creates a sandbox, it calls `kernelet_pt_pool_create()` to pre-allocate the sandbox's order-0 page-table pool (charged to the sandbox's `memcg`, separate from the contiguous data grant). `VmSpace::new()` calls `vm_create`, in which `endovisor` calls `kernelet_mm_alloc()` with that pool; `vOSTD` keeps `__pa(mm->pgd)` for cursor reads. `VmSpace::activate()` switches `current->mm` and `CR3` immediately through non-sleeping `kernelet_switch_mm()` and `mmput_async()`, so user addresses are live in hardware as soon as the space is active.

**Teardown.** Dropping a `VmSpace` calls non-sleeping `vm_destroy`, in which `endovisor` calls [`mmput_async()`](https://elixir.bootlin.com/linux/v6.12/source/kernel/fork.c#L1383) (eliminating `vOSTD`'s deferred `retire` list so exited spaces return page-table pages to the pool promptly without sleeping in `Drop`). When the last reference drops, `exit_mmap()` reaches its empty-VMA branch ([`mmap.c`](https://elixir.bootlin.com/linux/v6.12/source/mm/mmap.c#L1911)), where two added lines call `kernelet_exit_mmap()` after `mmap_write_lock(mm)`:

*Proposed in-tree teardown hook in `mm/mmap.c` (`exit_mmap()`).*

```c
	vma = vma_next(&vmi);
	if (!vma || unlikely(xa_is_zero(vma))) {
		mmap_read_unlock(mm);
		mmap_write_lock(mm);
		if (kernelet_mm_is_active(mm))
			kernelet_exit_mmap(mm);
		goto destroy;
	}
```

`kernelet_exit_mmap()` clears the remaining entries, flushes the TLB, and returns every page-table page to the sandbox's pool after an RCU grace period. A host-forced kill (`SIGKILL` or the OOM killer) takes the same path, so no page-table page is lost even if the guest never destroys the space. When the sandbox itself is destroyed, `kernelet_pt_pool_destroy()` waits until every page-table page has come back and then frees the pool pages back to Linux.

**User faults and direct user copies.** Because `VmSpace::activate()` switches `CR3` immediately, `VmReader` and `VmWriter` drop software page-table walking and copy directly through user virtual addresses using hardware translation (`rep movsb`).

<div class="background">

**x86-64: SMAP and exception tables (`.ex_table`).** When Supervisor Mode Access Prevention (`SMAP`) is enabled, kernel code cannot read or write user pages unless it temporarily sets `RFLAGS.AC = 1` with `stac` and clears it with `clac` afterward. Because a user pointer may be unmapped or invalid, kernel copy instructions are listed in an **exception table (`.ex_table`)** mapping each copy instruction to a recovery label. When a copy faults, Linux's `fixup_exception()` redirects execution to that recovery label instead of crashing the kernel. Linux searches only its own and loaded modules' exception tables, not a kernelet image's `.ex_table`.

</div>

In `vOSTD`, the fallible user-memory helpers wrap user accesses (`rep movsb`, `memset`, and atomic operations) in conditional `stac`/`clac`, and `endovisor` validates at image registration that every recovery address in the image's `.ex_table` lies inside `.text`. Both tenant user faults and direct user-copy faults enter `do_user_addr_fault()` ([`fault.c`](https://elixir.bootlin.com/linux/v6.12/source/arch/x86/mm/fault.c#L1272)), where two early carrier hooks intercept them before Linux checks the empty VMA tree:

*Proposed early fault hooks in `arch/x86/mm/fault.c` (`do_user_addr_fault()`).*

```c
	// 1. Kernel-mode copy fault (`!user_mode(regs)`), after SMAP checks and before `faulthandler_disabled()`:
	if (!user_mode(regs) && current->carrier_hooks &&
	    current->carrier_hooks->on_kernel_fault(regs, error_code, address))
		return; // Saves fault, clears `X86_EFLAGS_AC`, redirects `regs->ip` to validated `.ex_table` recovery

	if (unlikely(faulthandler_disabled() || !mm)) { ... }
	local_irq_enable();
	...
	if (!(flags & FAULT_FLAG_USER))
		goto lock_mmap;

	// 2. Tenant user-mode fault (`FAULT_FLAG_USER`), before `lock_vma_under_rcu()`:
	if (current->carrier_hooks &&
	    current->carrier_hooks->on_exception(regs, X86_TRAP_PF, error_code, address))
		return; // Enters the guest kernel directly, maps the page, skips empty `mm_mt`

	vma = lock_vma_under_rcu(mm, address);
```

- **User-mode `#PF` (`on_exception`):** interrupts are already enabled here, so `on_exception` enters the guest kernel directly (like `on_syscall`), maps the page, and skips the empty VMA tree (avoiding `SIGSEGV` and host segfault logs).
- **Direct user-copy `#PF` (`on_kernel_fault`):** this hook runs before `local_irq_enable()`, so it cannot invoke `USER_PAGE_FAULT_HANDLER` directly. Instead, it jumps to the image's validated `.ex_table` recovery label (deferring virtual IRQs while `AC = 1` or a copy fault is unread), letting `vOSTD` resolve the fault in normal context and retry. Any other host kernel fault bypasses the hook and follows Linux's normal path (`__ex_table` fixup to `-EFAULT`, or kernel oops).

#### 3.5 Why the path is safe

Two questions remain from Sections 3.2 to 3.4:

- **Why `unmap()` can release data frames at once.** Because `VmReader` and `VmWriter` access user memory through the CPU's MMU and TLB rather than walking `mm->pgd` through the linear map, the TLB flush inside `kernelet_pgd_apply()` revokes both user-mode accesses and concurrent kernel user copies in one step. Once `vm_apply` returns, no CPU can still reach the unmapped frames, so `vOSTD` releases them immediately without its old `rcu::synchronize()` wait.
- **Why `endovisor` needs no per-frame grant check.** `CursorMut::map` accepts only a `UFrame`, which the guest kernel, written in safe Rust, cannot forge, and `vOSTD` creates `UFrame`s only from the sandbox's data grant (the page-table pool is allocated separately by Linux and is never exposed to `vOSTD`'s frame allocator). Every frame that reaches Linux therefore already belongs to the sandbox, dropping the per-frame check of Accepted Design ([Tenant memory on Linux's page tables](../tenant-memory-on-linux-page-tables.md)); this guarantee rests on `vOSTD`'s frame allocator.

#### 3.6 Side effects of removing VMAs

Because Path A departs from **Linux Invariant 2** (`mm->map_count == 0`), every side effect of having no VMAs falls into one of eight items below. None compromises the core design:

| Side effect of `0` VMAs | Handling / impact |
|---|---|
| **Page faults find no VMA** (Linux would send `SIGSEGV`, log segfaults, and miss kernelet `.ex_table`) | Handled by `on_exception` and `on_kernel_fault` in `do_user_addr_fault()` before VMA lookup (Section 3.4). |
| **No `munmap()` path reclaims empty page tables while live** | Handled by `kernelet_pgd_apply()` detaching emptied 4 KiB PTE pages under `mmap_read_trylock()` and returning them to the pool after TLB flush + RCU (Section 3.3). |
| **`exit_mmap()` skips user page-table teardown on exit or `SIGKILL`** | Handled by the 2-line hook calling `kernelet_exit_mmap()` under `mmap_write_lock(mm)` (Section 3.4). |
| **Adding even one VMA would break teardown** (`free_pgtables()` would return pool pages to Linux's allocator) | Linux 6.12 has no external or implicit path that inserts a VMA into a `0`-VMA Kernelet `mm`; `kernelet_pgd_apply()` rejects any `mm` with `map_count != 0`. |
| **No secondary MMUs (`mmu_notifier` clients such as KVM or IOMMU SVA)** | `kernelet_pgd_apply()` does not emit VMA-level `mmu_notifier` callbacks, so Kernelet `mm`s must not attach secondary MMUs (normal carriers never do). |
| **Empty host views, debugging, and global OOM score** (`/proc/<pid>/{maps,smaps,statm,status}`, `ps`/`top`, `ptrace`, `process_vm_readv()`, `/proc/<pid>/mem`, host `coredump`, `perf` symbols, `uprobes`, `oom_badness()`) | All degrade cleanly without crashing the host (`-EIO`/`-EFAULT`, empty output, or raw addresses). Operators rely on per-sandbox `memcg` (`memory.max`) and `endovisor` stats rather than per-carrier `ps`/`top` or host `gdb`. |
| **Upstream empty-VMA bug and missing Linux `vDSO`** | Run a patched 6.12.x release with the [`migrate_to_node()`](https://elixir.bootlin.com/linux/v6.12/source/mm/mempolicy.c#L1082) fix (CVE-2024-56611), and boot with `ia32_emulation=0` (or intercept 32-bit entry, since `context.vdso == NULL`). |
| **Cross-LTS drift on empty-VMA assumptions** | Fixed 3-item upgrade audit: (1) new implicit VMA-insertion paths, (2) new code assuming `map_count == 0` implies empty low-half page tables, and (3) new VMA-less paths modifying or freeing page tables under `mmap_write_lock(mm)`. |

## Alternatives and tradeoffs

| Approach | Mechanism | Hot-path performance | Linux invariant safety | Cross-LTS maintainability | Kernel patch surface |
|---|---|---|---|---|---|
| **Self-managed `CR3` (Rejected)** | Kernelet writes `CR3` directly | High | Violates Invariant 1 | Very low (invasive arch/sched patches) | Large, invasive |
| **Existing exported APIs (Baseline)** | Static `VM_PFNMAP` VMA + existing module APIs | Low (`N` crossings, locks, walks per `N` pages) | Native (Linux owns all writes) | High | Minimal (`flush_tlb_mm_range` export) |
| **Out-of-tree direct writes (Rejected)** | `0` VMAs or dummy VMA + vOSTD writes `mm->pgd` | High | Breaks Invariant 3 (and Invariant 2 under `0` VMAs) | Low (silent Layer 3 / Layer 2 drift) | Small |
| **In-tree in-VMA interface (Alternative)** | Dedicated `VM_PFNMAP` VMA + `kernelet_vm_apply()` in `mm/kernelet_mm.c` | High (1 crossing/batch; keeps VMA lookup, shared read lock & external `/proc`/`cpuset`) | Native (satisfies Invariants 1, 2, and 3; automatic `exit_mmap()` teardown) | High (in-tree compile checks; fully inside Linux's VMA model) | Self-contained (`mm/kernelet_mm.c`, zero core hooks) |
| **In-tree `0`-VMA interface (Proposed)** | `MMF_KERNELET` (`0` VMAs) + `kernelet_pgd_apply()` in `mm/kernelet_mm.c` + `exit_mmap()` and `do_user_addr_fault()` hooks | High (1 crossing/batch; zero VMA lookup or `mmap_lock`; non-sleeping pool; inline empty-PTE reclaim; direct HW user copies) | Satisfies Invariants 1 and 3 natively; closes all enumerable Invariant 2 side effects in tree | High for Layer 2 (in-tree compile checks); 3 fixed empty-VMA audit items on major upgrades | Small (`mm/kernelet_mm.c` + 9 lines in `coredump.h`, `mm/mmap.c` & `arch/x86/mm/fault.c`) |

## Validation and evidence

- **Static audit (completed):** Whole-kernel static analysis and source audits of Linux 6.12 (`x86_64`) verified the VMA paths, direct `mm->pgd` readers, empty-VMA lookups, and module-exported VMA/PTE APIs behind the invariants and side-effect table above.
- **Scope limits:** The initial interface supports 4 KiB pages (reclaiming emptied 4 KiB PTE pages while upper directories stay until `exit_mmap()`; future 2 MiB huge pages require `CONFIG_TRANSPARENT_HUGEPAGE=y` for `pmd_special()`). `mm/kernelet_mm.c` supports PTI and 5-level paging natively, while `vOSTD`'s direct-map cursor walk currently assumes 4-level paging.
- **Runtime validation (pending implementation):** Build the prototype, stress-test concurrent mapping, unmapping, direct user copies, `ptdump`, `perf` NMIs, and `SIGKILL` on a debug kernel (with lock, RCU, atomic-sleep, and page-table checks enabled under PTI and SMAP), and benchmark Path A against both the module-exported baseline and Path B.

## Open questions

1. **Path A vs. Path B after benchmarking:** Once both in-tree interfaces are prototyped, is the measured throughput and latency gain of Path A (`0` VMAs) over Path B (one static `VM_PFNMAP` VMA) large enough to justify Path A's extra empty-VMA hooks and cross-LTS audit items?

## Decision and follow-up

Pending review.
