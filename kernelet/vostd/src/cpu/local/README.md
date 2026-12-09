# CPU-local validation

`validation.rs` contains optional boot checks (`cpu-local-test`) and primitive measurements (`cpu-local-bench`). The interrupt reentry check requires a test-only host module that permits upcalls under a preemption guard, with `klet_mirror=0`. It deliberately times out if the host defers those interrupts. Production builds enable neither feature.
