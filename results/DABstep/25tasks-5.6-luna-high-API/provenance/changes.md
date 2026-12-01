Same tasks, model, reasoning effort, concurrency and agent prompts as ~/runs/trials/dabstep25-gpt56luna-high (and ~/runs/trials/dabstep25-gpt56luna-high-stopfix, -instr, -instr-250steps). Changes 1-3 as in the stop-fix rerun; change 4 as in the -instr run (first tried in ~/runs/trials/dabstep7-gpt56luna-high-instr); change 5 as in the -instr-250steps run; change 6 is new here:
1. --max-tokens 16000 (published baseline: 3000). For gpt-5.6-luna the cap includes the hidden reasoning; in the first run
   it was hit by 46 of 194 calls, 9 of which came back empty (all 3000 tokens spent reasoning).
2. Client-side stop sequences (baseline/custom_litellm.py: completion_with_client_stop). chatgpt/ can't apply `stop`, so the
   reply is streamed and the stream closed at the first "<end_code>" / "Observation:". The wire request is otherwise
   identical (checked: same body and headers; LiteLLM streams from this backend either way). For calls closed early the
   backend sends no usage: their usage is a local estimate and reasoning/cached tokens are null (trace field client_stop).
3. Stop list extended with "<end_code" (no ">"): custom_litellm.with_broken_end_code_stop. The model sometimes writes the
   marker without ">" and keeps going; smolagents then runs all code blocks of the reply together (task 2697 in the dev
   tests: 3 and 5 blocks in one step). "<end_code>" starts with "<end_code", so normal replies stop at the same place.
   The traced request shows stop = ["<end_code>", "Observation:", "<end_code"].
4. Instructions. LiteLLM's chatgpt/ provider sends $CHATGPT_DEFAULT_INSTRUCTIONS as the Responses API `instructions` (the
   agent's system prompt goes as a developer message, unchanged). Before: only the first sentence of the system prompt.
   Now: baseline/chatgpt_instructions.txt (copy here; "v2"), which adds: no callable tools are needed; code in the reasoning
   is never run, only code in the visible reply, after the reply ends; one step per reply, 'Thought:' then 'Code:' with a
   ```py block closed by ```<end_code>, in one message, ending the reply there; the output comes back as 'Observation:';
   read the files with code, never guess. Every trace's run_start records the text.
   Why: in 7 of 25 tasks the model (trained to act through native tool calls; the request declares none, and the backend
   doesn't stop at <end_code>) acted as if it could not read the files and guessed. Chosen by replaying the recorded first
   step of these 7 tasks + 2 normal ones (2569, 2553), 3 times each (~/runs/trials/dabstep7-gpt56luna-high-instr/analysis/instruction_test/):
     old instruction: 20/27 replies ran data code, 7 were a bare guess or "Not Applicable"
     v1 (first wording): 20/27, 0 guesses, 7 Thought-only replies that ran on for 2-4 min; 2 code blocks without closing ```
     v2 (this one):      22/27, 0 guesses, 5 Thought-only replies that end after 4-6 s (smolagents answers with a format error)
5. --max-steps 250 (published baseline and all earlier runs: 10), at the user's request: the same step limit as the
   mini-SWE-agent SWE-bench runs (there the 25 tasks used 9-43 steps). With 10 steps, 11 of the 25 tasks ran out of steps
   in ~/runs/trials/dabstep25-gpt56luna-high-instr while still working, and the fallback answer the baseline then asks for was
   a Thought + code step, not an answer (side effect of change 4, which tells the model to always answer in code).
6. --fixed-interpreter (new run.py option; published baseline and all earlier runs: smolagents 1.3.0's interpreter), at the
   user's request. The agent's code now runs in baseline/fixed_interpreter.py: smolagents 1.3.0's interface (what the
   agent calls and is shown: outputs, printed logs cut at 50000, error messages) around smolagents v1.26.0's evaluator
   (vendored unchanged in baseline/smolagents_v1_26_0_executor.py, copies here). Why: 1.3.0's interpreter gets ordinary
   Python wrong, partly silently; e.g. `continue` in a for loop didn't skip the rest of the body, so 1763's fee filter in
   the -instr-250steps run kept all 1000 rules (see that run's analysis/README.md and interpreter_bugs_*.txt).
   Fixed by v1.26: continue; and/or values; generator expressions; f-string format specs; numpy comparisons; final_answer
   inside try/except Exception; chained assignment, defaultdict indexing, **kwargs calls, dict/set comprehensions with
   conditions, closures, del.
   Added in fixed_interpreter.py on top of v1.26: return/break/continue inside try with `except:`/`except Exception:` work
   as in Python (in both versions such handlers caught them, e.g. `try: return float(v) > 5 / except: return False`
   always gave False); 1.3.0's import rule kept (an authorized module authorizes its submodules; v1.26 would refuse
   os.path, numpy.linalg, ...); `x.__name__` allowed (v1.26 blocks all dunder attributes; used in 66 of 848 earlier code
   actions); no 30-s execution timeout (1.3.0 had none); 10M-operation limit as before.
   Checked: snippets vs CPython (all equal except the documented gaps: print sep/end, for/while-else, **kwargs with named
   params, star unpacking, :=; none of them occurs in the 848 code actions of the earlier runs); every recorded code
   action of the 5 earlier runs replayed in the new interpreter and in CPython (same builtins and imports), task by task
   up to the first difference: see analysis/interpreter_validation/. Trace run_start records the interpreter
   (info.agent.interpreter).

(Everything above is the text recorded with the 25-task run; its paths refer to the old disk.)

Added 2026-12-01, the only change to the code since that run:
7. misplaced_jumps.patch (from ~/time-prediction/dabstep-agent, 2026-11-29). A `continue`, `break` or `return` outside any
   loop or function now gives the model an InterpreterError with Python's SyntaxError message. Before, change 6's jump
   exceptions (BaseException) escaped the interpreter and ended the whole task (seen on task 1716: the Thought quoted an
   `if ...: continue` snippet, which smolagents 1.3.0 joins into the code action). Code that ran before behaves the same:
   the 25 recorded tasks replay identically (tests/replay_dabstep.py).
The run script also: checks the data files against the recorded hashes before starting; writes straight into
<run>/output (a symlink in the checkout's runs/ points there); resumes interrupted runs (it leaves out answered tasks,
because the baseline's own check looks for a file it never writes); allows one DABstep collection at a time.
