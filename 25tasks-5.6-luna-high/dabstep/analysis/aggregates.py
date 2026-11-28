"""Run-level numbers for several DABstep runs of the same 25 tasks: aggregates.py <run_dir>..."""
import json, re, statistics, sys
from collections import Counter
from pathlib import Path
src = open(Path(__file__).with_name("compare_runs.py")).read()
exec(src[: src.index("(oa, A), (ob, B)")])  # load(), trivial(), stats()
runs = sys.argv[1:]
rows = {}
for run in runs:
    order, L = load(run)
    t = Counter(); steps, times, answers = [], [], {}
    for tid in order:
        ev = L[tid]; s = stats(ev)
        tools = [e for e in ev if e["event"] == "tool_call"]
        llm = [e for e in ev if e["event"] == "llm_call"]
        end = [e for e in ev if e["event"] == "run_end"][-1]
        errs = [(t_.get("error") or {}).get("message", "") for t_ in tools]
        t["tasks without data code"] += s["ok_data_tools"] == 0
        t["final answers without data code"] += (not s["maxsteps"] and s["ok_data_tools"] == 0)
        t["no-code replies"] += s["no_block"] + s["empty"]
        t["parsing errors"] += sum(1 for st in end["steps"] if st["error"] and st["error"]["type"] == "AgentParsingError")
        t["max_steps hits"] += s["maxsteps"]
        t["ended with final_answer"] += any(x.get("is_final_answer") for x in tools)
        t["operation-limit errors"] += sum("max number of operations" in m for m in errs)
        t["import-not-allowed errors"] += sum(bool(re.search(r"Import.*not allowed", m)) for m in errs)
        t["tool errors"] += sum("error" in x for x in tools)
        t["LLM calls"] += len(llm)
        t["tool calls"] += len(tools)
        steps.append(end["n_steps"]); times.append(end["elapsed_s"]); answers[tid] = (s["maxsteps"], str(s["answer"]).strip())
    used = [int(h["x-codex-primary-used-percent"]) for _, h in sorted(  # in time order (tasks.txt order isn't)
        (e["time"], e.get("rate_limit_headers") or {}) for tid in order for e in L[tid] if e["event"] == "llm_call")
        if "x-codex-primary-used-percent" in h]
    t["steps per task: median"] = statistics.median(steps); t["steps per task: max"] = max(steps)
    t["tasks over 10 steps"] = sum(x > 10 for x in steps)
    t["task time: total min"] = round(sum(times) / 60); t["task time: median s"] = round(statistics.median(times))
    t["task time: max s"] = round(max(times))
    t["5h usage % (first→last)"] = f"{used[0]}→{used[-1]}" if used else "?"
    rows[run] = (t, answers)
keys = list(dict.fromkeys(k for t, _ in rows.values() for k in t))
names = [Path(r).name.replace("dabstep25-gpt56luna-high", "") or "(first)" for r in runs]
W = [max(18, len(n) + 2) for n in names]
print(f"{'':34}" + "".join(f"{n:>{w}}" for n, w in zip(names, W)))
for k in keys:
    print(f"{k:34}" + "".join(f"{str(rows[r][0][k]):>{w}}" for r, w in zip(runs, W)))
# answer agreement of the last run with each earlier run, on tasks where both ended with an answer (no max_steps)
last = rows[runs[-1]][1]
for r, n in zip(runs[:-1], names[:-1]):
    other = rows[r][1]
    both = [tid for tid in last if not last[tid][0] and not other[tid][0]]
    same = [tid for tid in both if last[tid][1].lower() == other[tid][1].lower()]
    print(f"answers equal to {n}: {len(same)}/{len(both)} tasks where both runs answered ({', '.join(t for t in both if t not in same)} differ)")
