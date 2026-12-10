# CPU-local storage

A CPU-local variable belongs to a **guest vCPU**. Guest tasks running on that vCPU use the same copy. Linux can move its carrier to another host CPU without changing the vCPU's stored data. The next access must still reach the same copy.

The design trades work on every CPU-local access for page-table updates when Linux schedules a carrier, plus about 1 MiB of fixed storage per possible host CPU. Guest task switches within one vCPU do not remap that storage.

The implementation separates three objects: an image **template** containing initial values, stable **backing storage** for each vCPU, and a **GS window** on each host CPU that maps the running carrier's backing. The template initializes the data once; the window provides a short address for accessing it afterward.

Here, a **host CPU** is a CPU visible to the Linux kernel running the endovisor. If that Linux runs inside a VM, its CPU topology determines the number of windows.

## The carrier owns the data

Each vCPU is carried by one Linux task. The carrier structure holds a pointer to a separately allocated backing region; the values are not embedded in Linux `task_struct`. The allocation stays at the same host virtual address throughout the carrier's lifetime. Guest tasks sharing a vCPU share these local values, while separate carriers have separate copies.

Consider the held-lock counter used by spin locks:

*Example declaration using `cpu_local_cell!`; the counter is defined by the spin-lock implementation.*

```rust
ostd::cpu_local_cell! {
    /// Tracks live spin locks on this virtual CPU.
    static SPIN_HELD: u32 = 0;
}
```

The macro places a `StaticCpuLocalCell<u32>` in the image's `.cpu_local` section. This object describes a cell's initial value and position in the template. Its live value is stored separately for every vCPU.

![The relocated image template is copied once into separate backing allocations for vCPU 0 and vCPU 1. Each allocation contains a header, padding to one page, and its private cell copy.](cpu-local-storage-layout.svg)

*Figure 1. Each carrier owns stable backing. The different counter values illustrate independent updates after initialization.*

The endovisor allocates each backing with `vzalloc`. Its first 4096 bytes contain the `VcpuRec` header and padding; the template's cells follow at offset 4096. The header includes the vCPU ID, interrupt flag, preemption word, and `self_ptr`, which holds the backing's stable host virtual address. This is host-kernel memory owned by the endovisor, separate from guest userspace mappings. The allocation is virtually contiguous; its physical pages need not be contiguous. The template starts on a page boundary, and cell construction rejects types needing alignment greater than 4096; the page-aligned copy preserves each cell's alignment.

Before the carrier first enters the guest, the endovisor copies the template from the sandbox's **relocated image** into that carrier's backing. Relocation matters when an initializer contains a pointer: the copied pointer must name the appropriate object in this sandbox. Two sandboxes get separate backing even when both contain a vCPU numbered zero.

The image entry table supplies the template bounds. The loader checks their relocations, ordering, writable range, page-aligned start, and maximum length of 1 MiB. The linker places an extra sentinel byte after the end so the end address remains inside a load segment; that byte is not part of the copied template. Initialization happens once per carrier, before its Rust entry point, rather than on every scheduling event.

## How a fixed GS offset selects the current vCPU

<div class="background">

**x86-64: the GS base.** A memory operand such as `gs:[offset]` adds the GS base to the offset to form a linear virtual address. The ordinary page-table translation then selects physical memory. In kernel mode Linux uses GS for the current host CPU's private data. Kernelet keeps that base and reserves a page-aligned window inside this area; the window's page-table entries can refer to a carrier's backing.

</div>

The window begins at GS offset 4096. Linux keeps its existing kernel GS base; the endovisor changes the window's page-table entries to select the running carrier's physical pages. The Linux patch preserves the preceding Linux data, including the stack canary, and forces page-backed per-CPU allocation so the window has dedicated vmalloc page-table entries. Remapping it therefore leaves the direct map and adjacent Linux variables intact.

There are **two different 4096-byte offsets**:

- `W = 4096`: the GS window's offset from the host CPU's GS base.
- `P = 4096`: the cells' offset from the beginning of a vCPU's backing.

Let `d` be a cell's position within the template. Its GS-relative operand is `W + P + d`. A header field instead uses `W + field_offset`; it does not add `P`.

`StaticCpuLocalCell::offset()` computes `d` by subtracting `__cpu_local_start` from the cell's address in the image, then returns `P + d`. Both image addresses move together when the sandbox image is relocated, so the subtraction is independent of its load address. The integer access adds `W` to select the window.

For example, the measured Asterinas image placed `SPIN_HELD` at template offset `0x2c`. The relevant instruction for loading it is:

*Instruction sketch; offset calculation and surrounding Rust code are omitted.*

```asm
mov eax, dword ptr gs:[0x202c]
```

Here `0x202c = W + P + 0x2c`. The template offset depends on the linked image; it is not a fixed ABI offset for this counter. The vCPU ID, at the beginning of the header, uses `gs:[W]` instead.

![A GS alias and a stable ordinary virtual address both map the same vCPU cell pages. The GS load translates directly to those pages without first loading the backing pointer.](cpu-local-storage-access.svg)

*Figure 2. The two arrows are page-table mappings to the same physical storage, not two memory copies or a pointer chain.*

The fast load does not first find Linux `current`, follow its carrier hooks, or load `self_ptr`. The page mapping already selects the current carrier's data. The fixed position of the cell within that data completes the address.

## Correctness across scheduling and interrupts

The invariant is: **before a carrier resumes guest execution, the window on its current host CPU maps that carrier's own backing**. Linux may move the carrier between CPUs; the backing and its contents remain unchanged.

### Mapping before execution resumes

![Before migration CPU 0 maps vCPU A. After migration CPU 1 maps the same stable backing, while CPU 0 may map another carrier.](cpu-local-storage-migration.svg)

*Figure 3. The carrier changes host CPU; the backing and the stored value stay in place.*

The endovisor uses Linux scheduling notifications to maintain the mapping. On schedule-out it restores the old host CPU's original window mappings and invalidates local TLB entries. On schedule-in it installs the arriving carrier's prepared page-table entries and invalidates local TLB entries before the carrier resumes. Initial attachment and final detachment perform the corresponding map and unmap operations too.

<div class="background">

**x86-64: TLB contexts.** The TLB caches virtual-to-physical translations. PCID allows translations for several address spaces to remain cached on one CPU, and global entries can survive an ordinary address-space switch. A changed page-table entry alone does not prove that a subsequent access will use the new translation. The implementation calls Linux's `__flush_tlb_all()` on that CPU to invalidate all local contexts, including global translations.

</div>

Mapping changes exclude local host interrupts. The schedule-in notifier also explicitly masks them, because Linux can have re-enabled hard IRQs before calling it. The notifier uses PTE addresses and values prepared earlier; it does not allocate memory or wait for the guest while updating the window.

After migration, the same GS-relative instruction runs using the destination CPU's GS base and its newly installed window. No CPU-local values are copied during this transition. A guest task switch within the same vCPU also leaves the backing unchanged.

The mapping follows the **carrier's host scheduling**, not each guest syscall. It can remain installed while that carrier runs guest kernel code, host services, or guest user code. CPU-local instructions execute in the guest kernel, where Linux's kernel GS base is active; the guest user's TLS state retains its normal meaning. This avoids adding an FS switch solely to identify CPU-local storage on every guest entry and return.

For example, carrier A can run on host CPU 0, be switched out, and later resume on host CPU 1. CPU 0 first restores its original window, and CPU 1 installs A's backing before resuming A. Another carrier may then use CPU 0's window. The next GS instruction issued by A reaches the same physical data through CPU 1's alias.

The mapping functions check that the window has the expected owner. After installing the PTEs and flushing the TLB, the map path reads `self_ptr` through GS and checks it against the carrier's backing address. This checks the translation used by the CPU, rather than only the PTE values just written.

### Stable pointers and guest pinning

Some operations span several instructions or borrow storage. They need an ordinary pointer that remains meaningful if the host schedules the carrier elsewhere.

The guest reads `self_ptr` through the GS window, obtaining the stable backing base `B`, then forms `B + P + d`. This pointer and the GS alias refer to the same physical cell. A guard must keep the operation on the same **guest vCPU**; host CPU migration does not change `B`.

Returning the address of the GS window would break this property. Once the carrier leaves host CPU 0, that CPU's window can map a different carrier. A retained pointer into that window could then access the other carrier's state. The `vrec()` and `cell_ptr()` paths return stable backing addresses instead.

### Interrupt reentry and compound updates

An address selecting the correct vCPU does not by itself exclude a handler accessing the same variable. The implementation treats three cases separately.

**Primitive integer cells** use single instructions for loads, stores, and supported wrapping arithmetic or bitwise updates. The specialized types are signed and unsigned 8-, 16-, 32-, and 64-bit integers, plus `usize` and `isize`. The access takes effect before or after a local interrupt. The current mapping selects the right copy if the host pauses or migrates the carrier.

**Other `Copy` types** use a short internal virtual-IRQ mask around the complete access. This includes multiword values and types such as `bool` or a user-defined wrapper that have no integer specialization. `SlotPin` records the preceding interrupt state, masks delivery if needed, obtains a stable pointer, performs the operation, and restores that state. Its internal restore does not recursively dispatch pending interrupts. A preemption guard alone is insufficient to prevent a torn multiword access.

**Checked multi-instruction updates** need protection against lost updates as well as a stable address. Held-lock accounting reuses the lock's existing guard to pin the guest vCPU and retries a local CMPXCHG if an interrupt changed the count. If the outer operation reads 10 and a handler adds 3, its attempt to replace 10 with 11 fails; it retries from 13 and publishes 14. An independent load followed by a store would lose the handler's increment.

The local CMPXCHG has no LOCK prefix because this cell has one guest executor, including its interrupt handlers, and no concurrent remote writer. Host migration preserves that ownership. This reasoning does not extend to shared header fields such as `pending`, which retain their atomic synchronization. The held-lock helpers also preserve checked overflow and saturating decrement rather than using the wrapping arithmetic API.

The traits and specialization macros in the Rust implementation select the integer or generic path at compile time. They do not introduce a runtime type lookup on each access.

A separate integer `load()` followed by `store()` is still two operations: a handler can run between them. Single-instruction addressing makes each primitive access local; it does not turn an arbitrary sequence into an indivisible update.

### Initialization and final release

The loader's bounds, relocation and alignment checks establish that each access selects initialized storage of the expected type. The host reservation and image metadata require a matching ABI; this implementation uses image ABI 11.

A carrier detaches its notifier and removes its local alias before final release. Before freeing the backing, the endovisor synchronously invalidates translations on all online CPUs, covering translations a privileged remote reader could have cached. It currently rejects `CONFIG_DEBUG_KMEMLEAK` and `CONFIG_PROC_KCORE`, whose scans do not participate in the alias protocol.

Guest pinning for an operation spanning instructions is distinct from preventing Linux from scheduling its carrier. The addressing mechanism permits host migration under a guest guard. Production still retains the existing host-preemption mirror and upcall-delivery policy. The correctness checker therefore also uses a copied test module that disables the mirror, permits IRQs under a preemption guard, and forces migration during an interrupted counter update. These checks exercise the mapping and interrupt contracts; they do not measure scheduling performance.

## The array-backed forms that remain

The template is used by `cpu_local_cell!`. Two existing forms continue to use arrays:

![Borrowed CpuLocal values and constructible CpuLocalCell values each keep one array slot per guest vCPU. The current ID, read through GS, selects the slot.](cpu-local-storage-arrays.svg)

*Figure 4. Array-backed objects are organized by variable; the template-backed region is organized by vCPU.*

`cpu_local!` creates a `CpuLocal<T>` containing one slot per supported vCPU. `get_with()` requires a guest IRQ guard when borrowing the current slot. When `T: Sync`, `get_on_cpu()` can share another slot according to `T`'s own synchronization rules. `StaticCpuLocal<T>` is an alias for this array-backed type, despite its name.

`CpuLocalCell<T>::new(init)` also constructs an array-backed object. It supports objects embedded in other structures or created outside the image template. Its local accesses use internal IRQ protection and index the array by the current vCPU ID. Reading that ID benefits from GS addressing, but the object itself is not copied into the GS region.

`StaticCpuLocalCell<T>` is the distinct template-backed type created by `cpu_local_cell!`. Its integer operations use the direct path in figure 2. Keeping these forms separate preserves constructible cells and guarded borrowing while optimizing frequently accessed copyable statics.

## Why the access path is faster

Before the GS window, a cell access established an internal preemption guard, found Linux `current` through GS, followed the carrier hooks to the vCPU record, read the vCPU ID, and indexed the variable's array. Releasing the guard updated the preemption state again. The guard machinery itself also needed the vCPU record, so one cell access could repeat parts of this lookup.

Following pointers creates dependent loads: the address of the next load is unavailable until the preceding one returns. Even with cache hits, this dependency limits overlap. Direct GS addressing removes this chain for integer template cells and header fields such as the preemption word. Integer cell accesses also avoid constructing an internal guard. The compiler selects the integer specialization at build time. GS still uses ordinary address translation and caches; it does not bypass memory access latency.

Guard reuse is a separate optimization. A spin lock already holds a guard that pins the guest task to its vCPU. Passing that guard into held-lock accounting avoids acquiring additional protection for the counter's loads and stores. Local CMPXCHG retries preserve an interrupt handler's updates without another guard. Consequently, a faster lock/unlock pair can reflect both guard reuse and GS addressing.

The cost moves to Linux's scheduling path. Each window installation or removal writes the PTEs for the carrier's actual backing pages and invalidates all local TLB contexts. Subsequent accesses may need to refill translations. A rough comparison is:

```text
net time saved = local accesses × saving per access
               - window transitions × added transition cost
```

A guest task switch within a running carrier does not itself incur a window transition. Carrier blocking, host preemption and migration do. A workload with many local accesses between host switches can amortize the mapping cost; a workload that frequently switches carriers may not. The measurements below do not give an isolated transition cost or a break-even switch rate.

An FS-based prototype also shortened local accesses, but required extra TLS transitions on guest entry and return. The GS window uses the kernel GS state already active during guest kernel execution, so it adds no corresponding FS switch per syscall. The prototype's measured syscall penalty explains why this implementation uses GS.

## What the measurements establish

### Isolated comparisons for this change

The [CPU-local measurement notes](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/test/benchmark/cpu-local/README.md) retain the methods and results. The syscall comparison fixes the archive, host kernel, toolchain, `release-lto` profile, memory grant and CPU affinity, using one guest vCPU and one enclosing Linux CPU. It takes medians across three rotated boots after warmup.

| Measurement | Mainline | Guard reuse | Guard reuse + GS |
|---|---:|---:|---:|
| `getppid` latency | 157.6 ns | 157.3 ns | 150.5 ns |
| Uncontended ordinary lock/unlock pair | 27.985 ns | 14.169 ns | 9.587 ns |
| Uncontended IRQ lock/unlock pair | 35.473 ns | 20.246 ns | 16.853 ns |

The lock rows come from a separate primitive experiment, also aggregated over three boots. For ordinary locks, guard reuse saves 13.816 ns per pair; adding GS saves another 4.582 ns, or 32.3% relative to guard reuse alone. The combined 65.7% reduction cannot all be attributed to GS. `getppid` improves by 4.5% overall and 4.3% relative to guard reuse alone. Most syscall work remains outside these local accesses.

Integer cell load/store pairs fall from 17.116 to 0.227 ns; the old path includes internal protection because the caller starts without a guard. These are per-pair averages in a hot repeated loop, not isolated memory-access latencies. Preemption guard pairs fall from 7.867 to 2.742 ns. Pipe latency falls from 3.5678 to 3.0130 microseconds, and bandwidth rises from 12790.53 to 14590.14 MB/s with both retained optimizations. The FS variant instead measures `getppid` at 204.4 ns, 29.9% slower than guard reuse alone.

These experiments show lower uncontended primitive costs and a net benefit for the measured syscall and pipe workloads. They do not establish the cost of host carrier switching, native-Asterinas equivalence, or application-wide speedups.

### Scheduling benchmarks and regression limits

The repository also measures context switching, hackbench, sysbench threads and schbench. A single-vCPU guest scheduling workload still exercises many CPU-local operations without necessarily switching its Linux carrier. In contrast, carrier sleep and wakeup can reach the host scheduling path. A scheduling benchmark's name alone does not identify which cost it isolates.

The available full CI comparison includes this GS design as part of the [combined optimization experiment](https://github.com/asterinas/kernelet-prototype/pull/50). That branch also changes allocation, TLS transitions, address-space scheduling state, preemption policy and other mechanisms. Its results are evidence about that combination, not an isolated GS experiment.

The following table compares mainline `033dc972d` with combined revision `2c1bf1bbd`. Each entry is the median of three consecutive runs on the same machine and host boot. Metric definitions, workload inputs and CPU assignments match between the two groups.

| Kernelet measurement | Mainline | Combined optimizations | Change |
|---|---:|---:|---:|
| hackbench, 1 vCPU | 2.719 s | 1.293 s | time -52.4% |
| hackbench, 8 vCPUs | 6.166 s | 1.354 s | time -78.0% |
| lmbench context-switch latency | 2.12 microseconds | 1.49 microseconds | latency -29.7% |
| sysbench thread latency | 8.60 ms | 3.44 ms | latency -60.0% |
| schbench, 8 vCPUs, P50 RPS | 2108 | 2148 | throughput +1.9% |
| schbench, 8 vCPUs, P99 request latency | 3780 microseconds | 5208 microseconds | latency +37.8% |
| schbench, 8 vCPUs, P99 wakeup latency | 85 microseconds | 56 microseconds | latency -34.1% |

The mainline samples are [48029194222](https://github.com/asterinas/kernelet-prototype/blob/d76f1a4f7c622c078bd3abc77b709eec044534eb/runs/48029194222.json), [48029200619](https://github.com/asterinas/kernelet-prototype/blob/d76f1a4f7c622c078bd3abc77b709eec044534eb/runs/48029200619.json) and [48029207800](https://github.com/asterinas/kernelet-prototype/blob/d76f1a4f7c622c078bd3abc77b709eec044534eb/runs/48029207800.json). The combined samples are [48326086923](https://github.com/asterinas/kernelet-prototype/blob/d76f1a4f7c622c078bd3abc77b709eec044534eb/runs/48326086923.json), [48326107066](https://github.com/asterinas/kernelet-prototype/blob/d76f1a4f7c622c078bd3abc77b709eec044534eb/runs/48326107066.json) and [48326128487](https://github.com/asterinas/kernelet-prototype/blob/d76f1a4f7c622c078bd3abc77b709eec044534eb/runs/48326128487.json).

The schbench request tail worsens in this comparison even though most other medians improve. Its third combined run also has only 1474 RPS, 15760 microseconds P99 request latency and 2692 microseconds P99 wakeup latency. Baseline tails fluctuate too: a [fourth run of the same mainline revision](https://github.com/asterinas/kernelet-prototype/blob/d76f1a4f7c622c078bd3abc77b709eec044534eb/runs/48212749633.json), outside the table's three-run group, records 2604 microseconds P99 wakeup latency. These observations show a tail-regression signal and substantial variation; they do not establish a statistically stable GS-induced regression.

The current evidence therefore supports faster common paths while leaving the GS contribution to scheduling tails unresolved. Isolating that contribution requires the same guard-reuse implementation with and without the GS window, measuring both scheduling tails and host carrier-switch frequency. Passing the migration correctness checker does not answer this performance question.

## How much memory the design allocates

### Linux's existing per-CPU allocation

Linux does not assign a universal fixed number of bytes per CPU. In Linux 6.12, the static size is the linked per-CPU section, with additional module and early dynamic reserves, alignment and allocator overhead. Later dynamic per-CPU allocations add more memory. The [first-chunk allocator](https://elixir.bootlin.com/linux/v6.12/source/mm/percpu.c) distinguishes the allocation unit's spacing from the pages actually retained.

For example, the pre-GS local Linux 6.12 build inspected for this chapter reports the following in its boot log:

```text
percpu: Embedded 43 pages/cpu s138624 r8192 d29312 u1048576
```

Here `s` is 135.375 KiB of static data, `r` is 8 KiB of module reserve, and `d` is 28.625 KiB of dynamic reserve: 43 pages, or 172 KiB, retained per CPU at boot. `u` is a 1 MiB allocation-unit stride, not 1 MiB of retained physical memory or free backed storage available for the GS window. These numbers describe this local configuration, not every Linux kernel or a matched before/after memory measurement of the PR.

### Fixed storage for each possible host CPU

The [Linux reservation patch](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/linux/patches/0004-gs-local-window.patch) adds the following fields after the existing 48-byte prefix of `fixed_percpu_data`:

*Added fields from `linux/patches/0004-gs-local-window.patch`; diff markers omitted.*

```c
char kernelet_padding[PAGE_SIZE - 48];
char kernelet_window[PAGE_SIZE + (1UL << 20)];
```

With 4 KiB pages, the window itself is 1028 KiB: one header page plus 1 MiB of cell capacity, or 257 pages. The preceding padding adds 4048 bytes. Together the declared static fields add **1,056,720 bytes per possible host CPU**, approximately 1032 KiB, before surrounding layout and allocator effects.

This storage has real physical pages. The patch forces page-backed per-CPU allocation, and the endovisor saves each window's original PTEs before replacing them. Those original pages remain allocated while a carrier's backing is mapped, because schedule-out must restore them. Even a sandbox with one small vCPU-local template does not reduce this fixed reservation. For 64 possible host CPUs, the added fields alone total about 64.50 MiB; this is charged once per host Linux instance, not once per sandbox.

Actual total physical-memory growth must be measured with matched builds: the patch also changes the first-chunk allocator from the default embedded choice to page mode, which changes alignment and reserve costs. The approximately 1 MiB per CPU is the main new static storage term, not an exact whole-kernel before/after measurement.

### Actual backing for each carrier

A carrier separately allocates `PAGE_SIZE + cpu_local_size` with `vzalloc`. If the template length is `S`, its data-page consumption is:

```text
carrier backing bytes = round_up(4096 + S, 4096)
```

The measured 80-byte template therefore needs 8 KiB of data pages per carrier, not the full 1028 KiB window capacity. Each created carrier has this backing even when Linux has switched it out. Different sandboxes allocate different copies.

The mapping machinery also adds a fixed 257-entry PTE array to each carrier, 2056 bytes on x86-64, and per-host-CPU mapping metadata holding 257 PTE pointers, 257 original PTE values, an owner and counters. The latter structure is 4136 bytes per `nr_cpu_ids` entry, approximately 4 KiB. Page tables, vmalloc bookkeeping and allocator rounding add further overhead.

Thus the dominant storage terms are about 1 MiB per possible host CPU plus page-rounded actual backing per carrier. These are occupancy terms for the new design, not all net additions: the old embedded vCPU header and array-backed static cells already consumed memory. The image retains a cell template, and borrowed or constructible local objects retain their arrays. Reducing the template size alone cannot remove the fixed per-host-CPU cost.

## Reading the implementation

Start with the macro and the two access paths, then follow the host cooperation:

1. [Cell declarations, specialization and stable-pointer access](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/vostd/src/cpu/local.rs): `cpu_local_cell!`, `StaticCpuLocalCell`, `cell_ptr`, `integer_cell`, and `SlotPin`.
2. [The shared header and template bounds](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/vostd/src/abi.rs): `VcpuRec` and `EntryTable`.
3. [Backing allocation and the initial copy](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/endovisor/carrier.c): `klet_carrier_new` and `klet_coro_main`.
4. [Window mappings and retirement](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/endovisor/local.c), called by the [scheduling notifiers](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/endovisor/sched.c).

The diagrams describe the implementation introduced by [PR #45](https://github.com/asterinas/kernelet-prototype/pull/45). The measured image's cell offset is an example; the layout constants and the distinction between a stable backing address and a GS alias are the properties the implementation relies on.
