# Vista Qwen static KV experiment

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
