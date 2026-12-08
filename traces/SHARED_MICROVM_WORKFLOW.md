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

Setup and completed tool execution do not imply byte identical tool output.
The verifier reports differences caused by runtime state, timestamps, terminal
formatting, or external responses. DABStep and tau2-bench each passed one full
shared-image replay; the other three configured workloads have completed guest
sessions with remaining output differences in their representative tests.
