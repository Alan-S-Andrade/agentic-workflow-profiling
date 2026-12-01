"""1514 step 4 prints `list({str(v) for v in vals})[:8]`: the first 8 elements of a set, which depend on the process's
string hash seed, so check_trace.py's replay differs there. This replays all tool calls of 1514 as check_trace.py does
and requires identical results, except in step 4's "<field> null <n> unique sample [...]" lines, where the text before
the list must be identical and the list must have the same length with distinct values. Run under two PYTHONHASHSEED
values (check_1514_step4.txt): the two replays also show different samples."""
import ast, json, re, sys
from fixed_interpreter import FixedPythonInterpreter
from constants import ADDITIONAL_AUTHORIZED_IMPORTS
from utils import read_only_open
ev = [json.loads(l) for l in open(sys.argv[1])]
tools = [e for e in ev if e["event"] == "tool_call"]
interp = FixedPythonInterpreter(ADDITIONAL_AUTHORIZED_IMPORTS, {})
interp.static_tools.update({"open": read_only_open})
SAMPLE = re.compile(r"^(.* unique sample )(\[.*\])$")
for t in tools:
    try:
        out, logs, fin = interp(t["code"], {})
    except Exception as e:
        assert t.get("error", {}).get("type") == type(e).__name__, (t["step"], e); continue
    assert "error" not in t and (str(out), fin) == (t["output"], t["is_final_answer"]), t["step"]
    if logs == t["execution_logs"]:
        continue
    assert t["step"] == 4, t["step"]
    rec, rep = t["execution_logs"].splitlines(), logs.splitlines()
    assert len(rec) == len(rep)
    n = 0
    for a, b in zip(rec, rep):
        ma, mb = SAMPLE.match(a), SAMPLE.match(b)
        if not ma:
            assert a == b, (a, b); continue
        assert ma.group(1) == mb.group(1), (a, b)
        sa, sb = ast.literal_eval(ma.group(2)), ast.literal_eval(mb.group(2))
        assert len(sa) == len(sb) and len(set(sb)) == len(sb), (a, b)
        n += sa != sb
    print("  first sample line, recorded:", next(l for l in rec if SAMPLE.match(l))[:100])
    print("  first sample line, replayed:", next(l for l in rep if SAMPLE.match(l))[:100])
    print(f"step 4: same except the order-dependent 'unique sample' lists ({n} lines differ there, rest identical)")
print(f"replayed all {len(tools)} tool calls of 1514; only step 4 differs, as above")
