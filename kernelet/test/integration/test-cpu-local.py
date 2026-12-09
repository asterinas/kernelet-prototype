#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Validate CPU-local accesses with real IRQ reentry, or measure primitives."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--linux", required=True, type=Path, help="prepared Linux build tree")
    parser.add_argument("--kernel", required=True, type=Path, help="matching Linux bzImage")
    parser.add_argument("--output", required=True, type=Path, help="new evidence directory")
    parser.add_argument("--bench", action="store_true", help="measure primitives with normal host behavior")
    parser.add_argument("--negative", choices=["lost-update", "deferred-irq"], help="require the checker to detect this injected fault")
    args = parser.parse_args()
    if args.bench and args.negative:
        parser.error("negative controls require the correctness checker")
    root = Path(__file__).resolve().parents[2]
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / "README.md").write_text("# CPU-local validation\n\nCommands, source patches, test module and serial output are retained. Negative controls deliberately inject the named fault and must be detected.\n")
    linux, kernel = args.linux.resolve(strict=True), args.kernel.resolve(strict=True)
    gen = linux / "usr/gen_init_cpio"
    env = {**os.environ, "CARGO_BUILD_JOBS": "4"}

    def run(name, command):
        (out / (name + ".command.json")).write_text(json.dumps(command, indent=2) + "\n")
        with (out / (name + ".log")).open("w") as stream:
            result = subprocess.run(command, cwd=root, env=env, stdout=stream, stderr=subprocess.STDOUT)
        if result.returncode:
            raise RuntimeError(f"{name}: exit {result.returncode}; see {out}")

    source = out / "module"
    shutil.copytree(root / "endovisor", source, ignore=shutil.ignore_patterns("*.o", "*.ko", "*.cmd", "*.mod", "*.mod.c", "modules.order", "Module.symvers", ".tmp_versions"))
    watch = source / "watch.c"
    if not args.bench and args.negative != "deferred-irq":
        original = watch.read_text()
        changed = original.replace("if (!klet_critical(c)) {", "if (!klet_irq_off(c)) {")
        assert changed != original
        watch.write_text(changed)
    carrier = source / "carrier.c"
    if not args.bench:
        original = carrier.read_text()
        anchor = "\tswitch (args->op) {"
        migration = """	if (args->op == KLET_SVC_LOG_WRITE && klet_guards(c)) {
		unsigned int before = task_cpu(current);
		unsigned int next = cpumask_any_but(cpu_online_mask, before);

		if (next < nr_cpu_ids) {
			int ret = set_cpus_allowed_ptr(current, cpumask_of(next));

			pr_info("CPU-LOCAL-HOST-MIGRATION before=%u after=%u guard=%u ret=%d\\n",
				before, task_cpu(current), klet_guards(c), ret);
		}
	}

"""
        assert original.count(anchor) == 1
        carrier.write_text("#include <linux/cpu.h>\n" + original.replace(anchor, migration + anchor))
    with (out / "host.patch").open("wb") as patch:
        for name in ["watch.c", "carrier.c"]:
            patch.write(subprocess.run(["diff", "-u", str(root / "endovisor" / name), str(source / name)], stdout=subprocess.PIPE).stdout)
    run("module", ["make", "module", f"DIR={source}", f"LINUX_DIR={linux}", "JOBS=4"])
    feature = "cpu-local-bench" if args.bench else "cpu-local-test"
    local = root / "vostd/src/cpu/local.rs"
    original_local = local.read_bytes()
    if args.negative == "lost-update":
        text = original_local.decode()
        text = text.replace('"cmpxchg dword ptr [{slot}], {new:e}",', '"mov dword ptr [{slot}], {new:e}",\n                    "mov {actual:e}, eax",')
        text = text.replace('inout("eax") old => actual,', 'in("eax") old,\n                    actual = out(reg) actual,')
        assert text.encode() != original_local
        local.write_text(text)
    try:
        run("image", ["make", "-f", "poc/Makefile", "image", "KLET_KERNEL=hello", f"IMAGE_BUILD_ARGS=--features=ostd/{feature}"])
        shutil.copyfile(root / ".build/hello.image", out / "hello.image")
    finally:
        if args.negative == "lost-update":
            local.write_bytes(original_local)
    common = ["-f", "poc/Makefile", "-o", "linux", "-o", "endovisor-module", "-o", "image", "-o", str(kernel), "-o", str(gen)]
    settings = [f"LINUX_DIR={linux}", f"BZIMAGE={kernel}", f"GEN_INIT_CPIO={gen}", f"ENDOVISOR_KO={source}/endovisor.ko", f"IMAGE={out}/hello.image", f"STAGE={out}/stage", f"INIT={out}/init", f"INITRAMFS={out}/host.cpio.gz", f"INITRAMFS_LIST={out}/host.list", f"SERIAL={out}/serial.log"]
    run("stage", ["make", *common, "stage-hello", *settings])
    if args.bench:
        commands = out / "stage/tests/10-hello.cmd"
        commands.write_text("\n".join(line for line in commands.read_text().splitlines() if not line.startswith("run /uapi-check")) + "\n")
    if not args.bench:
        (out / "stage/modules/order").write_text("endovisor.ko klet_mirror=0\n")
    run("archive", ["make", *common, "initramfs", *settings])
    if args.bench:
        settings.append("QEMU_EXTRA=-smp 1")
    run("boot", ["make", *common, "-o", str(out / "host.cpio.gz"), "run", *settings])
    text = (out / "serial.log").read_text(errors="replace")
    if args.negative:
        expected = "IRQ deferred under preempt guard" if args.negative == "deferred-irq" else "assertion `left == right` failed"
        assert expected in text, "negative control did not fail at the intended assertion"
        assert "CPU-LOCAL-CHECK PASS" not in text
    else:
        assert not re.search(r"panicked at|Kernel panic|BUG:|Oops:|WARNING:", text)
        assert ("CPU-LOCAL-BENCH spin " if args.bench else "CPU-LOCAL-CHECK PASS irq-retry=") in text
        if not args.bench:
            assert "UAPI-CHECK: done: 134 ok, 0 failed" in text
            migrations = re.findall(r"CPU-LOCAL-HOST-MIGRATION before=(\d+) after=(\d+) guard=(\d+) ret=(-?\d+)", text)
            assert migrations and all(a != b and int(g) > 0 and ret == "0" for a, b, g, ret in migrations)

    assert re.search(r"carrier records: (\d+) made, \1 freed, 0 live", text), "carrier leak"
    assert re.search(r"kernelet stacks: (\d+) made, \1 returned, 0 live", text), "stack leak"
    assert re.search(r"heap: .* 0 live", text), "heap leak"
    result = {"passed": True, "mode": args.negative or ("bench" if args.bench else "irq-reentry"), "kernel": str(kernel)}
    (out / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
