#!/usr/bin/env python3
"""Set or verify fixed CPU frequencies on NUMA nodes 0 and 1.

Install the root-owned copy under /usr/local/sbin and run it from systemd.
The script validates every CPUFreq policy's NUMA ownership before changing any
limits. The --check mode is read-only.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path


TARGET_KHZ = {0: 2_400_000, 1: 2_400_000}
CPUFREQ = Path("/sys/devices/system/cpu/cpufreq")


def parse_cpu_list(value: str) -> set[int]:
    cpus: set[int] = set()
    for item in re.split(r"[\s,]+", value.strip()):
        if not item:
            continue
        if "-" in item:
            first, last = map(int, item.split("-", 1))
            cpus.update(range(first, last + 1))
        else:
            cpus.add(int(item))
    return cpus


def read_int(path: Path) -> int:
    return int(path.read_text().strip())


def policy_plan(targets: dict[int, int] | None = None) -> list[dict]:
    targets = TARGET_KHZ if targets is None else targets
    nodes = {}
    for node in targets:
        cpulist = Path(f"/sys/devices/system/node/node{node}/cpulist")
        nodes[node] = parse_cpu_list(cpulist.read_text())
    if nodes[0] & nodes[1]:
        raise RuntimeError("NUMA CPU lists overlap")

    policies = sorted(CPUFREQ.glob("policy*"), key=lambda p: int(p.name[6:]))
    if not policies:
        raise RuntimeError("no CPUFreq policies found")
    covered = {node: set() for node in nodes}
    planned = []
    for policy in policies:
        cpus = parse_cpu_list((policy / "related_cpus").read_text())
        owners = [node for node, node_cpus in nodes.items() if cpus & node_cpus]
        if len(owners) != 1 or not cpus <= nodes[owners[0]]:
            raise RuntimeError(f"{policy.name} spans NUMA nodes or has no owner")
        node = owners[0]
        covered[node].update(cpus)
        target = targets[node]
        if not read_int(policy / "cpuinfo_min_freq") <= target <= read_int(policy / "cpuinfo_max_freq"):
            raise RuntimeError(f"{policy.name} does not support {target} kHz")
        available = policy / "scaling_available_frequencies"
        if available.exists() and target not in {int(x) for x in available.read_text().split()}:
            raise RuntimeError(f"{policy.name} does not offer {target} kHz")
        planned.append({"path": policy, "node": node, "target": target,
                        "minimum": policy / "scaling_min_freq",
                        "maximum": policy / "scaling_max_freq"})
    for node in nodes:
        if covered[node] != nodes[node]:
            raise RuntimeError(f"CPUFreq policies do not cover all CPUs on node {node}")
    return planned


def limits(policy: dict) -> tuple[int, int]:
    return read_int(policy["minimum"]), read_int(policy["maximum"])


def write_limits(policy: dict, minimum: int, maximum: int) -> None:
    current_minimum = read_int(policy["minimum"])
    if maximum < current_minimum:
        policy["minimum"].write_text(str(minimum))
        policy["maximum"].write_text(str(maximum))
    else:
        policy["maximum"].write_text(str(maximum))
        policy["minimum"].write_text(str(minimum))


def apply(planned: list[dict]) -> None:
    original = [(policy, limits(policy)) for policy in planned]
    changed = []
    try:
        for policy, old in original:
            target = policy["target"]
            if old != (target, target):
                changed.append((policy, old))
                write_limits(policy, target, target)
        for attempt in range(5):
            wrong = [policy for policy in planned
                     if limits(policy) != (policy["target"], policy["target"])]
            if not wrong:
                return
            time.sleep(0.05 * (attempt + 1))
            for policy in wrong:
                write_limits(policy, policy["target"], policy["target"])
        raise RuntimeError("CPUFreq limits did not settle at their requested values")
    except BaseException:
        for policy, old in reversed(changed):
            try:
                write_limits(policy, *old)
            except OSError as exc:
                print(f"rollback failed for {policy['path'].name}: {exc}", file=sys.stderr)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--apply", action="store_true", help="apply the fixed NUMA frequency limits")
    mode.add_argument("--check", action="store_true", help="verify limits without changing them")
    for node, target in TARGET_KHZ.items():
        parser.add_argument(f"--node{node}-mhz", type=int, default=target // 1000,
                            help=f"fixed frequency for NUMA node {node} (default: %(default)s MHz)")
    args = parser.parse_args()
    targets = {0: args.node0_mhz * 1000, 1: args.node1_mhz * 1000}
    planned = policy_plan(targets)
    if args.apply:
        apply(planned)
    wrong = [f"{policy['path'].name}: {limits(policy)}"
             for policy in planned if limits(policy) != (policy["target"], policy["target"])]
    if wrong:
        raise SystemExit("incorrect CPUFreq limits: " + "; ".join(wrong))
    counts = {node: sum(policy["node"] == node for policy in planned) for node in targets}
    print("CPUFreq limits verified: " + ", ".join(
        f"node {node} at {target // 1000} MHz ({counts[node]} policies)"
        for node, target in targets.items()
    ))


if __name__ == "__main__":
    main()
