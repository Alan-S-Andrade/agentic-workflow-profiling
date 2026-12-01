# All 25 tasks, max_steps 250, fixed interpreter, 2026-11-26 02:12 - 03:10 UTC (58 min, exit 0)

Same as ~/runs/trials/dabstep25-gpt56luna-high-instr-250steps except `--fixed-interpreter`: the agent's code runs in
baseline/fixed_interpreter.py (smolagents 1.3.0's interface, smolagents v1.26.0's evaluator) instead of smolagents
1.3.0's LocalPythonInterpreter (provenance/changes.md, change 6). Every trace records it in
run_start.info.agent.interpreter.

## Files
(2026-11-28: the earlier runs were moved from ~/runs to ~/runs/trials; the text outputs here were made before
the move and still list the old paths.)
- summary.txt: summarize_run.py (per-task table and totals).
- check_traces.txt (+ check_trace_logs/): check_trace.py on all 25 traces; it replays with the interpreter the trace
  names. 24 pass; 1514 see "Trace checks".
- check_1514_step4.py/.txt: the check for 1514 (passes).
- compare_25_tasks_5_runs.txt: compare_tasks.py, per task, a = first run, b = stop-fix, c = instr (10 steps),
  d = instr-250steps, e = this run.
- aggregates_5_runs.txt: aggregates.py, run-level numbers for the same five runs.
- old_code_fixed_interpreter.py, old_code_fixed_interpreter_instr-250steps.txt: the previous run's code replayed with
  the fixed interpreter (see "Answers").
- interpreter_validation/: how the fixed interpreter was checked before the run (README.md there), plus
  replay_vs_cpython_dabstep25-gpt56luna-high-instr-250steps-fixedinterp.txt for this run's code. (diff_replay.py
  labels the recorded results "1.3.0"; for this run they are the fixed interpreter's.)

## Results (previous 250-step run in brackets)
- All 25 tasks ended with final_answer (25), 0 hit the step limit (0), 0 answered without running code on the data (0).
- Steps per task: median 7 (8), max 19 (53). 4 tasks used more than 10 (8): 1749 19, 2550 17, 2748 11, 2760 11.
- 189 LLM calls (296), 188 code actions (287), 1 reply without code (9).
- 38 code errors (94): 14 operation limit (27), 18 disallowed imports (20; mostly pathlib), 4 functions the
  interpreter doesn't provide (repr, format, globals; 1.3.0 doesn't provide them either), 1 invisible U+200B character
  in the code, 1 `'list' object is not callable` (the agent's own bug; CPython raises it too).
  None comes from the interpreter bugs; in the previous run at least 21 did: 7 "'list' object is not an iterator"
  (generator expressions), 6 "argument of type 'bool' is not iterable" (and/or), 6 "Could not index defaultdict",
  2 "... is not supported".
- Time 58 min (94): median task 96 s (70), max 542 s (1749; previous max 1735 s, 2550). 5-hour ChatGPT window
  5% -> 8%, weekly 4%.

## Trace checks
- Prompts and raw replies of all 189 LLM calls match Phoenix in full: no call had more than ~40 input messages, so
  the 128-attribute span limit that cut Phoenix's copy in the previous run didn't apply.
- Replaying every code action with the fixed interpreter gives the recorded outputs and errors, except 1514 step 4,
  which prints `list({str(v) for v in vals})[:8]`, the first 8 elements of a set. Set order changes with every
  Python process, so the replay shows other samples of the same values. check_1514_step4.py checks that everything
  else in that step and in all other steps of 1514 is identical; two replays with different PYTHONHASHSEED also
  differ from each other in these samples.
- This run's code in the fixed interpreter vs in CPython (interpreter_validation/diff_replay.py): of 147 steps
  compared, 137 identical; 9 first differences are the 10M-operation limit (kept from the baseline; CPython has
  none); 1 (2121 step 1) only in the wording of an error the code caught and printed (repr isn't provided: "Forbidden
  function evaluation: 'repr' ..." vs CPython's "name 'repr' is not defined").

## Answers
Equal to the previous run's on 12 of 25 tasks. The default split's answers are hidden, so none can be scored.
To separate what the fix changed from what the agent did differently, old_code_fixed_interpreter.py replays the
previous run's own code with the fixed interpreter. It changes 4 of the 25 answers:
- 1763: all 1000 fee IDs -> 33 IDs ("29, 36, 51, 64, 65, 89, 107, ..."), exactly this run's answer.
- 1749: 71.542341 -> 61.91. This run answered 12387.68, by a different method: its final code adds up the fees of
  all fee rules that match each transaction (its other candidates, e.g. first matching rule, were 3000-5000).
- 2463, 1274: format only. `f"{x:.6f}"`-style format specs are now applied (1.3.0 ignored them): -5.243626 ->
  "-5.24362600000000" (2463, same as this run), 0.12551578947368427 -> 0.125516 (1274; this run 0.126459, the
  10-step run's answer).
For the other 9 differences (1470, 1805, 2581, 2748, 1789, 2760, 1448, 2550, 2569) the old code gives the same answer
with the fixed interpreter, so they come from the agent taking another path. The model isn't deterministic, and one
different reply changes everything after it. Examples: 1470 answered "Not Applicable" in one step without
looking at the data (it guessed a `fee_id` column; the field is `ID`); 2569 answered "" (the guidelines' form of
an empty list) where the previous run listed 5 merchants and the 10-step run "Rafa_AI"; 2581, 2748 and 2760 name
other card schemes. For scale, the two earlier runs with the same interpreter agreed on 11 of the 14 tasks both
answered.
