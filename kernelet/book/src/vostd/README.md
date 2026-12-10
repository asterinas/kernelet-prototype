# vOSTD

vOSTD provides the Rust API through which a kernelet kernel uses its execution environment. This section explains the design of that API and the underlying mechanisms, including the endovisor cooperation needed to implement it on Linux.

[CPU-local storage](cpu-local-storage.md) explains which data belongs to each carrier, how a fixed GS window follows host scheduling, and which guards make local accesses safe. It compares the previous access path with GS, separates isolated measurements from combined scheduling results, and accounts for the fixed per-host-CPU and per-carrier memory costs.
