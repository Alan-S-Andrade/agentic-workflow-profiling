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

## Submit a static KV run

Submit from this directory after setup:

```bash
sbatch -J kv24 --export=ALL,SHARED=$PWD,ARM=static,KV_GIB=24,SWEEP_ID=static-kv24-r1 cell.slurm
```

Use a unique `SWEEP_ID` for each pool size and repeat. `N` defaults to 16
tenants; `JOBS` defaults to twice `N`.
