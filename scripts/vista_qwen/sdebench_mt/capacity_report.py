"""Check Vista capacity cells and compute paired pass-rate loss against BF16."""
import argparse
import json
import math
from pathlib import Path
from statistics import median

LIMIT = 0.02
GIB = 1 << 30
KIB = 1 << 10
WORKLOAD_KEYS = (
    "cohort", "idle_min_s", "idle_max_s", "seed", "vm_vcpus", "vm_mem_mb", "vm_cpuset",
    "vm_mem_node", "session_timeout_s", "stagger_s", "min_mem_frac", "admission_timeout_s",
    "wake_timeout_s", "hbm_reserve_gib", "sample_s",
)
CONTROL_KEYS = (
    "instances_sha256", "agent_sha256", "baseline_files", "image_metadata", "context", "max_seqs",
)


def read(path):
    return json.loads(path.read_text())


def rows(path):
    if path.exists():
        with path.open() as f:
            yield from (json.loads(line) for line in f if line.strip())


def binomial_cdf(k, n, p):
    if p == 0:
        return 1.0
    if p == 1:
        return float(k == n)
    log_p, log_q = math.log(p), math.log1p(-p)
    return math.fsum(math.exp(math.log(math.comb(n, i)) + i * log_p + (n - i) * log_q)
                     for i in range(k + 1))


def invert_cdf(k, n, target):
    lo, hi = 0.0, 1.0
    for _ in range(50):
        p = (lo + hi) / 2
        if binomial_cdf(k, n, p) > target:
            lo = p
        else:
            hi = p
    return (lo + hi) / 2


def paired_loss(baseline, candidate, alpha):
    n = len(baseline)
    losses = sum(base and not cand for base, cand in zip(baseline, candidate, strict=True))
    gains = sum(cand and not base for base, cand in zip(baseline, candidate, strict=True))
    tail = alpha / 4

    def clopper_pearson(k):
        return (invert_cdf(k - 1, n, 1 - tail) if k else 0.0,
                invert_cdf(k, n, tail) if k < n else 1.0)

    lo_loss, hi_loss = clopper_pearson(losses)
    lo_gain, hi_gain = clopper_pearson(gains)
    lower, upper = lo_loss - hi_gain, hi_loss - lo_gain
    status = "within_limit" if upper <= LIMIT else "exceeds_limit" if lower > LIMIT else "inconclusive"
    return {"pairs": n, "baseline_pass_pct": sum(baseline) * 100 / n,
            "candidate_pass_pct": sum(candidate) * 100 / n, "loss_pairs": losses, "gain_pairs": gains,
            "pass_rate_loss_pp": (losses - gains) * 100 / n,
            "loss_interval_pp": [lower * 100, upper * 100], "status": status}


def distribution(values):
    if not values:
        return None
    ordered = sorted(values)
    return {"min": ordered[0], "median": median(ordered),
            "p95": ordered[math.ceil(0.95 * len(ordered)) - 1], "max": ordered[-1]}


def node_gib(node, field):
    return node[field] * KIB / GIB


def sample_memory(samples):
    return {
        "samples": len(samples),
        "nvml_used_gib": distribution([s["gpu_memory"]["used_bytes"] / GIB for s in samples]),
        "nvml_free_gib": distribution([s["gpu_memory"]["free_bytes"] / GIB for s in samples]),
        "numa_hbm_used_gib": distribution([node_gib(s["node"]["1"], "MemUsed") for s in samples]),
        "numa_hbm_free_gib": distribution([node_gib(s["node"]["1"], "MemFree") for s in samples]),
        "numa_grace_reclaimable_gib": distribution([
            node_gib(s["node"]["0"], "MemFree") + node_gib(s["node"]["0"], "Inactive(file)") for s in samples
        ]),
        "guest_gib_by_node": {node: distribution([
            sum(guest.get(node, 0) for guest in s["guest_resident_bytes"].values()) / GIB for s in samples
        ]) for node in ("0", "1")},
        "live_kv_fraction": distribution([
            v for s in samples if (v := s["vllm"].get("kv_cache_usage_perc",
                                                     s["vllm"].get("gpu_cache_usage_perc"))) is not None
        ]),
        "running_requests": distribution([s["vllm"]["num_requests_running"] for s in samples]),
    }


def inspect(path, plateau_s):
    config = read(path / "config.json")
    manifest = read(path / "cell.json")
    mapping = {}
    for row in rows(path / "results.jsonl"):
        slot = row["slot"]
        if slot in mapping or not 0 <= slot < len(config["order"]) or row["instance_id"] != config["order"][slot]:
            raise ValueError(f"{path}: duplicate or mismatched slot {slot}")
        mapping[slot] = row
    full, busy, streak = [], [], []
    longest = 0.0
    peak = 0
    valid_samples = live_samples = pressure_samples = 0
    hbm_observed = False
    preemptions = []
    for row in rows(path / "samples.jsonl"):
        peak = max(peak, row["n_vmm"])
        if row["n_vmm"]:
            live_samples += 1
        valid = ("gpu_memory" in row and "num_requests_running" in row.get("vllm", {})
                 and {"0", "1"} <= row["node"].keys()
                 and len(row["guest_resident_bytes"]) == row["n_vmm"]
                 and all(sum(pages.values()) > 0 for pages in row["guest_resident_bytes"].values()))
        if valid and row["n_vmm"]:
            valid_samples += 1
        if valid and "num_preemptions_total" in row["vllm"]:
            preemptions.append(row["vllm"]["num_preemptions_total"])
        if not valid or row["n_vmm"] != config["tenants"]:
            streak = []
            continue
        full.append(row)
        hbm_observed |= any(guest.get("1", 0) > 0 for guest in row["guest_resident_bytes"].values())
        if row["vllm"]["num_requests_running"] > 0:
            busy.append(row)

        grace = row["node"]["0"]
        grace_ok = grace["MemFree"] + grace["Inactive(file)"] >= grace["MemTotal"] * config["min_mem_frac"]
        gpu_ok = config["tier"] == "grace" or row["gpu_memory"]["free_bytes"] >= config["hbm_reserve_gib"] * GIB
        if not grace_ok or not gpu_ok:
            pressure_samples += 1
            streak = []
            continue
        if streak and row["t"] - streak[-1] > 2.5 * config["sample_s"]:
            streak = []
        streak.append(row["t"])
        longest = max(longest, streak[-1] - streak[0])

    wakes, moved_wakes, demotions = [], [], []
    demote_attempts = restore_failures = 0
    for file in path.glob("tenants/*/*.events.jsonl"):
        for event in rows(file):
            if event["kind"] == "demote":
                demote_attempts += 1
                before, after = event["before"], event["after"]
                grace_released = before.get("0", 0) - after.get("0", 0)
                hbm_gained = after.get("1", 0) - before.get("1", 0)
                if grace_released > 0 and hbm_gained > 0:
                    demotions.append(min(grace_released, hbm_gained) / GIB)
            elif event["kind"] == "wake":
                wakes.append(event["duration_ms"])
                if event.get("before", {}).get("1", 0) > 0 and not event["after"].get("1", 0):
                    moved_wakes.append(event["duration_ms"])
            elif event["kind"] == "restore_timeout":
                restore_failures += 1

    completed = (path / "complete").is_file() and len(mapping) == config["jobs"]
    bad_slots = [slot for slot, row in mapping.items() if row.get("failed_stage") in ("admission", "boot")
                 or (row.get("error") and not row.get("timed_out"))]
    telemetry = live_samples > 0 and valid_samples >= 0.95 * live_samples
    tier_ok = not hbm_observed if config["tier"] == "grace" else (
        (path / "preflight.jsonl").is_file() and bool(demotions) and bool(moved_wakes) and hbm_observed
        and not restore_failures
    )
    qualified = (completed and not bad_slots and telemetry and bool(busy) and longest >= plateau_s
                 and not pressure_samples and tier_ok)
    memory = {}
    for phase in ("before_server", "server_ready", "after_server"):
        file = path / f"{phase}.json"
        if file.exists():
            measurement = read(file)
            memory[phase] = {"nvml_used_gib": measurement["gpu_memory"]["used_bytes"] / GIB,
                             "numa_hbm_used_gib": node_gib(measurement["node"]["1"], "MemUsed")}
    return {
        "path": str(path), "config": config, "manifest": manifest, "results": mapping,
        "summary": {"path": str(path), "target_agents": config["tenants"], "peak_live_vms": peak,
                    "tier": config["tier"], "operationally_qualified": qualified,
                    "complete": completed, "infrastructure_failure_slots": bad_slots,
                    "timeouts": sum(bool(row.get("timed_out")) for row in mapping.values()),
                    "workload_span_s": longest, "minimum_full_load_span_s": plateau_s,
                    "full_load_samples_below_memory_reserve": pressure_samples,
                    "valid_vm_samples": valid_samples, "vm_samples": live_samples,
                    "kv_tokens": manifest["kv_tokens"], "preemptions_during_sampling":
                        preemptions[-1] - preemptions[0] if preemptions else None,
                    "physical_memory": memory, "at_full_residency": sample_memory(full),
                    "at_full_residency_with_inference": sample_memory(busy), "wake_ms": distribution(wakes),
                    "verified_restore_ms": distribution(moved_wakes), "demote_attempts": demote_attempts,
                    "demoted_guest_gib": distribution(demotions), "restore_timeouts": restore_failures},
    }


def identical(a, b, keys):
    return all(a[key] == b[key] for key in keys)


def serving_match(a, b):
    return identical(a, b, ("weight", "checkpoint_files", "kv_dtype", "kv_bytes", "kv_tokens"))


def physical_delta(control, candidate):
    """Positive values indicate a drop in measured use, in GiB."""
    left, right = control["summary"], candidate["summary"]
    release = {}
    for field in ("nvml_used_gib", "numa_hbm_used_gib"):
        def ready_increment(summary):
            m = summary["physical_memory"]
            return m["server_ready"][field] - m["before_server"][field]

        run_l = left["at_full_residency_with_inference"][field]
        run_r = right["at_full_residency_with_inference"][field]
        release[field] = {"server_increment_drop": ready_increment(left) - ready_increment(right),
                          "running_median_drop": run_l["median"] - run_r["median"] if run_l and run_r else None,
                          "running_p95_drop": run_l["p95"] - run_r["p95"] if run_l and run_r else None}
    return release


def require_comparable(base, candidate):
    if (not identical(base["config"], candidate["config"], WORKLOAD_KEYS)
            or not identical(base["manifest"], candidate["manifest"], CONTROL_KEYS)):
        raise ValueError(f"{candidate['path']}: workload or frozen controls differ from {base['path']}")


def compare(base, candidate, control, phase, alpha):
    require_comparable(base, candidate)
    b, c = base["manifest"], candidate["manifest"]
    bc, cc = base["config"], candidate["config"]
    if phase == "baseline":
        if not serving_match(b, c) or cc["tier"] != "grace":
            raise ValueError("baseline ladder needs the same BF16 weights and KV pool on Grace")
    elif phase in ("kv", "weights"):
        if (not identical(bc, cc, ("tenants", "jobs", "order", "tier"))
                or bc["tier"] != "grace"):
            raise ValueError("HBM savings require matched load with tiering disabled")
        if phase == "kv":
            if not identical(b, c, ("weight", "checkpoint_files")):
                raise ValueError("KV sweep must hold weights fixed")
            if c["kv_bytes"] > b["kv_bytes"] or identical(b, c, ("kv_dtype", "kv_bytes")):
                raise ValueError("KV candidate must reduce the pool or vary KV dtype")
            control = base
        else:
            require_comparable(base, control)
            if (not identical(control["config"], cc, ("tenants", "jobs", "order", "tier"))
                    or not identical(control["manifest"], c, ("kv_dtype", "kv_bytes", "kv_tokens"))
                    or not identical(control["manifest"], b, ("weight", "checkpoint_files"))
                    or c["weight"] == b["weight"]):
                raise ValueError("weight sweep needs a BF16-weight control at identical effective KV capacity")
    elif phase == "capacity":
        require_comparable(base, control)
        if (cc["tier"] != "hbm" or control["config"]["tier"] != "grace"
                or not identical(control["config"], bc, ("tenants", "jobs", "order"))
                or not serving_match(control["manifest"], c)):
            raise ValueError("capacity sweep needs the chosen serving configuration measured on Grace at baseline N")

    result = dict(candidate["summary"])
    result["additional_agents_tested"] = cc["tenants"] - bc["tenants"]
    if phase in ("kv", "weights"):
        result["physical_hbm_release_gib"] = physical_delta(control, candidate)
        release = result["physical_hbm_release_gib"]["nvml_used_gib"]
        result["nvml_release_observed"] = (release["server_increment_drop"] > 0
                                           and release["running_median_drop"] is not None
                                           and release["running_median_drop"] > 0)
    n = len(bc["cohort"])
    all_pairs = all(i in base["results"] and i in candidate["results"] for i in range(n))
    if not all_pairs or not result["complete"] or not base["summary"]["complete"]:
        result["quality"] = {"status": "incomplete"}
    else:
        paired = [[bool(cell["results"][i].get("resolved")) and not cell["results"][i].get("timed_out")
                   for i in range(n)] for cell in (base, candidate)]
        result["quality"] = paired_loss(*paired, alpha)
    if phase == "capacity":
        result["physical_hbm_change_vs_grace_control_gib"] = physical_delta(control, candidate)
        control_release = physical_delta(base, control)["nvml_used_gib"]
        verified_release = (control_release["server_increment_drop"] > 0
                            and control_release["running_median_drop"] is not None
                            and control_release["running_median_drop"] > 0)
        result["serving_control_nvml_release_gib"] = control_release
        result["validated_additional_agents"] = (
            result["additional_agents_tested"] if cc["tenants"] > bc["tenants"]
            and result["quality"]["status"] == "within_limit" and result["operationally_qualified"]
            and base["summary"]["operationally_qualified"] and control["summary"]["operationally_qualified"]
            and control["summary"]["complete"] and verified_release else None
        )
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path, help="original BF16 weights and full BF16 KV run")
    parser.add_argument("candidate", type=Path, nargs="*")
    parser.add_argument("--phase", choices=("baseline", "kv", "weights", "capacity"), default="baseline")
    parser.add_argument("--control", type=Path, help="matched KV control (weights) or Grace control (capacity)")
    parser.add_argument("--plateau-s", type=float, default=60)
    parser.add_argument("--comparisons", type=int,
                        help="total prespecified paired comparisons across the experiment")
    args = parser.parse_args()
    comparisons = max(1, len(args.candidate)) if args.comparisons is None else args.comparisons
    if comparisons < max(1, len(args.candidate)) or args.plateau_s <= 0:
        parser.error("require a positive plateau and enough planned comparisons for all candidates")
    if args.candidate and args.phase in ("weights", "capacity") and args.control is None:
        parser.error(f"{args.phase} requires --control")
    if args.control and args.phase not in ("weights", "capacity"):
        parser.error("--control is only used for the weight and capacity phases")
    try:
        base = inspect(args.baseline, args.plateau_s)
        if (base["manifest"]["weight"] != "bf16" or base["manifest"]["kv_dtype"] != "auto"
                or base["config"]["tier"] != "grace"):
            raise ValueError("original baseline requires BF16 weights, auto (BF16) KV and Grace guests")
        control = inspect(args.control, args.plateau_s) if args.control else None
        candidates = [compare(base, inspect(path, args.plateau_s), control, args.phase, 0.05 / comparisons)
                      for path in args.candidate]
    except (OSError, KeyError, ValueError) as error:
        parser.error(str(error))
    report = {"loss_limit_pp": 2, "family_confidence_pct": 95, "comparisons": comparisons,
              "baseline": base["summary"], "candidates": candidates}
    if args.phase == "baseline":
        cells = [base["summary"], *candidates]
        tested = [cell["target_agents"] for cell in cells if cell["operationally_qualified"]]
        report["highest_qualified_grace_concurrency_tested"] = max(tested, default=None)
    elif args.phase == "capacity":
        report["additional_agents_validated"] = max(
            (cell["validated_additional_agents"] for cell in candidates
             if cell["validated_additional_agents"] is not None), default=None)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
