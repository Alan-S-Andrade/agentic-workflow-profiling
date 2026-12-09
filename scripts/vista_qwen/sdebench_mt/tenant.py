"""One tenant: pull SWE-bench instances from a shared queue; for each, boot a private
microVM, run mini-swe-agent against the shared vLLM server, evaluate, tear down."""
import json, os, random, signal, threading, time, traceback
from pathlib import Path

import yaml

from sdebench_mt.vmm import MicroVM, ROOT
from sdebench_mt.swebench_eval import collect_patch, evaluate


class EventLog:
    def __init__(self, path, **tags):
        self.f = open(path, "a", buffering=1)
        self.tags = tags
        self.lock = threading.Lock()

    def __call__(self, rec):
        with self.lock:
            self.f.write(json.dumps({**self.tags, **rec}) + "\n")


def make_model(cfg, log, before_turn=None, seed=None):
    from minisweagent.models.litellm_model import LitellmModel

    class TimedModel(LitellmModel):
        """Records wall time and token usage of every chat completion."""

        turn = 0

        def query(self, messages, **kwargs):
            self.turn += 1
            if before_turn and self.turn > 1:
                before_turn(self.turn)
            if seed is not None:
                kwargs["seed"] = (seed + self.turn) % (2**31)
            return super().query(messages, **kwargs)

        def _query(self, messages, **kwargs):
            t0 = time.time()
            rec = {"kind": "llm", "started_at": t0, "n_messages": len(messages)}
            try:
                resp = super()._query(messages, **kwargs)
                u = getattr(resp, "usage", None)
                if u is not None:
                    rec["prompt_tokens"] = getattr(u, "prompt_tokens", None)
                    rec["completion_tokens"] = getattr(u, "completion_tokens", None)
                    det = getattr(u, "prompt_tokens_details", None)
                    rec["cached_tokens"] = getattr(det, "cached_tokens", None) if det else None
                    cdet = getattr(u, "completion_tokens_details", None)
                    rec["reasoning_tokens"] = getattr(cdet, "reasoning_tokens", None) if cdet else None
                rec["ok"] = True
                return resp
            except Exception as e:
                rec.update(ok=False, timed_out=is_timeout(e), error=f"{type(e).__name__}: {e}"[:500])
                raise
            finally:
                rec["duration_ms"] = (time.time() - t0) * 1000
                log(rec)

    return TimedModel(**cfg)


def is_timeout(exc):
    return isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower()


class SessionDeadline(BaseException):
    """Hard wall clock deadline even while the model client is retrying."""


def expire_session(*_):
    raise SessionDeadline


def pace_turns(vm, args, log, rng):
    from sdebench_mt.guest_tier import GuestTier

    tier = None
    if args["tier"] == "hbm":
        tier = GuestTier(vm, int(args["hbm_reserve_gib"] * (1 << 30)), args["min_mem_frac"],
                         args["wake_timeout_s"], log)

    def idle(turn):
        delay_s = rng.uniform(args["idle_min_s"], args["idle_max_s"])
        t0 = time.time()
        log({"kind": "idle_start", "turn": turn, "started_at": t0, "scheduled_s": delay_s})
        if tier is not None:
            wake_t = tier.idle(delay_s, turn)
        else:
            time.sleep(delay_s)
            wake = time.monotonic()
            wake_t = time.time()
            vm.request({"op": "ping"}, timeout=5)
            log({"kind": "wake", "turn": turn, "started_at": wake_t, "paused": False,
                 "duration_ms": (time.monotonic() - wake) * 1000})
        log({"kind": "idle_end", "turn": turn, "started_at": t0, "scheduled_s": delay_s,
             "actual_idle_s": wake_t - t0})

    return idle


def mem_available_frac(node=0):
    """Reclaimable fraction of NUMA node `node` (Grace LPDDR; node1 is the GPU's HBM).
    Node 0 holds tenant VM memory and, in the offload arm, vLLM's CPU KV cache."""
    path = f"/sys/devices/system/node/node{node}/meminfo"
    info = {}
    for l in open(path):
        parts = l.replace(":", " ").split()
        info[parts[2]] = int(parts[3])
    return (info["MemFree"] + info.get("Inactive(file)", 0)) / info["MemTotal"]


def run_tenant(tenant_id, queue, args, results_q):
    """Process entry point. `args` is a plain dict (picklable)."""
    from minisweagent.agents.default import DefaultAgent
    from sdebench_mt.microvm_env import MicroVMEnvironment

    os.environ.setdefault("MSWEA_COST_TRACKING", "ignore_errors")
    out = Path(args["out_dir"]) / "tenants" / f"t{tenant_id:03d}"
    out.mkdir(parents=True, exist_ok=True)
    cfg = yaml.safe_load(open(args["agent_config"]))
    insts = {x["instance_id"]: x for x in map(json.loads, open(args["instances"]))}
    capacity = args.get("capacity_run", False)
    if capacity:
        signal.signal(signal.SIGALRM, expire_session)
    while True:
        if args.get("dispatch_deadline") and time.time() > args["dispatch_deadline"]:
            return  # leave the rest of the queue; in-flight instances already finished
        job = queue.get()
        if job is None:
            return
        slot, iid = job if capacity else (None, job)
        name = f"{slot:05d}-{iid}" if capacity else iid
        log = EventLog(out / f"{name}.events.jsonl", tenant=tenant_id, instance_id=iid, slot=slot)
        res = {"tenant": tenant_id, "instance_id": iid, "t_start": time.time()}
        if capacity:
            res["slot"] = slot
        vm = MicroVM(f"t{tenant_id:03d}-{name}", f"{args['images']}/{iid}.ext4", args["vm_dir"],
                     vcpus=args["vm_vcpus"], mem_mb=args["vm_mem_mb"], cpuset=args.get("vm_cpuset"),
                     mem_node=args.get("vm_mem_node"), track_ram=capacity)
        stage = "admission"
        seen_timeout = False
        try:
            admission_start = time.monotonic()
            while mem_available_frac(args.get("vm_mem_node", 0)) < args["min_mem_frac"]:
                if capacity and time.monotonic() - admission_start >= args["admission_timeout_s"]:
                    raise TimeoutError("Grace memory admission deadline")
                time.sleep(2)
            if capacity:
                res["admission_s"] = time.monotonic() - admission_start
                signal.setitimer(signal.ITIMER_REAL, args["session_timeout_s"])
            else:
                res["t_start"] = time.time()
            stage = "boot"
            vm.start()
            res["boot_s"] = vm.boot_s
            res["vmm_pid"] = vm.pid
            log({"kind": "vm_boot", "started_at": vm.boot_started, "duration_ms": vm.boot_s * 1000, "vmm_pid": vm.pid})
            def record(event):
                nonlocal seen_timeout
                seen_timeout |= event.get("timed_out", False)
                log(event)

            stage = "agent"
            seed = args["seed"] + 1009 * slot if capacity else None
            idle = pace_turns(vm, args, record, random.Random(seed)) if capacity else None
            model = make_model(cfg["model"], record, idle, seed)
            env = MicroVMEnvironment(vm, on_exec=record, **cfg["environment"])
            agent = DefaultAgent(model, env, **(cfg["agent"] | {"output_path": out / f"{name}.traj.json"}))
            t0 = time.time()
            info = agent.run(insts[iid]["problem_statement"])
            res["agent_s"] = time.time() - t0
            res["exit_status"] = info.get("exit_status")
            res["n_calls"] = agent.n_calls
            if capacity and (seen_timeout or res["exit_status"] == "TimeExceeded"):
                raise TimeoutError("agent, model request or tool command timed out")
            stage = "grading"
            patch = info.get("submission") or ""
            if not patch.strip():  # fall back to the working-tree diff (e.g. step limit hit)
                patch = collect_patch(vm, strict_timeouts=capacity)
                res["patch_source"] = "worktree"
            t0 = time.time()
            ev = evaluate(vm, insts[iid], patch, strict_timeouts=capacity)
            res["eval_s"] = time.time() - t0
            res.update(resolved=ev["resolved"], eval_reason=ev["reason"], patch_bytes=ev["patch_bytes"])
            (out / f"{name}.patch").write_text(patch)
        except SessionDeadline:
            res.update(resolved=False, timed_out=True, failed_stage=stage, error="session deadline")
        except Exception as e:
            res.update(resolved=False, error=f"{type(e).__name__}: {e}"[:2000], tb=traceback.format_exc()[-3000:])
            if capacity:
                res.update(timed_out=seen_timeout or is_timeout(e), failed_stage=stage)
            try:
                res["vm_tail"] = vm.tail(1500)
            except Exception:
                pass
        finally:
            if capacity:
                signal.setitimer(signal.ITIMER_REAL, 0)
            vm.stop()
            res["t_end"] = time.time()
            res["wall_s"] = res["t_end"] - res["t_start"]
            (out / f"{name}.result.json").write_text(json.dumps(res, indent=1))
            log.f.close()
            results_q.put(res)
