#!/bin/sh
# Run inside the guest archive containing the three lmbench binaries.
# SPDX-License-Identifier: MPL-2.0
if [ "${1:-}" = --help ]; then
    echo 'Usage: cpu-local-user.sh [--pinned]: run fixed lmbench workloads on guest CPU 0'
    exit 0
fi
set -eu
if [ "${1:-}" != --pinned ]; then
    exec /usr/bin/taskset -c 0 /bin/sh "$0" --pinned
fi
export LMBENCH_SCHED=DEFAULT
echo 'USER-BEGIN version=2 rounds=3 warmups=1 guest_cpu=0'
/usr/bin/taskset -p $$
guest_cpus=$(grep -c '^processor' /proc/cpuinfo)
echo "USER-CPUS $guest_cpus"
test "$guest_cpus" = 1
for round in 0 1 2 3; do
    echo "USER-CASE syscall round=$round"
    /benchmark/bin/lmbench/lat_syscall -P 1 -N 3 null 2>&1
    echo "USER-CASE pipe_latency round=$round"
    /benchmark/bin/lmbench/lat_pipe -P 1 -N 3 2>&1
    echo "USER-CASE pipe_bandwidth round=$round"
    /benchmark/bin/lmbench/bw_pipe -P 1 -N 3 -m 64k -M 10m 2>&1
done
echo USER-END
