"""Summarize a DABstep run from its traces: summarize_run.py <run_dir>"""
import json, sys, statistics as st
from pathlib import Path
R = Path(sys.argv[1]); T = R / "output" / "traces"
order = (R / "tasks.txt").read_text().split()
rows, allcalls = [], []
for tid in order:
    ev = [json.loads(l) for l in (T / f"{tid}.trace.jsonl").open()]
    task = ev[0]["task"]; end = [e for e in ev if e["event"] == "run_end"][-1]
    llm = [e for e in ev if e["event"] == "llm_call"]; tools = [e for e in ev if e["event"] == "tool_call"]
    allcalls += [(tid, e) for e in llm]
    u = lambda k: sum((e.get("usage") or {}).get(k) or 0 for e in llm)
    step_err = [s["error"]["type"] for s in end["steps"] if s["error"]]
    rows.append(dict(tid=tid, level=task["level"], answer=end["answer"], n_steps=end["n_steps"], elapsed=end["elapsed_s"],
        llm=len(llm), llm_err=sum("error" in e for e in llm), length=sum(e.get("finish_reason") == "length" for e in llm),
        cut=sum(bool(e.get("stop_cut")) for e in llm), tools=len(tools), tool_err=sum("error" in t for t in tools),
        final=any(t.get("is_final_answer") for t in tools), maxsteps="AgentMaxStepsError" in step_err, step_err=step_err,
        pt=u("prompt_tokens"), ct=u("completion_tokens"), rt=u("reasoning_tokens"), cached=u("cached_tokens"),
        llm_s=sum(e["duration_s"] for e in llm), tool_s=sum(t["duration_s"] for t in tools),
        size=(T / f"{tid}.trace.jsonl").stat().st_size, run_err=end["error"]))
print(f"{'task':>5} {'lvl':4} {'steps':>5} {'llm':>3} {'len':>3} {'cut':>3} {'tool':>4} {'terr':>4} {'fin':>3} {'max':>3} {'time_s':>7} {'llm_s':>6} {'prompt':>8} {'compl':>7} {'reason':>7} {'cached%':>7} {'KB':>6}  answer")
for r in rows:
    print(f"{r['tid']:>5} {r['level'][:4]:4} {r['n_steps']:>5} {r['llm']:>3} {r['length']:>3} {r['cut']:>3} {r['tools']:>4} {r['tool_err']:>4} {'y' if r['final'] else '-':>3} {'y' if r['maxsteps'] else '-':>3} "
          f"{r['elapsed']:>7.0f} {r['llm_s']:>6.0f} {r['pt']:>8} {r['ct']:>7} {r['rt']:>7} {100*r['cached']/max(r['pt'],1):>6.0f}% {r['size']/1024:>6.0f}  {r['answer'][:70]!r}")
S = lambda k: sum(r[k] for r in rows)
print("\nTOTALS: tasks", len(rows), "| final_answer via tool:", sum(r["final"] for r in rows), "| hit max_steps:", sum(r["maxsteps"] for r in rows),
      "| run errors:", sum(bool(r["run_err"]) for r in rows))
print("llm calls", S("llm"), "| llm errors", S("llm_err"), "| finish=length", S("length"), "| stop_cut", S("cut"))
print("tool calls", S("tools"), "| tool errors", S("tool_err"))
print("tokens (streamed calls closed early: local estimates, no reasoning): prompt", S("pt"), "cached", S("cached"), f"({100*S('cached')/S('pt'):.0f}%)", "| completion", S("ct"), "reasoning", S("rt"))
print(f"time: total task {S('elapsed'):.0f}s, llm {S('llm_s'):.0f}s, tool {S('tool_s'):.0f}s; per task median {st.median(r['elapsed'] for r in rows):.0f}s min {min(r['elapsed'] for r in rows):.0f}s max {max(r['elapsed'] for r in rows):.0f}s")
print("steps: median", st.median(r["n_steps"] for r in rows), "| by level:", {lv: [r["n_steps"] for r in rows if r["level"] == lv] for lv in ("easy", "hard")})
ln = [e for _, e in allcalls if e.get("finish_reason") == "length"]; ok = [e for _, e in allcalls if e.get("finish_reason") == "stop"]
for name, xs in (("length", ln), ("stop", ok)):
    if xs: print(f"finish={name}: n={len(xs)} median dur {st.median(e['duration_s'] for e in xs):.1f}s, median completion {st.median(e['usage']['completion_tokens'] for e in xs)}, median reasoning {st.median(e['usage']['reasoning_tokens'] or 0 for e in xs)}")
cs = [e for _, e in allcalls if e.get("client_stop")]
if cs:
    closed = [e for e in cs if e["client_stop"]["closed_at_stop_sequence"]]
    print(f"client-side stop (streamed): {len(cs)} calls, {len(closed)} closed at a stop sequence "
          f"(median time to stop {st.median(e['client_stop']['time_to_stop_s'] for e in closed):.1f}s; usage estimated locally for "
          f"{sum(not e['client_stop']['usage_from_backend'] for e in cs)} calls: their reasoning/cached tokens are unknown)" if closed else f"client-side stop: {len(cs)} calls, none closed early")
    exact = [e for _, e in allcalls if "usage" in e and (not e.get("client_stop") or e["client_stop"]["usage_from_backend"])]
    print(f"  backend-reported usage ({len(exact)} calls): prompt {sum(e['usage']['prompt_tokens'] for e in exact)}, cached {sum(e['usage']['cached_tokens'] or 0 for e in exact)}, "
          f"completion {sum(e['usage']['completion_tokens'] for e in exact)}, reasoning {sum(e['usage']['reasoning_tokens'] or 0 for e in exact)}")
    est = [e for e in cs if not e["client_stop"]["usage_from_backend"]]
    if est: print(f"  estimated usage ({len(est)} calls): prompt ~{sum(e['usage']['prompt_tokens'] for e in est)}, visible completion ~{sum(e['usage']['completion_tokens'] for e in est)}")
print("finish reasons:", {k: sum(1 for _, e in allcalls if e.get("finish_reason") == k) for k in {e.get("finish_reason") for _, e in allcalls}})
print("step errors:", {k: sum(r["step_err"].count(k) for r in rows) for k in {x for r in rows for x in r["step_err"]}})
used = sorted((e["end_time"], e.get("rate_limit_headers", {})) for _, e in allcalls if e.get("rate_limit_headers"))
for t, h in (used[0], used[-1]):
    print("usage", {k: v for k, v in h.items() if "percent" in k or "reset" in k or "window" in k})
print(f"trace size total {S('size')/1e6:.1f} MB")
