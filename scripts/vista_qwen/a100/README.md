# Local A100 launchers

These are local counterparts to `slurm/simple_mini_swe.slurm`,
`serve_smoke.slurm`, `sweep.slurm`, and `sweep_dev.slurm`. They use Docker with
the NVIDIA Container Toolkit for vLLM and Cloud Hypervisor microVMs for the
SWE-bench tenants. They write new result directories under `runs/`.

## Assets required

- An x86_64 host with an A100, a working `nvidia-smi`, Docker GPU support, and
  readable/writable `/dev/kvm`. The container cannot supply KVM to the host.
- Host Python environment at `env/venv` with the packages listed in
  `chameleon/setup_node.sh` (or set `PYTHON`).
- The original BF16 Qwen3.8-27B checkpoint at `models/Qwen3.8-27B` (or set
  `MODEL_DIR`). The FP8 checkpoint used on GH200 is not the default here.
- An **x86_64** Cloud Hypervisor binary and guest `bzImage`. Set
  `CLOUD_HYPERVISOR_BIN` and `MICROVM_KERNEL` if they are outside `vm/bin` and
  `vm/kernel`. The ARM64 binaries/kernel from `setup_assets.sh` are unsuitable.
- x86_64 SWE-bench guest images. `bash a100/build_images.sh` rebuilds the IDs
  in `configs/instances_ok.txt` from the corresponding x86_64 Docker images.
  Set `IMAGE_PREFIX` if your image registry uses a different prefix. Existing
  ARM64 `.ext4` files must be moved aside before rebuilding; use a separate
  `IMAGES_DIR` to keep both architectures. The builder writes `.ext4.arch`
  markers. Set `TRUST_EXISTING_IMAGES=1` only for externally staged x86_64 images.

The existing `configs/instances.jsonl` supplies the instance metadata. If
you change the ID list, refresh that file from the pinned SWE-bench Verified
revision shown in `chameleon/build_images.sh`.

## Run

```bash
bash a100/probe.sh
N=4 JOBS=8 bash a100/simple.sh
bash a100/smoke.sh
NS='1 2 4 8' bash a100/sweep.sh
N=4 JOBS=8 SWEEP_ID=trial1 bash a100/sweep_dev.sh
```

The scripts stop only their own Docker server when they exit. They leave
results and guest images in place. Defaults are one GPU (`GPU_ID=0`), BF16 KV,
and eight maximum concurrent sequences. The model context and response budget
default to 8K/4K on 40 GB cards and 32K/16K on 80 GB cards.
On an A100 40 GB they request 24 GiB of CPU weight offload by default; on an
80 GB card they request none. Override `CPU_OFFLOAD_GB`, `MAX_MODEL_LEN`,
`MAX_NUM_SEQS`, `GPU_UTIL`, `KV_DTYPE`, `KV_CACHE_BYTES`, `VM_MEM_NODE`,
`VM_CPUSET`, `VM_MEM_MB`, `IMAGES_DIR`, and `VLLM_IMAGE` as needed. Set
`MAX_OUTPUT_TOKENS` below `MAX_MODEL_LEN`.

The GH200 capacity cell's `hbm` guest tier migrates VM pages into GPU HBM
through a host-visible NUMA node. A discrete A100 has no equivalent node,
so `slurm/capacity.slurm` and its `hbm` tier are not represented by these
local scripts. The GH200 page-cache eviction helpers are likewise inapplicable.
