"""Which answers of an earlier run change if its own code is run with the fixed interpreter?
old_code_fixed_interpreter.py <run_dir>   (from ~/DABstep, PYTHONPATH=/home/cc/DABstep:/home/cc/DABstep/baseline)

For each task, all recorded code actions are replayed in order in one FixedPythonInterpreter (same imports, read-only
open, operation limit as in the run), and the step that ended the task in the run (final_answer) is compared with the
recorded answer. Like interpreter_bugs.py (which patched in only 3 fixes) this measures what the same code computes
with the fix, not what the agent would have done next: later code was written after seeing the buggy outputs."""
import json, sys
from collections import Counter
from pathlib import Path
from fixed_interpreter import FixedPythonInterpreter
from constants import ADDITIONAL_AUTHORIZED_IMPORTS
from utils import read_only_open

run = Path(sys.argv[1])
tot = Counter()
print("run:", run)
for tid in (run / "tasks.txt").read_text().split():
    ev = [json.loads(l) for l in (run / "output" / "traces" / f"{tid}.trace.jsonl").open()]
    tools = [e for e in ev if e["event"] == "tool_call"]
    end = [e for e in ev if e["event"] == "run_end"][-1]
    interp = FixedPythonInterpreter(ADDITIONAL_AUTHORIZED_IMPORTS, {})
    interp.static_tools.update({"open": read_only_open})
    fixed, differ = None, 0
    for t in tools:
        try:
            out, logs, fin = interp(t["code"], {})
            res = ("final", str(out)) if fin else ("ok", logs)
        except Exception as e:
            res = ("error", type(e).__name__)
        rec = ("final", t["output"]) if t.get("is_final_answer") else ("error", t["error"]["type"]) if "error" in t else ("ok", t.get("execution_logs"))
        differ += res[0] != rec[0] or (res[0] == "final" and res[1] != rec[1])
        if t.get("is_final_answer"):
            fixed = res
    if fixed is None:
        verdict = "no code answer in the run"
    elif fixed == ("final", str(end["answer"])):
        verdict = "same answer"
    else:
        verdict = "DIFFERENT"
    tot[verdict] += 1
    extra = f"  recorded {str(end['answer'])[:60]!r} -> {fixed[0]} {str(fixed[1])[:60]!r}" if verdict == "DIFFERENT" else ""
    print(f"{tid:>5} {len(tools):>3} actions, {differ:>2} with another outcome (final/error/ok)  {verdict}{extra}")
print("TOTALS:", dict(tot))
