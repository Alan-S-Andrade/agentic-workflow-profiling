# Validation of baseline/fixed_interpreter.py (before the run)

- snippets.py: 65 small programs, run in the interpreter and in CPython; prints those that differ.
  snippets_smolagents_1.3.0.txt: 1.3.0's interpreter (as in the published baseline and all earlier runs): 26 differ.
  snippets_fixed_interpreter.txt: fixed_interpreter.py: 7 differ, all documented in fixed_interpreter.py:
  final_in_try (intended: final_answer is no longer caught by `except Exception`; the CPython stand-in is an
  Exception there), print sep/end, for/while-else, **kwargs with named params, star unpacking, := (none of these
  occurs in the 848 code actions of the earlier runs).
- diff_replay.py: every recorded code action of the 5 earlier runs (~/runs/trials/dabstep25-gpt56luna-high{,-stopfix,-instr,
  -instr-250steps}, ~/runs/trials/dabstep7-gpt56luna-high-instr), replayed task by task in fixed_interpreter.py and in CPython
  (CPython given the same builtins, imports, read-only open and output truncation), compared step by step up to the
  first difference per task (after it the two states can differ). replay_vs_cpython_<run>.txt. Summed over the 5 runs:
  696 steps compared, 672 identical to CPython (77 of them are steps where the recorded 1.3.0 result differs from
  CPython), 24 first differences, all the interpreter's 10M-operation limit (kept from the baseline; CPython has none),
  152 later steps not compared.
  An earlier pass found one more bug (2569 step 5, also present in 1.3.0): return/break/continue inside try with
  `except:` / `except Exception:` were caught by the handler; fixed in fixed_interpreter.py before this pass.
