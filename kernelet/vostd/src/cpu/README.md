# vOSTD cpu

The CPU module provides processor-local storage to code running on a guest vCPU.

`local.rs` supplies borrowed array-backed slots and copyable template cells.
Integer template accesses use the GS window; multiword accesses explicitly
mask virtual IRQs. `local/validation.rs` provides optional boot checks and
primitive measurements; neither feature is enabled in production.
