# Asterinas integration tests

From `kernelet/`, use `make asterinas-test` for one- and two-vCPU isolation and `make asterinas-console-test` for interactive console handling. The Python and shell checkers accept `--help`.

`test-cpu-local.py --help` describes boot validation and primitive measurements.
The correctness run uses a copied endovisor with guard-independent IRQ delivery
and `klet_mirror=0`; production scheduling policy is unchanged.
Its negative controls verify that a lost update and guard-delayed IRQ delivery
are detected. Pass a prepared Linux tree and its matching bzImage explicitly.
