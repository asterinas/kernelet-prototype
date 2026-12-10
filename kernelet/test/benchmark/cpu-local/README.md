# CPU-local measurements

`syscall.sh` runs a fixed lmbench workload on guest CPU 0: one warmup and
three recorded rounds of `lat_syscall -P 1 -N 3 null`, `lat_pipe -P 1 -N 3`,
and `bw_pipe -P 1 -N 3 -m 64k -M 10m`. The `null` case calls `getppid`.
The archive must contain those binaries under `/benchmark/bin/lmbench/`,
BusyBox, and `taskset`. Run `/bin/sh /benchmark/cpu-local-user.sh` after
packaging this driver at that path. `--help` describes the driver.

Use one guest vCPU and one enclosing Linux CPU for comparisons. Freeze the
user archive, host kernel, toolchain, profile, memory grant and QEMU affinity;
change only the module/image pair. Discard round zero, take the median of
rounds 1–3 within each boot, then the median across three rotated boots.
Check guest exit status and balanced host resource counters before accepting
samples. The measured build uses `release-lto`, a 1024 MiB grant and 2 GiB VM.

The final same-round comparison based on `033dc972d` measured `getppid` at
0.1576 microseconds on mainline, 0.1573 with guard reuse, 0.2044 with guard
reuse plus FS, and 0.1505 with guard reuse plus GS. FS added 29.9% latency
relative to guard reuse alone; GS reduced latency by 4.5% relative to mainline.
Pipe latency fell from 3.5678 to 3.0130 microseconds and bandwidth rose from
12790.53 to 14590.14 MB/s with the two retained optimizations.
These figures are syscall latency, not task round-trip latency or lock time.

An isolated three-boot primitive comparison measured an uncontended ordinary
lock/unlock pair at 27.985 ns on mainline, 14.169 ns with guard reuse, and
9.587 ns with guard reuse plus GS. IRQ lock pairs measured 35.473, 20.246,
and 16.853 ns, respectively. Integer cell load/store pairs fell from 17.116
to 0.227 ns; preemption guard pairs fell from 7.867 to 2.742 ns. The cell pair
starts with no caller guard, so the baseline includes its internal protection.
Primitive runs use one sandbox and one enclosing Linux CPU; concurrent UAPI
checks are omitted from measurement runs. Five samples per case each execute
200000 operations, after a 10000-operation warmup. Report the median per boot
and then the median of three boots. These measure uncontended mechanisms,
not native-Asterinas equivalence or application-wide performance.

For primitive measurements, use `test/integration/test-cpu-local.py --bench`
with a prepared Linux tree, matching bzImage and a new output directory.
It builds the optional `cpu-local-bench` feature and measures ordinary locks,
IRQ locks, preemption and IRQ guard pairs, cell load/store and integer RMW.
It uses production host policy, including the existing mirror. The timer-based
correctness checker is a separate mode: it permits IRQs under a preemption
guard in a copied test module and disables the host mirror.

The `cpu-local-test` checker verifies a real IRQ between the read and CAS,
checked overflow, saturating decrement, nested and failed lock acquisition,
relocated initial values and multiword cell accesses during timer delivery.
The `lost-update` and `deferred-irq` negative controls must fail at the intended
assertion. Neither validation feature is enabled in production images.
