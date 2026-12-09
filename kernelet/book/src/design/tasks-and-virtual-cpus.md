# Tasks and virtual CPUs

This chapter gives the kernelet what a real kernel has: thousands of tasks and a scheduler that decides which runs where. The hundred-line kernel has one task. A real kernel has a thread per tenant process, kernel threads for its own work, and a scheduler over them all. The chapter is shorter than you might expect, because the kernelet brings its own.

## Two levels

The design has **two levels**. Linux schedules a sandbox's **virtual CPUs**, a handful per sandbox, and knows nothing else about it. On each virtual CPU, the kernelet's own scheduler decides which kernelet task runs, for how long, and what preempts what.

```mermaid
flowchart TB
    subgraph K[" "]
        k0["<b>level 2: inside the sandbox, the kernelet's scheduler</b>"] ~~~ rq0
        k0 ~~~ rq1
        rq0["run queue of vCPU 0<br/>task A · task B · task C"] --> pick0["picks one"]
        rq1["run queue of vCPU 1<br/>task D · task E"] --> pick1["picks one"]
    end
    subgraph L[" "]
        l0["<b>level 1: Linux's scheduler</b>"] ~~~ c0
        l0 ~~~ c1
        l0 ~~~ o
        c0["carrier of vCPU 0<br/>(a Linux task)"]
        c1["carrier of vCPU 1<br/>(a Linux task)"]
        o["every other Linux task"]
    end
    pick0 ~~~ l0
    pick1 ~~~ l0
    pick0 -. runs on .-> c0
    pick1 -. runs on .-> c1
```

A **virtual CPU** is one of the processors a sandbox is given when it is created; a **carrier** carries one of them for the sandbox's whole life. Whatever the virtual CPU does, that Linux task does it: it runs the kernelet's tasks one after another, enters user mode for whichever tenant thread the kernelet picked, and sleeps in Linux when the virtual CPU has nothing to run. Which physical processor the carrier is on is Linux's business and changes without notice; the virtual CPU moves with it.

## The kernelet's tasks are its own

vOSTD's task layer is the real OSTD's code: a task is a function, a stack and a saved register set; switching tasks saves one set of callee-saved registers and loads another; waiting is a matter of OSTD's own wait queues. None of it involves Linux, which never sees a kernelet task at all. The two places where the machine shows through are the stack and the context switch, and both are familiar from chapter 9.

*Simplified from `vostd/src/task/mod.rs` and `vostd/src/task/kernel_stack.rs`: `build`, `KernelStack`.*

```rust
pub fn build(self) -> Result<Task> {
    let kstack = KernelStack::new_with_guard_page()?;          // the kstack_alloc service
    let mut ctx = TaskContext::new();
    ctx.set_instruction_pointer(kernel_task_entry_wrapper as usize);   // where the first switch lands
    ctx.set_stack_pointer(kstack.end_vaddr() - 16);
    Ok(Task { func: ..., data: ..., ctx, kstack, ... })
}

impl KernelStack {
    pub(super) fn new_with_guard_page() -> Result<Self> {
        let base = unsafe { (svc().kstack_alloc)() } as Vaddr;  // from the endovisor's pool
        if base == 0 { return Err(Error::NoMemory); }
        Ok(Self { base, size: KERNEL_STACK_SIZE })
    }
}
```

The context switch is OSTD's `switch.S`, byte for byte: save eight words (the stack pointer, six callee-saved registers and the return address), load eight, return on the other stack. It is the same idea as the endovisor's `klet_switch`, written on the Rust side, and it switches between two *kernelet* stacks, which is why the endovisor neither sees nor cares which of the kernelet's tasks is current. The endovisor remembers only where the kernelet was when it last left, and resumes there.

The kernel proper chooses the policy. It implements OSTD's `Scheduler` trait, a run queue per CPU with `enqueue`, `pick_next` and `update_current`, and registers it with `inject_scheduler` before it creates any task; OSTD calls those functions without knowing the type, which is how a scheduler written for a bare-metal kernel runs unchanged in a kernelet. If the kernel proper registers none, OSTD's own first-in-first-out scheduler is used, which is what the hundred-line kernel gets.

A test shows that the policy is the kernelet's and not Linux's. The test kernel in `poc/kernels/sched/src/lib.rs` injects a strict-priority scheduler with round-robin inside each level, a policy that Linux's fair scheduler, under which every carrier runs, would never produce, and the test `make -C poc sched-policy` checks every one of its switches against a model of the policy.

## The virtual CPU record

A carrier and the kernelet need a small amount of shared state per virtual CPU, and they need the kernelet to find it fast, since "which CPU am I on" is on the hottest path a kernel has. The **virtual CPU record** is that state: a C-layout structure the endovisor owns and both sides write.

*Simplified from `endovisor/kernelet.h`: `klet_vcpu_rec`.*

```c
struct klet_vcpu_rec {
	u32 vcpu_id;            /* which virtual CPU this is: CpuId::current() reads it */
	u32 nr_vcpus;
	atomic_t pending;       /* virtual interrupts raised and not yet taken: the next chapter */
	u32 preempt_info;       /* OSTD's preemption word: guard count and need-preempt bit */
	u32 irq_off;            /* the virtual interrupt flag, inverted */
	u32 mirrored;           /* the mirror of Linux's preemption count, two chapters on */
	u64 virq_ip;            /* where an upcall interrupted the kernelet: the next chapter */
	u64 space;              /* the tenant address space this vCPU has activated: see tenant memory */
	u64 stack_limit;        /* the bottom of the current task's kernelet stack */
	u64 stolen_ns;          /* how long Linux kept this vCPU off a processor */
	atomic64_t kernel_ticks; /* watch samples in kernel mode awaiting delivery */
	atomic64_t user_ticks;   /* watch samples in guest userspace awaiting delivery */
	u64 self_ptr;          // Stable backing address, never a GS alias.
};
```

The record has stable, page-aligned backing owned by the carrier. Copyable CPU-local statics follow it at offset 4096. Their initial values come from the image's relocated `.cpu_local` template; every carrier gets a separate copy before its first guest entry.

<div class="background">

**Linux: per-processor data and `%gs`.** On x86-64, Linux uses the kernel `%gs` base to address the current host processor's private data. A `%gs:` memory operand adds that base to its offset in one instruction. A virtual CPU may migrate between host processors, so it needs its backing mapped into the currently running processor's block before it resumes.

</div>

The Linux patch reserves a page-aligned window after the existing canary in `fixed_percpu_data`. It forces page-backed per-CPU allocation so remapping this window never changes the direct map. The endovisor prepares each carrier's PTE values before execution. Its scheduling notifier installs them on arrival and restores the original mappings on departure, with local interrupts disabled and all local TLB contexts invalidated. Initial attachment and final detachment perform the same mapping transitions. Guest preemption guards are not required to keep the host carrier on a processor: the next host processor installs the same backing before resuming it.

A scalar access uses the window directly. This includes the preemption word, so acquiring the first guest guard does not need to retain a pointer across a possible guest task switch. When code needs an ordinary pointer, the header's self pointer supplies the stable allocation instead of the host CPU's alias:

*Simplified from `vostd/src/vcpu.rs`: `vrec`.*

```rust
pub(crate) fn vrec() -> &'static VcpuRec {
    let ptr: usize;
    // SAFETY: the host has installed the current carrier's GS mapping.
    unsafe {
        asm!(
            "mov {ptr}, gs:[4096 + {offset}]",
            ptr = out(reg) ptr,
            offset = const core::mem::offset_of!(VcpuRec, self_ptr),
            options(nostack, readonly, preserves_flags),
        );
        &*(ptr as *const VcpuRec)
    }
}
```

`cpu_local_cell!` uses the template for copyable statics. Integer loads, stores, and wrapping arithmetic use single instructions; arbitrary `Copy` values briefly mask virtual interrupts around the complete access. Constructible `CpuLocalCell` values and borrowed `CpuLocal` values retain array-backed storage. Borrowing a non-`Sync` slot requires an IRQ guard, because a preemption guard pins the guest task but does not exclude handlers.

Spin locks retain their existing boundary accounting. Updating the held-lock count reuses the lock's guard and retries a local compare-and-exchange if an interrupt changed the count. The guard pins the backing to a guest vCPU; it does not make a separate load and store indivisible. The count therefore retains checked overflow and saturating decrement behavior without acquiring another guard.

The GS window trades mapping and TLB work on host carrier switches for direct guest accesses. It adds no FS changes on guest syscall entry or return. An FS prototype improved CPU-local access but increased a minimal syscall's latency by about 30% in the same-round comparison; this is why the implementation uses GS. The CPU-local benchmark directory, `test/benchmark/cpu-local/`, describes the workload and validation. A global TLB invalidation precedes final backing release, including any translations a privileged remote reader could have cached. The current implementation rejects `CONFIG_DEBUG_KMEMLEAK` and `CONFIG_PROC_KCORE`, whose remote scans do not participate in the window protocol.

## Starting, idling, kicking

A machine's processors are started at boot, halted when idle, and interrupted when another processor wants their attention. A virtual CPU does the same three things through three services.

### Starting

Virtual CPU 0 starts with the sandbox, and the others start when the kernel proper asks for them, as secondary processors do on a machine. The carrier of virtual CPU 0 enters the image at `kernelet_entry`. The others wait in the resume hook's first trip (chapter 8) until the kernel proper, as it would on a machine, registers an entry function for the secondary processors with `register_ap_entry`. vOSTD then calls `vcpu_boot(i)` for each, the endovisor wakes the waiting carrier, and it enters the image at `vcpu_entry`, runs the registered function, and falls into the idle loop below.

A sibling can queue a task on an application processor while its bootstrap callback is still registering per-CPU timer and scheduler state. vOSTD records the request and lets the callback finish. The idle loop makes the first task switch explicitly. Switching earlier would discard the bootstrap stack and skip the remaining initialization.

### Idling

A virtual CPU with nothing to run calls `vcpu_idle`, and its carrier sleeps in Linux until something is pending. Spinning would burn the sandbox's share of a real processor for nothing. The sleep is *killable*, so that `SIGKILL` ends it, which is how a sandbox is stopped.

*Simplified from `endovisor/carrier.c`: `klet_do_vcpu_idle`.*

```c
static void klet_do_vcpu_idle(struct klet_carrier *c, u64 deadline_ns)
{
	set_current_state(TASK_KILLABLE | TASK_FREEZABLE | TASK_NOLOAD);   /* 1. announce the sleep: killable, may be frozen for suspend, not counted in the load average */
	WRITE_ONCE(c->idle, true);                            /* 2. mark the vCPU idle */
	smp_mb();
	if (!atomic_read(&c->vrec.pending) && !inst->dying)   /* 3. only then look */
		schedule_hrtimeout(&timeout, HRTIMER_MODE_REL);   /*    and sleep, at most until the deadline */
	__set_current_state(TASK_RUNNING);
	WRITE_ONCE(c->idle, false);
	atomic_or(KLET_VIRQ_TICK, &c->vrec.pending);          /* time passed: the timer callbacks are owed a run */
}
```

The order of the first three lines is the one every Linux sleep uses so that no wake-up is lost: the sleeper marks itself, *then* checks; the waker sets the bit, *then* checks the mark. One of the two always sees the other.

The scheduler's code shows where both of the remaining services are called: `reschedule` idles this virtual CPU when its run queue is empty, and `set_need_preempt` kicks another. `reschedule` takes the scheduling decision as a closure, so that `yield_now`, `park_current` and the others share its loop and differ only in the decision.

*Simplified from `vostd/src/task/scheduler/mod.rs`: `reschedule`, `set_need_preempt`.*

```rust
fn set_need_preempt(cpu_id: CpuId) {
    let guard = disable_preempt();
    if guard.current_cpu() == cpu_id {
        cpu_local::set_need_preempt();           // this vCPU: just set the flag
    } else {
        crate::vcpu::kick(cpu_id.into());        // another: the vcpu_kick service
    }
}

fn reschedule<F>(mut f: F)                       // the heart of every scheduling decision
where F: FnMut(&mut LocalRunQueue) -> ReschedAction {
    open_resched_window();                       // clears need-preempt; the next chapter says what else it does
    let next_task = loop {
        match f(local_run_queue) {
            ReschedAction::DoNothing => return,
            ReschedAction::Retry => {            // nothing runnable here
                spins += 1;
                if spins >= IDLE_SPINS { crate::vcpu::idle(0); } else { spin_loop(); }
            }
            ReschedAction::SwitchTo(next) => break next,
        }
    };
    processor::switch_to_task(next_task);
}
```

`Retry` means the run queue is empty: the virtual CPU spins a little, in case a sibling is about to enqueue something, and then calls `vcpu_idle` (a deadline of zero means at most one millisecond, the length of a tick). When the sleep ends, `vcpu_idle` has marked a tick pending, so the timer callbacks run, the closure runs again, and either finds a task or sleeps again.

### Kicking

When the kernelet's scheduler puts a task on another virtual CPU's run queue, that virtual CPU should notice soon, as a machine would be told by an inter-processor interrupt. vOSTD calls `vcpu_kick(i)`, which sets a KICK bit in the target's record and does whichever of three things gets it seen: wakes the carrier if it is asleep in `vcpu_idle`, flags it if it is in user mode, or, if it is running kernelet code on another processor right now, sends that processor an interrupt that makes the kick be delivered at once instead of at the watch timer's next tick. `set_need_preempt` above is where the scheduler calls it.

## One carrier, many threads

A carrier runs many tenant threads in turn, so two things a thread owns must change with it: its address space and its floating-point and vector registers.

A virtual CPU runs the threads of many tenant processes in turn, and each process has its own address space. The kernel proper, as on a machine, activates the right `VmSpace` before it runs a thread; in vOSTD, `activate` records the space in the virtual CPU's record (the `space` field above), and the carrier switches to that process's Linux address space on its next trip to user mode. The switch itself is `klet_space_adopt`, which the chapter on tenant memory builds, and which both hooks of chapter 10 call just before they apply the registers.

The floating-point and vector registers belong to a tenant thread too. To Linux they are the *carrier's* user state: Linux saves them when it switches the carrier out and restores them, lazily, before the carrier next returns to user mode, and it does not know that the kernelet has put a different thread on the carrier in between.

OSTD already has the type for a thread's own copy, `FpuContext`, which the kernel proper saves when a thread leaves user mode and loads before it returns. vOSTD implements its `save` and `load` with two services, `fpu_save` and `fpu_load`. Each first makes the registers live, if Linux had deferred restoring them, and then executes the same `xsave` or `xrstor` instruction a machine would.

The instruction never touches the kernelet's buffer directly. `xrstor` reads a header from the buffer and acts on it, and the kernelet's buffer may lie in a frame that the kernelet has also mapped into a tenant, which could rewrite it between a check and the instruction. So the endovisor copies the buffer to a page of its own, validates the copy, and runs the instruction on that.

<div class="recap">

**Recap.** Linux schedules a sandbox's virtual CPUs, each carried by one Linux task; on each, the kernelet's own scheduler, injected by the kernel proper, picks which kernelet task runs. Tasks, stacks and the context switch are OSTD's own code; only the stack memory comes from the endovisor. Each virtual CPU has stable record backing whose address vOSTD obtains through the GS window's self pointer. A virtual CPU is started with `vcpu_boot`, sleeps in Linux with `vcpu_idle` under a lost-wake-up-proof protocol, and is prodded with `vcpu_kick`.

</div>
