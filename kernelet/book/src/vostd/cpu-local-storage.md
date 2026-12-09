# CPU-local storage

A CPU-local variable belongs to a **guest vCPU**. Guest tasks running on that vCPU use the same copy. Linux can move its carrier to another host CPU without changing the vCPU's stored data. The next access must still reach the same copy.

The implementation separates three objects: an image **template** containing initial values, stable **backing storage** for each vCPU, and a **GS window** on each host CPU that maps the running carrier's backing. The template initializes the data once; the window provides a short address for accessing it afterward.

## Where the values live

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

## How GS reaches the current copy

<div class="background">

**x86-64: the GS base.** A memory operand such as `gs:[offset]` adds the GS base to the offset to form a linear virtual address. The ordinary page-table translation then selects physical memory. In kernel mode Linux uses GS for the current host CPU's private data. Kernelet keeps that base and reserves a page-aligned window inside this area; the window's page-table entries can refer to a carrier's backing.

</div>

The window begins at GS offset 4096. The Linux patch preserves the preceding Linux data, including the stack canary, and forces page-backed per-CPU allocation so the window has dedicated vmalloc page-table entries. Remapping it therefore leaves the direct map and adjacent Linux variables intact.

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

## When an ordinary pointer is needed

Some operations span several instructions or borrow storage. They need an ordinary pointer that remains meaningful if the host schedules the carrier elsewhere.

The guest reads `self_ptr` through the GS window, obtaining the stable backing base `B`, then forms `B + P + d`. This pointer and the GS alias refer to the same physical cell. A guard must keep the operation on the same **guest vCPU**; host CPU migration does not change `B`.

Returning the address of the GS window would break this property. Once the carrier leaves host CPU 0, that CPU's window can map a different carrier. A retained pointer into that window could then access the other carrier's state. The `vrec()` and `cell_ptr()` paths return stable backing addresses instead.

## What happens when Linux schedules the carrier

![Before migration CPU 0 maps vCPU A. After migration CPU 1 maps the same stable backing, while CPU 0 may map another carrier.](cpu-local-storage-migration.svg)

*Figure 3. The carrier changes host CPU; the backing and the stored value stay in place.*

The endovisor uses Linux scheduling notifications to maintain the mapping. On schedule-out it restores the old host CPU's original window mappings and invalidates local TLB entries. On schedule-in it installs the arriving carrier's prepared page-table entries and invalidates local TLB entries before the carrier resumes. Initial attachment and final detachment perform the corresponding map and unmap operations too.

<div class="background">

**x86-64: TLB contexts.** The TLB caches virtual-to-physical translations. PCID allows translations for several address spaces to remain cached on one CPU, and global entries can survive an ordinary address-space switch. A changed page-table entry alone does not prove that a subsequent access will use the new translation. The implementation calls Linux's `__flush_tlb_all()` on that CPU to invalidate all local contexts, including global translations.

</div>

Mapping changes exclude local host interrupts. The schedule-in notifier also explicitly masks them, because Linux can have re-enabled hard IRQs before calling it. The notifier uses PTE addresses and values prepared earlier; it does not allocate memory or wait for the guest while updating the window.

After migration, the same GS-relative instruction runs using the destination CPU's GS base and its newly installed window. No CPU-local values are copied during this transition. A guest task switch within the same vCPU also leaves the backing unchanged.

The mapping follows the **carrier's host scheduling**, not each guest syscall. It can remain installed while that carrier runs guest kernel code, host services, or guest user code. CPU-local instructions execute in the guest kernel, where Linux's kernel GS base is active; the guest user's TLS state retains its normal meaning. This avoids adding an FS switch solely to identify CPU-local storage on every guest entry and return.

## Accesses and interrupt safety

An address selecting the correct vCPU does not by itself exclude a handler accessing the same variable. The implementation treats three cases separately.

**Primitive integer cells** use single instructions for loads, stores, and supported wrapping arithmetic or bitwise updates. The specialized types are signed and unsigned 8-, 16-, 32-, and 64-bit integers, plus `usize` and `isize`. The access takes effect before or after a local interrupt. The current mapping selects the right copy if the host pauses or migrates the carrier.

**Other `Copy` types** use a short internal virtual-IRQ mask around the complete access. This includes multiword values and types such as `bool` or a user-defined wrapper that have no integer specialization. `SlotPin` records the preceding interrupt state, masks delivery if needed, obtains a stable pointer, performs the operation, and restores that state. Its internal restore does not recursively dispatch pending interrupts. A preemption guard alone is insufficient to prevent a torn multiword access.

**Checked multi-instruction updates** need protection against lost updates as well as a stable address. Held-lock accounting reuses the lock's existing guard to pin the guest vCPU and retries a local CMPXCHG if an interrupt changed the count. If the outer operation reads 10 and a handler adds 3, its attempt to replace 10 with 11 fails; it retries from 13 and publishes 14. An independent load followed by a store would lose the handler's increment.

The local CMPXCHG has no LOCK prefix because this cell has one guest executor, including its interrupt handlers, and no concurrent remote writer. Host migration preserves that ownership. This reasoning does not extend to shared header fields such as `pending`, which retain their atomic synchronization. The held-lock helpers also preserve checked overflow and saturating decrement rather than using the wrapping arithmetic API.

The traits and specialization macros in the Rust implementation select the integer or generic path at compile time. They do not introduce a runtime type lookup on each access.

## The array-backed forms that remain

The template is used by `cpu_local_cell!`. Two existing forms continue to use arrays:

![Borrowed CpuLocal values and constructible CpuLocalCell values each keep one array slot per guest vCPU. The current ID, read through GS, selects the slot.](cpu-local-storage-arrays.svg)

*Figure 4. Array-backed objects are organized by variable; the template-backed region is organized by vCPU.*

`cpu_local!` creates a `CpuLocal<T>` containing one slot per supported vCPU. `get_with()` requires a guest IRQ guard when borrowing the current slot. When `T: Sync`, `get_on_cpu()` can share another slot according to `T`'s own synchronization rules. `StaticCpuLocal<T>` is an alias for this array-backed type, despite its name.

`CpuLocalCell<T>::new(init)` also constructs an array-backed object. It supports objects embedded in other structures or created outside the image template. Its local accesses use internal IRQ protection and index the array by the current vCPU ID. Reading that ID benefits from GS addressing, but the object itself is not copied into the GS region.

`StaticCpuLocalCell<T>` is the distinct template-backed type created by `cpu_local_cell!`. Its integer operations use the direct path in figure 2. Keeping these forms separate preserves constructible cells and guarded borrowing while optimizing frequently accessed copyable statics.

## Costs and lifetime boundaries

The GS window adds PTE updates and TLB invalidation when Linux switches carriers, and reserves a header page plus 1 MiB of cell capacity per possible host CPU. The current Linux patch declares this as per-CPU storage; it is not merely an unbacked virtual reservation. A carrier separately allocates a header page plus its actual template length, rounded to pages by the allocator. In the measured 80-byte-template image, the carrier needs two backing pages, not the full reserved capacity.

The mapping trades this host scheduling and space cost for shorter guest accesses without the FS prototype's extra syscall TLS switches. Frequent host switches can change that tradeoff; one instruction on the access path does not make the whole mechanism free.

A carrier detaches its notifier and removes its local alias before final release. Before freeing the backing, the endovisor synchronously invalidates translations on all online CPUs, covering translations a privileged remote reader could have cached. The implementation currently rejects `CONFIG_DEBUG_KMEMLEAK` and `CONFIG_PROC_KCORE`, whose scans do not participate in the alias protocol. The template metadata and self pointer require a matching host and image ABI.

This addressing mechanism requires guest pinning for operations spanning instructions; it does not require the host to stop scheduling that carrier. The current implementation still has the older preemption mirror and upcall-delivery policy. Adjusting that policy is separate from the GS mapping. Validation therefore also uses a copied test module that disables the mirror, permits IRQs under a preemption guard, and forces host CPU migration during an interrupted counter update.

## Reading the implementation

Start with the macro and the two access paths, then follow the host cooperation:

1. [Cell declarations, specialization and stable-pointer access](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/vostd/src/cpu/local.rs): `cpu_local_cell!`, `StaticCpuLocalCell`, `cell_ptr`, `integer_cell`, and `SlotPin`.
2. [The shared header and template bounds](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/vostd/src/abi.rs): `VcpuRec` and `EntryTable`.
3. [Backing allocation and the initial copy](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/endovisor/carrier.c): `klet_carrier_new` and `klet_coro_main`.
4. [Window mappings and retirement](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/endovisor/local.c), called by the [scheduling notifiers](https://github.com/asterinas/kernelet-prototype/blob/b796b5566290f397fcb203559daa246d9dcd11d6/kernelet/endovisor/sched.c).

The diagrams describe the implementation introduced by [PR #45](https://github.com/asterinas/kernelet-prototype/pull/45). The measured image's cell offset is an example; the layout constants and the distinction between a stable backing address and a GS alias are the properties the implementation relies on.
