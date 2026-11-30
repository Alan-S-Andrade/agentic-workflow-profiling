"""Run scheduled YIG arrivals with a fast RAM, slow RAM, and disk tier."""
import http.server
import json
import os
import shutil
import threading
import time
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass, field

import swebench_microvm_scale_experiment as scale
from microvm_disk_tier import api, restore_to_node1, spill_to_disk
from microvm_lru_tiering import residency, set_process_affinity
from plot_reactive_session_cdf import percentiles
from reactive_slo_forecast import forecast, should_protect


PHASE_ORDER = {"waiting_user": 0, "waiting_inference": 1, "tool_start": 2}
PLACEMENTS = {"remote-compute": (1, 1), "demote": (0, 0), "local-compute": (0, 1)}
GIB = 2**30
BASELINE_RAM_STALL_GRACE_SECONDS = 30


def admission_limit(total, guard_percent, budget_gib=None):
    physical_limit = int(total * guard_percent / 100)
    return physical_limit if budget_gib is None else min(physical_limit, int(budget_gib * GIB))


def release_workspace_file_cache(artifacts):
    """Advise the kernel to reclaim clean pages for these read-only workspaces."""
    advised = 0
    errors = []
    for path in sorted(set(artifacts)):
        try:
            with open(path, "rb") as stream:
                os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError as exc:
            errors.append({"path": path, "error": str(exc)})
        else:
            advised += 1
    return advised, errors


@dataclass
class Resident:
    vm: scale.VM
    requested_at: float
    launched_at: float
    node: int
    phase: str = ""
    activity_at: float = 0.0
    turn: int = 0
    offset: int = 0
    tool_started: dict = field(default_factory=dict)
    checkpoint: object = None
    generation: int = 0
    wake_at: float = 0.0
    protected_until: float = 0.0
    finished_at: float = 0.0
    ready: bool = False
    artifact_ready_at: float | None = None
    replay_released_at: float | None = None
    cpu_node: int | None = None
    was_demoted: bool = False
    turn_forecast: dict | None = None
    completed_turns: int = 0
    observed_tool_seconds: float = 0.0
    observed_tools: int = 0
    unswappable: bool = False
    inference_seconds: float = 0.0
    tool_seconds: float = 0.0
    complete_timing: bool = True
    final_turn_seen: bool = False

    @property
    def active_replay_seconds(self):
        return self.inference_seconds + self.tool_seconds


def select_victim(residents, node, now):
    candidates = [session for session in residents
                  if session.node == node and session.ready and not session.finished_at
                  and session.checkpoint is None and not session.vm.done()
                  and (node != 1 or not session.unswappable)
                  and session.phase in PHASE_ORDER and session.protected_until <= now]
    return min(candidates, key=lambda s: (PHASE_ORDER[s.phase], s.activity_at, s.vm.session),
               default=None)


def promote_one(residents, room, reserve_bytes, cooldown, emit, *, slo_cpus=None):
    now = time.time()
    candidates = [s for s in residents if s.node == 1 and s.ready and not s.finished_at
                  and s.checkpoint is None]
    if slo_cpus is None:
        candidates = sorted((s for s in candidates if s.protected_until <= now),
                            key=lambda s: (s.launched_at, s.vm.session), reverse=True)
    else:
        candidates = sorted((s for s in candidates if s.unswappable),
                            key=lambda s: (s.requested_at, s.vm.session))
    for s in candidates:
        if s.vm.done():
            continue
        try:
            before = residency(s.vm.proc.pid)
        except FileNotFoundError:
            continue
        slow_bytes = before.get(1, 0)
        if not slow_bytes or not room(0, slow_bytes + reserve_bytes):
            continue
        binding = s.vm.cgroup / "cpuset.mems"
        started = time.monotonic()
        try:
            binding.write_text("0")
            if (s.vm.cgroup / "cpuset.mems.effective").read_text().strip() != "0":
                raise RuntimeError("promotion did not change the effective memory node to 0")
            after = residency(s.vm.proc.pid)
        except FileNotFoundError:
            if s.vm.done():
                return False
            raise
        if s.vm.done():
            return False
        if after.get(0, 0) <= before.get(0, 0) or after.get(1, 0) >= slow_bytes:
            binding.write_text("1")
            if (s.vm.cgroup / "cpuset.mems.effective").read_text().strip() != "1":
                raise RuntimeError("failed to restore the node 1 memory binding after promotion")
            s.protected_until = time.time() + cooldown
            emit("promotion_no_progress", session=s.vm.session, resident_bytes_before=before,
                 resident_bytes_after=after)
            return False
        s.node = s.vm.numa_node = 0
        s.protected_until = time.time() + cooldown
        if slo_cpus is not None and s.cpu_node != 0:
            try:
                set_process_affinity(s.vm.proc.pid, 0, cpus=slo_cpus)
            except FileNotFoundError:
                if s.vm.done():
                    return False
                raise
            s.cpu_node = 0
        s.unswappable = False
        emit("promoted", session=s.vm.session, phase=s.phase, source_node=1, target_node=0,
             seconds=time.monotonic() - started, resident_bytes_before=before, resident_bytes_after=after,
             cpu_node=s.cpu_node, policy="slo" if slo_cpus is not None else "headroom",
             forecast=s.turn_forecast if slo_cpus is not None else None)
        return True
    return False


class TurnGate:
    """Schedule user wakes at the host, even while the guest is on disk."""

    def __init__(self, host, idle_seconds):
        self.deadlines = {}
        self.blocked = set()
        self.lock = threading.Lock()
        gate = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    session, turn = map(int, self.path.strip("/").split("/"))
                except ValueError:
                    self.send_error(404)
                    return
                with gate.lock:
                    now = time.time()
                    due = gate.deadlines.setdefault((session, turn), now + gate.idle_seconds)
                    released = session not in gate.blocked and now >= due
                self.send_response(204 if released else 202)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.idle_seconds = idle_seconds
        self.server = http.server.ThreadingHTTPServer((host, 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://{host}:{self.server.server_port}"

    def due(self, session, turn, seen_at):
        with self.lock:
            return self.deadlines.setdefault((session, turn), seen_at + self.idle_seconds)

    def block(self, session, blocked):
        with self.lock:
            if blocked:
                self.blocked.add(session)
            else:
                self.blocked.discard(session)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


def run_tiered_case(path, case, ids, args, cpus, rootfs, kernel, initramfs):
    # Cases are admitted identically until the first extra request.
    sessions = list(range(1, len(ids) + 1))
    offsets = args.tier_launch_offsets
    count = args.baseline_sessions
    incoming_count = len(ids) - count
    incoming_policies = (list(PLACEMENTS) if case == "mixed-placement"
                         else [case.removesuffix("-no-promotion")] * incoming_count)
    if case == "mixed-placement" and incoming_count != len(incoming_policies):
        raise ValueError("mixed placement requires one arrival for each placement policy")
    ram_for_boot = int(args.admission_headroom_gib * GIB)
    ram_for_restore = args.guest_memory_mib * 2**20 + 256 * 2**20
    checkpoint_dir = (args.checkpoint_dir / path.parent.name / case
                      if args.checkpoint_dir else path / "checkpoints")
    checkpoint_dir.mkdir(parents=True, mode=0o700)
    residents = []
    tools = []
    tier_budgets = None
    logical_percent = getattr(args, "logical_memory_percent", None)
    slots_per_node = getattr(args, "residents_per_node", None)
    slo_mode = args.promotion_policy == "slo"
    slo_metric = args.session_slo_metric
    active_slo = slo_metric == "active_replay_seconds"
    malformed_telemetry = 0
    network = scale.StageNetwork(args.network_subnet, args.inference_endpoint, None,
                                 os.getpid(), sessions)

    def meminfo():
        return {node: scale.numa_node_memory_bytes(node) for node in (0, 1)}

    def admission_budget(node, need):
        total, used = scale.numa_node_memory_bytes(node)
        live = [s for s in residents if s.node == node and not s.finished_at and s.checkpoint is None]
        charges = [(s, scale.cgroup_value(s.vm.cgroup, "memory.current"))
                   for s in live if logical_percent is not None or not s.ready]
        boot_reserve = sum(max(0, ram_for_boot - charge) for s, charge in charges if not s.ready)
        budget_gib = tier_budgets[node] if tier_budgets is not None else None
        limit = admission_limit(total, args.memory_threshold_percent, budget_gib)
        budget = {"used_bytes": used, "limit_bytes": limit, "boot_reserve_bytes": boot_reserve,
                  "request_bytes": need, "available_bytes": limit - used - boot_reserve}
        if logical_percent is not None:
            logical_limit = int(total * logical_percent / 100)
            logical_used = sum(charge for _, charge in charges)
            logical_available = logical_limit - logical_used - boot_reserve
            available = min(budget["available_bytes"], logical_available)
            if len(live) >= slots_per_node:
                available = min(available, 0)
            budget.update(logical_limit_bytes=logical_limit, logical_used_bytes=logical_used,
                          logical_available_bytes=logical_available, resident_slots_used=len(live),
                          resident_slots_limit=slots_per_node, available_bytes=available)
        return budget

    def room(node, need):
        return admission_budget(node, need)["available_bytes"] > need

    with ExitStack() as stack:
        stack.callback(network.close)
        network.setup()
        start_gate = scale.WorkflowStartGate(network.gateway_ip, sessions, polling=True)
        stack.callback(start_gate.close)
        wake_gate = TurnGate(network.gateway_ip, args.idle_seconds)
        stack.callback(wake_gate.close)
        log = stack.enter_context((path / "tier-events.jsonl").open("w", buffering=1))
        tool_log = stack.enter_context((path / "tool-timings.jsonl").open("w", buffering=1))
        turn_log = stack.enter_context((path / "turn-history.jsonl").open("w", buffering=1))

        def emit(kind, **data):
            log.write(json.dumps({"event": kind, "timestamp": time.time(), **data}) + "\n")

        def refresh_protection(s, now):
            prediction = s.turn_forecast
            protect = (slo_mode and s.was_demoted and s.node == 1 and
                       should_protect(prediction, slo_elapsed(s, now), args.session_slo_seconds))
            if protect != s.unswappable:
                s.unswappable = protect
                emit("spill_protection_changed", session=s.vm.session, turn=s.completed_turns,
                     unswappable=protect, forecast=prediction)

        def slo_elapsed(s, now):
            return s.active_replay_seconds if active_slo else now - s.requested_at

        def predict_turn(s, now):
            if slo_mode:
                profile = args.slo_profiles[s.vm.manifest["instance_id"]]
                s.turn_forecast = forecast(profile, s.completed_turns, slo_elapsed(s, now),
                                           s.observed_tool_seconds, s.observed_tools,
                                           args.idle_every, 0 if active_slo else args.idle_seconds,
                                           args.session_slo_seconds)
                s.turn_forecast["metric"] = slo_metric
                refresh_protection(s, now)

        def handle_turn(s, row, now):
            if row["turn"] <= s.completed_turns:
                return
            if row["turn"] != s.completed_turns + 1:
                s.complete_timing = False
            s.completed_turns = row["turn"]
            s.inference_seconds += row["inference_elapsed_seconds"]
            s.tool_seconds += row["tool_elapsed_seconds"]
            s.final_turn_seen = row["done"]
            predict_turn(s, now)
            turn_log.write(json.dumps({**row, "session": s.vm.session,
                                      "instance_id": s.vm.manifest["instance_id"], "observed_at": now,
                                      "cpu_node": s.cpu_node, "memory_node": s.node,
                                      "elapsed_since_arrival_seconds": now - s.requested_at,
                                      "active_replay_seconds_so_far": s.active_replay_seconds,
                                      "forecast": s.turn_forecast, "unswappable": s.unswappable}) + "\n")

        def release_replay(s):
            s.replay_released_at = time.time()
            start_gate.release_session(s.vm.session)
            emit("replay_released", session=s.vm.session, memory_node=s.node)

        def launch(number, cpu, node, requested_at):
            vm = scale.VM(path, number, {"instance_id": ids[number - 1]}, args.guest_memory_mib,
                          False, numa_node=node, replay_inference_latency=True)
            stack.callback(lambda: vm.stop() if vm.cgroup.exists() else None)
            vm.prepare_cgroup()
            if (vm.cgroup / "memory.swap.max").read_text().strip() != "0":
                raise RuntimeError("VM swap must remain disabled")
            launched_at = time.time()
            vm.start(rootfs, kernel, initramfs, network.config(number), args.inference_endpoint,
                     scale.artifact_url(args.inference_endpoint, ids[number - 1]),
                     120, args.max_turns, reactive_gate=start_gate.url, reactive_cpus=cpus[cpu],
                     idle_every=args.idle_every, idle_seconds=args.idle_seconds,
                     reactive_turn_gate=wake_gate.url,
                     local_artifact=args.local_artifacts.get(ids[number - 1]))
            state = Resident(vm, requested_at, launched_at, node, cpu_node=cpu)
            residents.append(state)
            emit("launched", session=number, instance_id=ids[number-1], cpu_node=cpu,
                 memory_node=node, requested_at=requested_at)

        def handle_event(s, row, now):
            kind = row["kind"]
            if kind in PHASE_ORDER:
                s.phase, s.activity_at, s.turn = kind, now, row["turn"]
                if kind == "waiting_user":
                    wake_gate.due(s.vm.session, s.turn, now)
            if kind == "tool_start":
                s.tool_started[row["turn"], row["action"]] = (now, s.generation)
            if kind == "tool_done":
                s.activity_at = now
                started, generation = s.tool_started.pop(
                    (row["turn"], row["action"]), (now, s.generation))
                guest_seconds = row.get("elapsed_seconds", row["finished_at"] - row["started_at"])
                s.observed_tool_seconds += max(0, guest_seconds)
                s.observed_tools += 1
                interrupted = generation != s.generation
                tool = {**row, "session": s.vm.session, "instance_id": s.vm.manifest["instance_id"],
                        "seconds": now - started if interrupted else guest_seconds,
                        "guest_seconds": guest_seconds, "interrupted_by_spill": interrupted}
                tools.append(tool)
                tool_log.write(json.dumps(tool) + "\n")
            if kind == "replay_done":
                s.phase = ""

        def drain_telemetry(s, now):
            nonlocal malformed_telemetry
            telemetry = s.vm.telemetry_path
            try:
                stream = telemetry.open("rb")
            except FileNotFoundError:
                return
            with stream:
                stream.seek(s.offset)
                while line := stream.readline():
                    if not line.endswith(b"\n"):
                        break
                    s.offset = stream.tell()
                    for marker, row in scale.decode_guest_telemetry(line):
                        if row is None:
                            malformed_telemetry += 1
                            emit("telemetry_record_dropped", session=s.vm.session, marker=marker,
                                 end_offset=s.offset, file=telemetry.name, generation=s.generation)
                        elif marker == "REPLAY_TURN":
                            handle_turn(s, row, now)
                        elif marker == "REACTIVE_EVENT":
                            handle_event(s, row, now)

        def poll():
            if scale.swap_bytes():
                raise RuntimeError("host swap became enabled")
            now = time.time()
            for node, (total, used) in meminfo().items():
                if used >= total * args.memory_threshold_percent / 100:
                    raise RuntimeError(f"node {node} crossed its RAM guard; increase admission headroom")
                if logical_percent is not None:
                    budget = admission_budget(node, 0)
                    if budget["logical_used_bytes"] > budget["logical_limit_bytes"]:
                        emit("logical_memory_guard", memory_node=node, **budget)
                        raise RuntimeError(f"node {node} crossed its logical VM RAM guard")
            for s in residents:
                if s.checkpoint is not None or s.finished_at:
                    continue
                refresh_protection(s, now)
                ready_at = start_gate.started_at.get(s.vm.session)
                if not s.ready and ready_at is not None:
                    s.ready = True
                    s.artifact_ready_at = ready_at
                    emit("artifact_ready", session=s.vm.session, memory_node=s.node,
                         artifact_ready_at=ready_at)
                    if s.vm.session > count:
                        release_replay(s)
                drain_telemetry(s, now)
                if s.vm.done():
                    if not s.vm.replay_complete():
                        detail = s.vm.replay_error() or f"see {s.vm.telemetry_path} and {s.vm.vm_dir / 'serial.log'}"
                        raise RuntimeError(f"session {s.vm.session} exited early: {detail}")
                    s.finished_at = now
                    emit("finished", session=s.vm.session)
                    s.vm.stop()
                elif not s.ready and now - s.launched_at > args.boot_timeout:
                    raise RuntimeError(f"session {s.vm.session} never reached the replay gate")

        def make_slow_room(need):
            while not room(1, need):
                s = select_victim(residents, 1, time.time())
                if s is None:
                    return False
                if shutil.disk_usage(checkpoint_dir).free < ram_for_restore + GIB:
                    return False
                generation = s.generation + 1
                checkpoint = checkpoint_dir / f"session-{s.vm.session:03d}-{generation:03d}"
                wake_gate.block(s.vm.session, True)
                emit("spill_started", session=s.vm.session, phase=s.phase, last_activity_at=s.activity_at)
                result = spill_to_disk(s.vm, checkpoint, args.boot_timeout)
                if s.vm.cgroup.exists():
                    raise RuntimeError("original VM cgroup survived disk spill")
                drain_telemetry(s, result["spill_started_at"])
                wake_at = (wake_gate.due(s.vm.session, s.turn, s.activity_at)
                           if s.phase == "waiting_user" else None)
                s.generation = generation
                s.checkpoint = checkpoint
                s.wake_at = wake_at if wake_at is not None else time.time() + args.idle_seconds
                emit("on_disk", session=s.vm.session, wake_requested_at=s.wake_at, **result)
            return True

        def restore(s):
            emit("restore_started", session=s.vm.session, wake_requested_at=s.wake_at)
            result = restore_to_node1(s.vm, s.checkpoint, cpus[1], args.boot_timeout,
                                      generation=s.generation)
            api(s.vm, "resume")
            s.cpu_node = 1
            wake_gate.block(s.vm.session, False)
            checkpoint = s.checkpoint
            s.checkpoint = None
            s.offset = 0
            s.protected_until = time.time() + args.restore_min_residence_seconds
            shutil.rmtree(checkpoint)
            emit("restored", session=s.vm.session, wake_requested_at=s.wake_at,
                 wake_to_resume_seconds=time.time() - s.wake_at, **result)

        epoch = time.time()
        warmup_replay_epoch = None
        release_index = 0
        deadline = time.monotonic() + args.replay_timeout
        injected_at = None
        saturation = None
        next_session = 1
        blocked_session = None
        last_blocked_budget = None
        settled_block_at = None
        cache_reclaim_attempted = False
        next_promotion_check = None
        promotions = 0
        while True:
            poll()
            now = time.time()
            if time.monotonic() >= deadline:
                raise RuntimeError("tiered workload reached its replay deadline; see tier-events.jsonl")
            if next_session <= count:
                finished = next((s for s in residents if s.finished_at), None)
                if finished is not None:
                    detail = ""
                    if blocked_session is not None:
                        node = int(next_session > args.fast_tier_sessions)
                        detail = f" Session {next_session} was waiting for RAM admission on node {node}."
                    emit("baseline_incomplete", launched=len(residents), target=count,
                         first_finished_session=finished.vm.session, waiting_for_ram=blocked_session,
                         last_blocked_budget=last_blocked_budget)
                    raise RuntimeError(f"baseline session {finished.vm.session} finished with "
                                       f"only {len(residents)}/{count} baseline VMs launched."
                                       f"{detail} See tier-events.jsonl for admission details.")
                desired = epoch + offsets[next_session - 1]
                if now >= desired:
                    node = int(next_session > args.fast_tier_sessions)
                    budget = admission_budget(node, ram_for_boot)
                    if budget["available_bytes"] > ram_for_boot:
                        launch(next_session, node, node, desired)
                        next_session += 1
                        blocked_session = None
                        last_blocked_budget = None
                        settled_block_at = None
                        cache_reclaim_attempted = False
                    else:
                        last_blocked_budget = budget
                        if blocked_session != next_session:
                            blocked_session = next_session
                            emit("baseline_admission_blocked", session=next_session, memory_node=node,
                                 requested_at=desired, **budget)
                            print(f"{case}: baseline session {next_session} waiting for node {node} RAM "
                                  f"({budget['available_bytes'] / GIB:.2f} GiB available after boot "
                                  f"reservations, {ram_for_boot / GIB:.2f} GiB required)", flush=True)
                        if all(s.ready for s in residents):
                            if args.local_artifacts and not cache_reclaim_attempted:
                                cache_reclaim_attempted = True
                                advised, errors = release_workspace_file_cache(args.local_artifacts.values())
                                updated = admission_budget(node, ram_for_boot)
                                emit("baseline_workspace_cache_reclaim", session=next_session, memory_node=node,
                                     files_advised=advised, errors=errors, before_budget=budget,
                                     after_budget=updated)
                                print(f"{case}: requested reclaim of {advised} workspace file caches; "
                                      f"node {node} now has {updated['available_bytes'] / GIB:.2f} GiB "
                                      "available for admission", flush=True)
                                continue
                            now_monotonic = time.monotonic()
                            if settled_block_at is None:
                                settled_block_at = now_monotonic
                            if now_monotonic - settled_block_at >= BASELINE_RAM_STALL_GRACE_SECONDS:
                                emit("baseline_ram_stalled", session=next_session, memory_node=node,
                                     launched=len(residents), target=count, **budget)
                                raise RuntimeError(
                                    f"all {len(residents)} launched baseline VMs are ready, but "
                                    f"session {next_session} needs {ram_for_boot / GIB:.2f} GiB on "
                                    f"node {node} and only {budget['available_bytes'] / GIB:.2f} GiB "
                                    "was available after waiting 30 seconds. "
                                    "See baseline_ram_stalled in tier-events.jsonl.")
            elif injected_at is None:
                if any(s.finished_at for s in residents):
                    ready = sum(s.ready for s in residents)
                    emit("baseline_incomplete", launched=len(residents), target=count, ready=ready,
                         first_finished_session=next(s.vm.session for s in residents if s.finished_at))
                    raise RuntimeError(f"a baseline session finished before all {count} VMs were ready "
                                       f"with the required execution phase mix ({ready} reached the gate)")
                if warmup_replay_epoch is None and all(s.ready for s in residents):
                    warmup_replay_epoch = time.monotonic()
                    emit("baseline_artifacts_ready", count=count, memory_bytes_by_node=meminfo())
                    print(f"{case}: all {count} baseline artifacts ready; starting staggered replay", flush=True)
                if warmup_replay_epoch is not None:
                    elapsed = time.monotonic() - warmup_replay_epoch
                    while release_index < count and elapsed >= offsets[release_index]:
                        release_replay(residents[release_index])
                        release_index += 1
                phase_mix = Counter(s.phase for s in residents if s.phase in PHASE_ORDER)
                if (release_index == count and sum(phase_mix.values()) == count
                        and len(phase_mix) >= args.min_baseline_phases):
                    injected_at = now
                    saturation = meminfo()
                    tier_budgets = args.tier_admission_budget_gib
                    budgets = {node: admission_budget(node, ram_for_boot) for node in (0, 1)}
                    saturated = {node: budget["available_bytes"] <= ram_for_boot
                                 for node, budget in budgets.items()}
                    emit("baseline_resident", count=count, memory_bytes_by_node=saturation,
                         admission_budget_by_node=budgets,
                         admission_budget_exhausted_by_node=saturated,
                         phase_counts=phase_mix,
                         phase_by_session={s.vm.session: s.phase for s in residents})
                    if not args.allow_unsaturated and not all(saturated.values()):
                        available = ", ".join(f"node {node} {budget['available_bytes'] / GIB:.2f} GiB"
                                              for node, budget in budgets.items())
                        raise RuntimeError(f"baseline leaves admission headroom ({available}; a new VM "
                                           f"needs {ram_for_boot / GIB:.2f} GiB). Increase the cohort "
                                           "or set --tier-admission-budget-gib NODE0 NODE1 for a capped test.")
                    if args.promotion_interval_seconds:
                        next_promotion_check = time.monotonic() + args.promotion_interval_seconds
            else:
                wakes = sorted((s for s in residents if s.checkpoint and s.wake_at <= now),
                               key=lambda s: (s.wake_at, s.vm.session))
                if wakes and make_slow_room(ram_for_restore):
                    restore(wakes[0])
                    continue
                if not wakes and next_session <= len(ids):
                    desired = injected_at + offsets[next_session - 1] - offsets[count - 1]
                    if now >= desired:
                        policy = incoming_policies[next_session - count - 1]
                        cpu, node = PLACEMENTS[policy]
                        available = room(0, ram_for_boot) if node == 0 else make_slow_room(ram_for_boot)
                        if node == 0 and not available:
                            victim = select_victim(residents, 0, now)
                            if victim is not None and make_slow_room(
                                    residency(victim.vm.proc.pid).get(0, 0) + 256 * 2**20):
                                if victim.vm.done():
                                    continue
                                demotion_started = time.time()
                                (victim.vm.cgroup / "cpuset.mems").write_text("1")
                                if (victim.vm.cgroup / "cpuset.mems.effective").read_text().strip() != "1":
                                    raise RuntimeError("fast-tier victim was not moved to node 1")
                                victim.node = 1
                                victim.was_demoted = True
                                victim.protected_until = time.time() + args.restore_min_residence_seconds
                                predict_turn(victim, time.time())
                                emit("demoted", session=victim.vm.session, phase=victim.phase,
                                     started_at=demotion_started,
                                     resident_bytes_after=residency(victim.vm.proc.pid))
                                available = room(0, ram_for_boot)
                        if available:
                            launch(next_session, cpu, node, desired)
                            if case == "mixed-placement":
                                emit("incoming_placement", session=next_session, policy=policy,
                                     cpu_node=cpu, memory_node=node)
                            next_session += 1
                checked_at = time.monotonic()
                if next_promotion_check is not None and checked_at >= next_promotion_check:
                    next_promotion_check = checked_at + args.promotion_interval_seconds
                    promotions += int(promote_one(residents, room, 0 if slo_mode else ram_for_boot,
                                                  args.restore_min_residence_seconds, emit,
                                                  slo_cpus=cpus[0] if slo_mode else None))
            if next_session > len(ids) and all(s.finished_at for s in residents):
                break
            time.sleep(0.2)

        rows = [{"session": s.vm.session, "instance_id": s.vm.manifest["instance_id"],
                 "requested_at": s.requested_at, "vm_launched_at": s.launched_at,
                 "artifact_ready_at": s.artifact_ready_at,
                 "workspace_startup_seconds": s.artifact_ready_at - s.launched_at,
                 "replay_released_at": s.replay_released_at,
                 "inference_seconds": s.inference_seconds if s.complete_timing and s.final_turn_seen else None,
                 "tool_seconds": s.tool_seconds if s.complete_timing and s.final_turn_seen else None,
                 "active_replay_seconds": s.active_replay_seconds if s.complete_timing and s.final_turn_seen else None,
                 "startup_plus_active_seconds": (
                     s.artifact_ready_at - s.launched_at + s.active_replay_seconds
                     if s.complete_timing and s.final_turn_seen else None),
                 "replay_finished_at": s.finished_at, "end_to_end_seconds": s.finished_at - s.requested_at,
                 "vm_launch_to_completion_seconds": s.finished_at - s.launched_at}
                for s in residents]
        slo = args.session_slo_seconds
        incoming_met = sum(row[slo_metric] is not None and row[slo_metric] <= slo for row in rows[count:])
        baseline_met = sum(row[slo_metric] is not None and row[slo_metric] <= slo for row in rows[:count])
        unknown_slo = sum(row[slo_metric] is None for row in rows)
        result = {"case": case, "sessions": rows, "baseline_resident_at": injected_at,
                  "baseline_memory_bytes_by_node": saturation,
                  "baseline_admission_budget_by_node": budgets,
                  "baseline_phase_counts": phase_mix,
                  "baseline_admission_budget_exhausted_by_node": saturated,
                  "disk_spills": sum(s.generation for s in residents),
                  "promotions": promotions,
                  "malformed_telemetry_records": malformed_telemetry,
                  "promotion_policy": args.promotion_policy,
                  "promotion_interval_seconds": args.promotion_interval_seconds,
                  "node_cpu_samples_file": "node-cpu-samples.jsonl",
                  "session_slo": {"deadline_seconds": slo, "metric": slo_metric,
                                  "sessions_met": baseline_met + incoming_met, "sessions_tested": len(rows),
                                  "sessions_missed": len(rows) - baseline_met - incoming_met - unknown_slo,
                                  "sessions_unmeasured": unknown_slo,
                                  "baseline_sessions_met": baseline_met, "incoming_sessions_met": incoming_met,
                                  "incoming_sessions_tested": len(rows) - count,
                                  "net_sessions_vs_nominal_baseline": baseline_met + incoming_met - count},
                  "session_latency": {key: percentiles([row[key] for row in rows]) for key in
                                      ("end_to_end_seconds", "vm_launch_to_completion_seconds")}}
        if case == "mixed-placement":
            result["incoming_placements"] = {
                str(count + i): policy for i, policy in enumerate(incoming_policies, 1)}
        if all(row["active_replay_seconds"] is not None for row in rows):
            result["session_latency"]["active_replay_seconds"] = percentiles(
                [row["active_replay_seconds"] for row in rows])
        if tools:
            result["tool_latency"] = percentiles([row["seconds"] for row in tools])
        (path / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
        return result
