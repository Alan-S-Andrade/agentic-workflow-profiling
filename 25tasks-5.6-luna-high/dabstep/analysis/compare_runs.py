"""Compare two DABstep runs from their traces: compare_runs.py <run_dir_a> <run_dir_b>"""
import ast, json, re, sys
from collections import Counter
from pathlib import Path
BLOCK = re.compile(r"```(?:py|python)?\n(.*?)\n```", re.DOTALL)

def load(run):
    R = Path(run); order = (R / "tasks.txt").read_text().split(); out = {}
    for tid in order:
        ev = [json.loads(l) for l in (R / "output" / "traces" / f"{tid}.trace.jsonl").open()]
        out[tid] = ev
    return order, out

def trivial(code):
    """Code that can't look at the data: bare literals/names (a bare answer smolagents ran as code), constant
    assignments and final_answer(...) of those."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    simple = lambda n: isinstance(n, (ast.Constant, ast.Name)) or (isinstance(n, ast.UnaryOp) and isinstance(n.operand, ast.Constant))
    for st in tree.body:
        v = st.value if isinstance(st, (ast.Expr, ast.Assign)) else None
        if v is None: return False
        if simple(v): continue
        if isinstance(v, ast.Call) and getattr(v.func, "id", None) == "final_answer" and all(simple(a) for a in [*v.args, *[k.value for k in v.keywords]]): continue
        return False
    return True

def stats(ev):
    llm = [e for e in ev if e["event"] == "llm_call" and "error" not in e]
    tools = [e for e in ev if e["event"] == "tool_call"]
    end = [e for e in ev if e["event"] == "run_end"][-1]
    max_steps = next(e for e in ev if e["event"] == "run_start")["info"]["agent"]["max_steps"]
    agent_steps = [e for e in llm if e["step"] < max_steps]  # excl. the max_steps fallback call
    raw = lambda e: e["response"]["choices"][0]["message"]["content"] or ""
    ends = Counter()
    for e in agent_steps:
        r = raw(e)
        cs = e.get("client_stop")
        if cs is not None:  # streamed and closed at "<end_code": can't tell whether the ">" would have followed
            ends["closed_at_stop" if cs["closed_at_stop_sequence"] else "no_stop_seq"] += 1
        else:
            ends["<end_code>" if "<end_code>" in r else "<end_code(broken)" if "<end_code" in r else "Observation:" if "Observation:" in r else "no_stop_seq"] += 1
    data_tools = [t for t in tools if "error" not in t and not trivial(t["code"])]
    return dict(
        empty=sum(not (e["agent_content"] or "").strip() for e in agent_steps),
        no_block=sum(bool((e["agent_content"] or "").strip()) and not BLOCK.search(e["agent_content"]) for e in agent_steps),
        multi_block=sum(len(BLOCK.findall(e["agent_content"] or "")) > 1 for e in agent_steps),
        imitates_tool_json=sum(bool(re.search(r"Calling tools|python_interpreter|'function': \{|to=functions", e["agent_content"] or "")) for e in agent_steps),
        step0_no_block=not BLOCK.search(agent_steps[0]["agent_content"] or "") if agent_steps else None,
        ok_data_tools=len(data_tools), ends=ends, answer=end["answer"], n_steps=end["n_steps"],
        maxsteps=any(s["error"] and s["error"]["type"] == "AgentMaxStepsError" for s in end["steps"]))

(oa, A), (ob, B) = load(sys.argv[1]), load(sys.argv[2])
assert oa == ob
tot = {k: Counter() for k in "ab"}
print(f"{'task':>5} | {'steps a→b':>9} | {'empty':>5} | {'noblk':>5} | {'multi':>5} | {'dataOK':>6} | answers a / b")
for tid in oa:
    a, b = stats(A[tid]), stats(B[tid])
    for k, s in (("a", a), ("b", b)):
        tot[k].update({f: s[f] for f in ("empty", "no_block", "multi_block", "imitates_tool_json", "ok_data_tools")})
        tot[k].update(s["ends"]); tot[k]["maxsteps"] += s["maxsteps"]; tot[k]["step0_no_block"] += bool(s["step0_no_block"])
        tot[k]["answered_without_data"] += (not s["maxsteps"] and s["ok_data_tools"] == 0)
    same = "=" if str(a["answer"]).strip().lower() == str(b["answer"]).strip().lower() else " "
    print(f"{tid:>5} | {a['n_steps']:>3}{'*' if a['maxsteps'] else ' '}→{b['n_steps']:>3}{'*' if b['maxsteps'] else ' '} | {a['empty']:>2}/{b['empty']:<2} | {a['no_block']:>2}/{b['no_block']:<2} | {a['multi_block']:>2}/{b['multi_block']:<2} | {a['ok_data_tools']:>2}/{b['ok_data_tools']:<3} | {same} {str(a['answer'])[:38]!r} / {str(b['answer'])[:38]!r}")
print("(* = hit max_steps; columns a/b; empty = empty replies, noblk = non-empty replies with no code block, multi = replies with >1 code block, dataOK = successful code actions that do more than state/return a constant)")
for k, name in (("a", sys.argv[1]), ("b", sys.argv[2])):
    print(name, dict(tot[k]))
