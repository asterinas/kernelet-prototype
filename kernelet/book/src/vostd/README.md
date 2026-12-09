# vOSTD

vOSTD provides the Rust API through which a kernelet kernel uses its execution environment. This section explains the design of that API and the underlying mechanisms, including the endovisor cooperation needed to implement it on Linux.

[CPU-local storage](cpu-local-storage.md) follows a variable from its declaration to its per-vCPU copy, explains how the guest accesses it through GS, and shows how the backing remains valid across host CPU migration. It also distinguishes the template-backed cells from the array-backed forms and explains their interrupt-safety requirements.
