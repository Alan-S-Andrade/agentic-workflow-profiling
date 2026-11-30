"""Replay the recorded code actions of a run, task by task, in fixed_interpreter.FixedPythonInterpreter and in CPython,
and compare step by step with what the run recorded (smolagents 1.3.0's interpreter).
diff_replay.py <run_dir>   (from ~/DABstep, PYTHONPATH=/home/cc/DABstep:/home/cc/DABstep/baseline)

CPython gets what the interpreter allows: the same builtins (v1.26's BASE_PYTHON_TOOLS, exception classes), the same
imports (an authorized module or its submodules), the read-only open, and a final_answer that ends the code. So a
difference between the two is one of semantics, not of what is allowed. Per task, steps are compared up to the first
difference between the fixed interpreter and CPython (after it their states may differ), which is reported.
"""

import ast
import builtins
import contextlib
import io
import json
import re
import signal
import sys
from collections import Counter
from pathlib import Path

from fixed_interpreter import FixedPythonInterpreter
import smolagents_v1_26_0_executor as v126
from smolagents.utils import BASE_BUILTIN_MODULES, truncate_content
from smolagents.local_python_executor import MAX_LEN_OUTPUT
import difflib
from constants import ADDITIONAL_AUTHORIZED_IMPORTS
from utils import read_only_open

AUTH = set(BASE_BUILTIN_MODULES) | set(ADDITIONAL_AUTHORIZED_IMPORTS)


class Final(BaseException):
    pass


def final_answer(value):
    raise Final(value)


def restricted_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level == 0 and not any(name == m or name.startswith(m + ".") for m in AUTH):
        raise ImportError(f"Import of {name} is not allowed")
    return builtins.__import__(name, globals, locals, fromlist, level)


def cpython_globals():
    b = {k: v for k, v in v126.BASE_PYTHON_TOOLS.items() if k != "print"}
    b |= {"print": print, "__import__": restricted_import, "__build_class__": builtins.__build_class__,
          "open": read_only_open, **v126.ERRORS}
    return {"__builtins__": b, "final_answer": final_answer, "__name__": "__main__"}


def shown(logs):
    """The interpreter cuts printed output (1.3.0's truncate_content at 50000); do the same for CPython's."""
    return truncate_content(logs, max_length=MAX_LEN_OUTPUT)


class Timeout(Exception):
    pass


def run_cpython(code, g, seconds=120):
    buf = io.StringIO()
    def alarm(*_):
        raise Timeout()
    signal.signal(signal.SIGALRM, alarm)
    signal.alarm(seconds)
    try:
        with contextlib.redirect_stdout(buf):
            exec(compile(code, "<code>", "exec"), g)
        return {"error": None, "final": False, "value": None, "logs": shown(buf.getvalue())}
    except Final as f:
        return {"error": None, "final": True, "value": f.args[0], "logs": shown(buf.getvalue())}
    except Timeout:
        return {"error": "Timeout", "final": False, "value": None, "logs": buf.getvalue()}
    except BaseException as e:
        return {"error": type(e).__name__, "final": False, "value": None, "logs": buf.getvalue(), "msg": str(e)[:200]}
    finally:
        signal.alarm(0)


def run_fixed(interp, code):
    try:
        out, logs, final = interp(code, {})
        return {"error": None, "final": final, "value": out if final else None, "logs": logs}
    except BaseException as e:
        return {"error": type(e).__name__, "final": False, "value": None, "logs": interp.last_print_outputs,
                "msg": str(e)[-200:]}


def norm(text):
    """Printed sets come out in another order in every process: sort set literals and lines."""
    def sort_sets(m):
        try:
            v = ast.literal_eval(m.group(0))
        except (ValueError, SyntaxError):
            return m.group(0)
        return repr(sorted(v, key=repr)) if isinstance(v, set) else m.group(0)
    return sorted(re.sub(r"\{[^{}]*\}", sort_sets, line) for line in (text or "").splitlines())


def same(a, b):
    if bool(a["error"]) != bool(b["error"]) or a["final"] != b["final"]:
        return False
    if a["final"] and str(a["value"]) != str(b["value"]):
        return False
    return a["error"] is not None or norm(a["logs"]) == norm(b["logs"])  # after an error, logs differ in format


run = Path(sys.argv[1])
tot, firsts = Counter(), []
only = sys.argv[2:]
for tid in only or (run / "tasks.txt").read_text().split():
    tools = [e for e in map(json.loads, (run / "output" / "traces" / f"{tid}.trace.jsonl").open()) if e["event"] == "tool_call"]
    interp = FixedPythonInterpreter(ADDITIONAL_AUTHORIZED_IMPORTS, {})
    interp.static_tools.update({"open": read_only_open})
    g = cpython_globals()
    diverged = False
    for t in tools:
        new = run_fixed(interp, t["code"])
        cpy = run_cpython(t["code"], g)
        rec = {"error": (t.get("error") or {}).get("type"), "final": bool(t.get("is_final_answer")),
               "value": t.get("output") if t.get("is_final_answer") else None, "logs": t.get("execution_logs") or ""}
        if diverged:
            tot["steps after the first difference (not compared)"] += 1
            continue
        tot["steps compared"] += 1
        if same(new, cpy):
            tot["fixed == CPython"] += 1
            rec_same = same(rec, cpy)
            tot["  of them, recorded (1.3.0) differs from CPython" if not rec_same else "  of them, recorded (1.3.0) the same"] += 1
            continue
        oplimit = "max number of operations" in (new.get("msg") or "")
        kind = ("op limit in the interpreter (CPython has none)" if oplimit else
                "CPython timeout" if cpy["error"] == "Timeout" else "DIFFERENT")
        tot[f"first difference: {kind}"] += 1
        firsts.append((tid, t["step"], kind, new.get("error"), (new.get("msg") or "")[-160:], cpy.get("error"), (cpy.get("msg") or "")[:120],
                       None if new["error"] else norm(new["logs"])[:3], None if cpy["error"] else norm(cpy["logs"])[:3]))
        diverged = True
        if kind == "DIFFERENT":
            print(f"--- {tid} step {t['step']}: fixed error={new['error']} final={new['final']} value={str(new['value'])[:80]!r} | "
                  f"cpython error={cpy['error']} final={cpy['final']} value={str(cpy['value'])[:80]!r} {cpy.get('msg', '')!r}")
            for line in list(difflib.unified_diff(new["logs"].splitlines(), cpy["logs"].splitlines(), "fixed", "cpython", lineterm="", n=0))[:12]:
                print("     ", line[:300])
print("run:", run)
for f in firsts:
    print(" ", f[:3], "| fixed:", f[3], repr(f[4]), "| cpython:", f[5], repr(f[6]), "| logs fixed/cpython:", f[7], f[8])
print("TOTALS:", dict(tot))
