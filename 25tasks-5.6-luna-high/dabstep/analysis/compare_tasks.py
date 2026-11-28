"""Per-task comparison of several DABstep runs on the tasks of the last run: compare_tasks.py <run_dir>... """
import json, sys
from pathlib import Path
src = open(Path(__file__).with_name("compare_runs.py")).read()
exec(src[: src.index("(oa, A), (ob, B)")])  # reuse load(), trivial(), stats() from compare_runs.py
runs = sys.argv[1:]
order = (Path(runs[-1]) / "tasks.txt").read_text().split()
loaded = [load(r)[1] for r in runs]
print("runs:", *[f"\n  {chr(97 + i)} = {r}" for i, r in enumerate(runs)])
for tid in order:
    print(f"== {tid}")
    for i, L in enumerate(loaded):
        s = stats(L[tid]); ev = L[tid]
        tools = [e for e in ev if e["event"] == "tool_call"]
        fin = next((t for t in tools if t.get("is_final_answer")), None)
        how = "max_steps fallback" if s["maxsteps"] else ("final_answer, code: " + ("constant" if trivial(fin["code"]) else "computed") if fin else "?")
        print(f"  {chr(97 + i)}: steps {s['n_steps']:>2} | data code actions {s['ok_data_tools']:>2} | no-code replies {s['no_block'] + s['empty']:>2} | {how:<32} | {str(s['answer'])[:70]!r}")
