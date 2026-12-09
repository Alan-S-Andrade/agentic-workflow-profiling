# Vista Qwen static KV experiment

For a standalone x86_64 A100 host, use the local scripts in [a100/README.md](a100/README.md).

This directory contains the Vista job scripts, SWE-bench runner, configs,
microVM support, and result analysis copied from `../../ncar_run/sdebench-mt`.

## Bootstrap assets

Run `./setup_assets.sh` on a GH200 host. It installs the pinned Python packages,
downloads the FP8 model and linked 50-example mini dataset, fetches and verifies
Cloud Hypervisor and its guest kernel, pulls the pinned vLLM SIF, builds the 19
arm64 instance images listed in `configs/instances_ok.txt`, and runs gold-patch
checks. The linked dataset-construction repo is checked out at a pinned commit.
Its 50-example catalog is stored separately under `data/`; the current benchmark
driver continues to use the 19 locally gold-validated IDs.

The setup fetches public/runtime artifacts described by `ghconfig.md`. The
custom `memtier_kvpool` plugin is not in the linked dataset repo. Provide its
checkout with `E3_VLLM_PATCH_SOURCE=/path/or/git/url` or stage it at
`e3_vllm_patch/` before running the vLLM job. Static mode does not require the
elastic broker, hog allocator (`HOG_GIB=0`), or LMCache (`LMCACHE=0`).

## Simple vLLM plus microVM run (no KV pool plugin)

After the assets are staged, submit `slurm/simple_mini_swe.slurm` from this
directory. This starts ordinary vLLM on the H100 with its KV cache in HBM,
then runs mini-SWE tenants in microVMs whose memory is bound to Grace NUMA
node 0. It does not use `memtier_kvpool` or CPU KV offload.

```bash
cd /path/to/agentic-workflow-profiling/scripts/vista_qwen
sbatch --export=ALL,N=4,JOBS=8 slurm/simple_mini_swe.slurm
```

`N` is the number of concurrent tenants; `JOBS` is the total number of task
runs (defaults to `2*N`). Defaults use 4 tenants, FP8 Qwen3.8-27B, a 32K
context, and the 19 locally gold-validated SWE-bench Verified instances.
Override `MODEL_DIR`, `MODEL`, `SIF`, or the vLLM sizing variables through
`--export` when your staged asset paths differ. The custom plugin is optional
for this run; `setup_assets.sh` will build the standard assets without it.

## Submit a static KV run

Submit from this directory after setup:

```bash
sbatch -J kv24 --export=ALL,SHARED=$PWD,ARM=static,KV_GIB=24,SWEEP_ID=static-kv24-r1 cell.slurm
```

Use a unique `SWEEP_ID` for each pool size and repeat. `N` defaults to 16
tenants; `JOBS` defaults to twice `N`.

## GH200 capacity and pass-rate experiment

Submit through the login-node wrapper to catch missing or invalid arguments
before queuing a job:

```bash
bash slurm/submit_capacity.sh runs/grace-4-r1 4 24 bf16
```

Use a fresh output directory for each attempt. This baseline requires the BF16
checkpoint described below. All launchers accept `VISTA_QWEN_ROOT` when the
submission directory is not `vista_qwen`; otherwise they use `SLURM_SUBMIT_DIR`.
Startup failures are printed in the job's `.out` file, including module failures.

`slurm/capacity.slurm` runs one configuration on one Vista GH200. Each cell
starts a fresh vLLM server. Use the same inputs and workload controls throughout
the experiment. Run from this directory or set `VISTA_QWEN_ROOT`.

Stage the existing runtime assets and the original **BF16 Qwen3.8-27B**
checkpoint from `ghconfig.md`. The default asset setup fetches FP8 weights.
If the pinned BF16 checkpoint is already on WORK, point
`BASELINE_CHECKPOINT` there. Use the following command to stage it after preparing
the Python environment.

```bash
env/venv/bin/hf download Qwen/Qwen3.8-27B \
  --revision 1d4bf0f2ff6012fd82039f2fa52739d0dd7c60c0 \
  --local-dir models/Qwen3.8-27B
```

### Run order

The cell arguments are `OUT N KV_GIB WEIGHT [KV_DTYPE] [TIER]`. `OUT` must be a
new directory. `auto` uses BF16 KV with this server's BF16 model dtype.
`grace` keeps guests on LPDDR. `hbm` enables experimental idle demotion.

1. **Find the Grace baseline.** Start below the expected limit, then straddle it
   with smaller steps. Choose the largest tested N that sustains full occupancy
   with inference and meets the memory reserves. Test the next higher N to
   establish a bracket. Use `24` GiB as the reference pool, or choose the
   largest BF16 pool that starts with your reserved headroom and freeze that
   byte budget for the baseline ladder. The report records the measured HBM
   use for full occupancy and separately during inference at full occupancy.
   The pass-rate denominator at the chosen N is the frozen cohort.
2. **Sweep KV at that N with BF16 weights and Grace guests.** Try smaller
   physical pools, for example 18, 12 and 8 GiB. An optional FP8 KV arm tests
   cache precision explicitly. Keep context length, batching limit, prompt
   template, and sampling settings fixed. vLLM sizes the pool using
   `--kv-cache-memory-bytes`. Prefix reuse, preemption and live KV occupancy
   are diagnostic metrics alongside measured physical release.
3. **Sweep weights at the same N.** Use a particular KV cell as the control.
   `fp8` defaults to online quantization of the BF16 checkpoint. AWQ and GPTQ
   use `CHECKPOINT` pointing at a compatible artifact derived from the same
   original weights. Keep the KV byte budget, dtype and effective token
   capacity fixed. Every quality comparison still uses the original BF16
   baseline. Tokenizer and generation defaults come from that checkpoint in
   every cell. Use the matching Grace cell to measure the HBM saved by weights
   and KV before migration consumes any of it.
4. **Test additional resident agents.** Run the selected serving configuration
   with `hbm` at the baseline N and at higher N. A reversible preflight
   checks migration permissions, actual page movement, and a volatile guest
   canary before starting the cohort. `PREFLIGHT_ONLY=1` runs only startup
   and that check. Each later turn draws a reproducible uniform 180–300 s
   pause. The VMM pauses before demotion, the host moves its resident guest
   pages while retaining at least 4 GiB of available HBM by default, and
   restore completes before resume and a guest ping. If there is insufficient
   HBM headroom, that turn stays on Grace. Movement is subject to the Vista
   kernel, KVM, page mobility, and the job's NUMA permissions. A failed
   preflight stops the cell. The report includes observed additional
   concurrency separately from the number validated under the quality limit.

Example submissions, with `N0`, `N1`, and the selected pool filled in from the
earlier phases. Run cells sequentially if only one allocation may be active
at a time.

```bash
sbatch --wait slurm/capacity.slurm runs/grace-64 64 24 bf16
sbatch --wait slurm/capacity.slurm runs/grace-96 96 24 bf16
# After measuring the baseline ladder, set N0 to the qualified baseline N.
sbatch --wait slurm/capacity.slurm "runs/kv12-$N0" "$N0" 12 bf16
sbatch --wait slurm/capacity.slurm "runs/w8-kv12-$N0" "$N0" 12 fp8
sbatch --wait --export=ALL,PREFLIGHT_ONLY=1 slurm/capacity.slurm runs/tier-probe 1 12 fp8 auto hbm
sbatch --wait slurm/capacity.slurm "runs/tier-$N1" "$N1" 12 fp8 auto hbm
```

The report commands below cover the baseline ladder, the serving changes,
and the observed capacity gain.

```bash
python3 -m sdebench_mt.capacity_report runs/grace-64 runs/grace-96
# Set M to the full number of prespecified quality comparisons.
python3 -m sdebench_mt.capacity_report "runs/grace-$N0" "runs/kv12-$N0" \
  --phase kv --comparisons "$M"
python3 -m sdebench_mt.capacity_report "runs/grace-$N0" "runs/w8-kv12-$N0" \
  --phase weights --control "runs/kv12-$N0" --comparisons "$M"
python3 -m sdebench_mt.capacity_report "runs/grace-$N0" "runs/tier-$N1" \
  --phase capacity --control "runs/w8-kv12-$N0" --comparisons "$M"
```

### Measurement and interpretation

- Default files cover the same 19 gold-validated instances in every cell.
  Set `IDS`, `INSTANCES`, and `SOURCE_IMAGES` to stage a larger frozen,
  gold-checked cohort. When N exceeds the number of unique instances,
  additional copies generate load and only the first occurrence of each
  instance contributes to the paired comparison. Each paired instance uses
  the same seed and inter-turn delay sequence by turn. Generation can still
  vary with batching.
- The result counts any observed model, tool, grading, or session timeout as
  a failure, including a run with a useful partial patch. The common 9-hour
  session deadline includes intentional idle time. A cell with missing
  results, such as after a Slurm kill, has incomplete evidence. Use enough
  walltime for all waves if N is below cohort size. Keep `JOBS` and
  `SESSION_TIMEOUT_S` fixed across matched comparisons.
- The report estimates baseline minus candidate pass rate in percentage
  points. It uses paired loss and gain counts with exact binomial bounds
  combined by Bonferroni, including across the declared comparisons.
  An upper bound at or below 2 points qualifies. A lower bound above 2
  points exceeds the limit. An interval that straddles 2 points is
  inconclusive. With zero discordant pairs, a single comparison's upper
  bound is 20.6 points for 19 instances and 8.4 for 50. It takes 217 unique
  instances with zero discordance to reach 2 points under this method.
  This nominal interval treats instance pairs as independent and is
  conditional on the workload and experimental run design.
- `samples.jsonl` records framebuffer usage via NVIDIA's driver, Linux
  HBM and LPDDR node counters, and actual per-VM guest RAM residency from
  the named RAM regions in `numa_maps`. The two HBM views may account for
  some of the same physical pages, so interpret them separately. The
  server snapshots show the change from before startup through teardown,
  and the report compares measured memory at matched serving load. Avoid
  inferring usable guest capacity from reserved vLLM tokens or configured
  guest RAM.
- The default capacity check requires 60 continuous seconds with all target
  guests resident, valid paired memory and engine telemetry on at least
  95% of live-VM samples, samples with inference at full occupancy, and
  Grace headroom above its 10% reclaimable reserve at full load. Tiered
  cells also enforce the configured HBM reserve at full occupancy and
  must observe demotion and restore during the workload. The events record
  each NUMA move and wake latency from the end of think time to guest
  readiness, including restore and any wait for Grace headroom.
- `STAGE_IMAGES=0` reads guest images directly from `SOURCE_IMAGES` when
  the cohort exceeds node-local disk capacity. Keep the staging policy
  consistent across compared cells. The guest's default 4 GiB addressable
  memory matches the gold-validated environment. The experiment derives
  capacity from residency and measured load on Vista.
