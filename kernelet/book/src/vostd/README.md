# vOSTD

vOSTD exposes an OSTD-shaped Rust API to kernelet kernel code, using endovisor host services to provide its execution environment.

This section owns the design of that Rust API, the mechanisms that implement it, and the ownership and synchronization arguments that make it sound. It also owns the endovisor–vOSTD ABI design and its separate specification: the tables, callbacks, services, and shared state used by both components.

- [The kernelet ABI](the-kernelet-abi.md) introduces boot arguments, the service and entry tables, the grant, and initialization.
- [Into user mode and back](into-user-mode-and-back.md) follows the user execution API through the supporting endovisor services and Linux entry paths.
- [Tasks and virtual CPUs](tasks-and-virtual-cpus.md) explains the task layer, scheduler integration, shared vCPU state, and starting, idling, and kicking a vCPU.
- [Virtual interrupts](virtual-interrupts.md) explains the API's delivery and masking rules, host timer support, upcalls, and preemption.
- [What vOSTD adds on top](what-vostd-adds-on-top.md) explains the memory ownership and synchronization layered over Linux's page tables. Read [Tenant memory on Linux's page tables](../design/tenant-memory-on-linux-page-tables.md) first.

Keep each capability's end-to-end explanation here, including the endovisor and Linux cooperation needed to implement it. Shared host mechanisms such as carrier creation, stack switching, and host resource reclamation belong in [Endovisor](../endovisor/README.md) and are referenced here. Host runtime orchestration belongs in [runkl](../runkl/README.md).

Rust API and ABI specifications are separate from these design explanations. The ABI specification defines the obligations of both endovisor and vOSTD; the Rust API specification defines the safe interface offered to the kernel proper. Each must independently state behavior, errors, ownership, lifetimes, concurrency, blocking, caller requirements, and compatibility limits; the ABI specification also defines binary layouts and calling conventions.

## Panic handling

vOSTD exposes OSTD's `panic` module and `#[ostd::panic_handler]` attribute with the same API. Kernel code can use the same thread-entry wrapper with either panic strategy. `make -C kernelet image KLET_KERNEL=asterinas KLET_PANIC=abort` selects the default strategy; `KLET_PANIC=unwind` enables stack unwinding.

- `panic::catch_unwind(f)` returns `Ok(f())` on normal completion. An unwind build can return an error containing the panic payload when the kernel's handler calls `panic::begin_panic`. An abort build cannot recover a panic through this wrapper.
- `#[ostd::panic_handler]` replaces the default handler. The default prints a backtrace and aborts; selecting `unwind` alone does not change this policy. Asterinas likewise retains its own panic-on-oops policy.
- `panic::print_stack_trace()` prints the current guest stack's backtrace in either build. It does not unwind the stack or execute destructors.
- `panic::abort()` powers off the sandbox with a failure status through the vOSTD power interface. It does not return or unwind the current stack. Host-forced sandbox teardown also does not run guest destructors.

Recovery applies within a guest Rust call stack. It does not allow unwinding through host services, task switches, or virtual-interrupt entry boundaries. `make -C kernelet/poc panic-test` checks both strategies, including normal returns, panic payloads, destructors and sandbox termination.

<!-- TODO: Specify the Rust API exposed to kernelet kernels and the endovisor–vOSTD ABI in separate documents, including caller obligations and compatibility limits. -->
