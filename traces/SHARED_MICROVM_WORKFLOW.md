# Shared microVM replay workflow

The common ext4 boot image contains Python, Docker, and guest replay helpers. It
contains no workload checkout, session data, or saved LLM inference. Each
session's generated `fetch-manifest.json` pins a Git commit and identifies its
task inputs. Its `setup.sh` fetches and starts the required environment after
the VM boots. The host sends recorded inference turns over `/v1/inference`.

From `traces/`, prepare the inputs and build the common image:

```bash
python3 prepare_microvm_environments.py --pull-images
python3 generate_microvm_fetch_setup.py
python3 build_shared_microvm.py
```

The current shared image is
`results-environment-preparation/shared-boot/disk-py312.ext4`. Fetch/setup
plans are under `results-environment-preparation/fetch-setup/<workload>/<trace_id>/`.
The launcher makes a private, sparse writable copy for each session. The guest
manifest omits inference events and tool results.

Start the inference server on this machine in one terminal:

```bash
python3 ../scripts/serve_results_microvm_inference.py results-inference-catalog \
  --host 127.0.0.1 --port 18080
```

Then run the five configured workloads in another terminal:

```bash
./run_all_microvm_sessions.sh
```

This excludes EnterpriseOps-Gym. The launcher writes
`replay-all-microvm-report.json` after each session and removes private guest
disks after collecting the setup log, timings, guest summary, and comparisons.
Set `MICROVM_REPLAY_REPORT`, `MICROVM_REPLAY_RUNS_DIR`,
`MICROVM_REPLAY_TIMEOUT`, `MICROVM_KERNEL`, `MICROVM_INITRAMFS`, or
`MICROVM_SHARED_BOOT` to override defaults. Pass `--session <catalog ID>` to
limit the run. For an isolated test, `test_replay.py --microvm
--local-recorded-inference --shared-boot <image> --session <catalog ID>` starts
its own localhost inference server.

To sample 50 distinct sessions from the 198 configured sessions, with
EnterpriseOps-Gym excluded, run:

```bash
./run_random_microvm_sessions.py
```

The selection, random seed, report, and run logs are saved under `traces/`.
Use `--seed 42` to repeat a selection or `--dry-run` to inspect it without
booting VMs. This launcher starts the same inference server on an available
localhost port and stops it when the run finishes. Pass `--inference-endpoint`
to use an already running server instead.

After the 50-session run, run the other 148 sessions with:

```bash
./run_random_microvm_sessions.py --remaining
```

`--remaining` checks the saved 50-session selection and completion receipts,
then writes separate `replay-remaining-*` files. It checks that setup, the
inference and tool call sequence, and each tool's success or error state work;
it does not require byte identical output. Pass `--exact-output` to require
the stricter comparison.

Setup and completed tool execution do not imply byte identical tool output.
The verifier reports differences caused by runtime state, timestamps, terminal
formatting, or external responses. DABStep and tau2-bench each passed one full
shared-image replay; the other three configured workloads have completed guest
sessions with remaining output differences in their representative tests.

## Inspect tool side CPU across 50 sessions

Run 50 random sessions to completion with guest process tracing. The sample is
balanced across the five configured workloads, with ten sessions from each:

```bash
python3 profile_random_microvm_sessions.py
```

The command starts a local recorded-inference server, boots each session from
the shared image, and saves `tool-side-profile/selection.json`, `README.md`,
`summary.json`, `actions.jsonl`, `tool-family-analysis.json`,
`TOOL_FAMILY_ANALYSIS.md`, and a combined `result.json` containing the
selection, completed sessions, remaining sessions, profile summary, family
analysis, and actions.
Raw process events are under `runs/<workload>/<trace_id>/vm-*/process-events.jsonl`.
The selection file
records the random seed and all 50 session IDs. Use `--seed 42` to repeat a
selection or `--dry-run` to inspect one without starting VMs. Use `--count 5`
for one randomly selected session per workload.

After stopping a run, profile five unrun sessions from each of Harvey Labs,
Tau2 Bench, and Terminal Bench within the saved selection:

```bash
python3 profile_random_microvm_sessions.py --extend-unrun 5 \
  --workload harvey-labs --workload tau2-bench --workload terminal-bench
```

The extension saves its own selection and replay report, appends each completed
session to `tool-side-profile/replay-report.json`, and rebuilds the aggregate
analysis as results arrive. Add `--dry-run` to preview the next sessions.

Each action records the original tool request, shell command text, process
arguments and parent IDs, guest CPU seconds for each process, and a coarse tool
category. The summary groups tool actions and process executables separately.
For pytest calls, verbose test output adds test node IDs and wall durations to
the action record. CPU is measured for the pytest process and its children; it
is not split by individual test function. Python calls extracted from tool code
are classified into file access, search, parsing, data access, subprocess,
network, and other operations. A generated Python file written in one action
is linked to later actions that execute it. These are static syntax observations,
not per-call CPU measurements or proof that each branch ran. Source modified
after its original write is marked `possibly_modified`. Rebuild these summary
categories from saved run artifacts with `--summarize-existing --output-dir
<previous-output-dir>`, without rebooting the VMs. Aggregated CPU and category
totals include only sessions with valid process profiles; the summary lists the
status of every selected session. Environment setup CPU is outside the tracing
window, as are processes continuing after a terminal action returns. Use
`--session WORKLOAD=SESSION` to pin a session into its workload's sample and
`--inference-endpoint` to use an external server.
