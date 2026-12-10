# Autonomous SWE-bench microVM replay

Each session is a Cloud Hypervisor VM with two disks:

1. The read-only offline base disk contains the guest init process and
   `local-replay.py`.
2. The private writable disk is an exported official SWE-bench instance image
   with `/replay/manifest.json` installed.

At boot, guest init runs `local-replay.py`. It sleeps for every saved model
inference span from the assigned `/yig` trajectory and executes that turn's
saved Bash commands inside `chroot /rw`. It writes tool records and a summary
to the private disk, synchronizes, and powers off.

The host creates the disk, starts the VM, samples the VMM cgroup, and reads the
completed summary after shutdown. It has no vsock device, guest listener, or
post-boot command path.

Each VM sees every CPU in the configured Node-0 CPU set and has no `cpu.max`
quota. The host scheduler allocates CPU time to runnable guest threads, so a
session can use more CPUs as its tools create parallel work and gives those
cycles back when idle. This is shared, overcommitted CPU capacity rather than
a fixed per-VM vCPU entitlement.

Memory is also demand-backed. By default a VM sees all Node-0 RAM as its
guest-memory ceiling and has no `memory.max` cgroup limit. This does not
reserve all of that RAM: its actual resident memory grows as its tools, test
processes, caches, and page tables touch memory. Admission stops globally at
the Node-0 memory or CPU threshold, which lets the experiment measure each
session's natural resource demand rather than a fixed VM quota.

Rebuild the base disk after changing guest files:

```bash
sudo install -m 0755 microvm_assets/local_replay.py microvm-assets/rootfs-tree/usr/local/bin/local-replay.py
sudo install -m 0755 microvm_assets/init microvm-assets/rootfs-tree/sbin/init
sudo mkfs.ext4 -F -q -d microvm-assets/rootfs-tree microvm-assets/replay-rootfs.img
```

Create a plan for all available distinct trajectories:

```bash
python3 run_yig_microvm_replay.py --output traces/yig-swebench-verified-microvm
```

Run a small staging batch:

```bash
python3 run_yig_microvm_replay.py \
  --output traces/yig-swebench-stage \
  --sessions 10 --run
```

## Remote-inference scale variant

`swebench_microvm_scale_experiment.py` uses the same official SWE-bench OCI
images but does not package `/yig` trajectories or replay manifests into the
VMs. The guest gets a private NATed network interface and requests turns from
the remote trace-backed inference service. The default endpoint is
`http://130.127.133.251:8080/v1/inference`; override it with
`--inference-endpoint` or `MICROVM_INFERENCE_ENDPOINT`.

The service exposes `GET /v1/instances`, returning either a JSON list of
instance IDs or `{ "instances": [...] }`, and accepts turn requests such as:

```json
{"instance_id":"...","session_id":"...","turn":1}
```

It returns the exact turn's Bash commands and a completion flag:

```json
{"turn":1,"commands":["..."],"done":false,"inference_seconds":0.0}
```

The guest records actual request latency; it does not sleep on
`inference_seconds`. The host therefore measures remote inference as a real
networked dependency rather than simulating a saved model delay.

Start the threaded trace server on the inference node from the repository root.
The default trace root is `./yig`; the listener binds to all interfaces on port
8080 so the client host can reach it:

```bash
python3 swebench_microvm_scale_experiment.py \
  --serve \
  --serve-host 0.0.0.0 \
  --serve-port 8080
```

Allow inbound TCP port 8080 from the client host in the inference node's
firewall or cloud network policy. From the client host, check
`http://130.127.133.251:8080/healthz`; it should return `{"ok": true,
"instances": 100}` for the checked-in corpus.

Then start the microVM client host. The client selects a different instance ID
for every VM in a stage and keeps that assignment for the VM's full trace:

```bash
python3 swebench_microvm_scale_experiment.py \
  --output traces/remote-swebench-scale \
  --inference-endpoint http://130.127.133.251:8080/v1/inference \
  --run
```

Nginx may reverse-proxy `/v1/instances`, `/v1/inference`, and `/healthz` to the
threaded Python origin, but it is not required for concurrency or session
pinning. A stage uses each trace at most once until the trace pool is
exhausted; higher concurrency uses seeded repeats from that pool.

## Building replay disks from results

From the repository root, run:

```bash
python3 scripts/build_results_microvm_replay.py
python3 scripts/build_results_microvm_replay.py --fixtures /path/to/fixtures.json \
  --output traces/results-replay-disks --build
```

Use a fresh output directory for each run. The inventory lists every session
with its source-relative manifest and build status. All source logs, timings,
and plots remain in place. The build command exits unsuccessfully if any
session lacks a fixture or its disk fails to build.
Use `--session SESSION_ID` to build a single session from the inventory and
`--sudo-docker` when the Docker socket requires sudo.

The fixture file maps exact session IDs from `inventory.json` to local OCI
images and their replay configuration. For example:

```json
{
  "tau2-bench/luna-6-high/runs/26/tools.jsonl": {
    "image": "local/tau2-run-26:seeded",
    "workdir": "/srv/tau2",
    "python": "/usr/bin/python3",
    "adapter": ["/srv/tau2/replay-tool-adapter"]
  }
}
```

Each image must contain its runtime, files, database seed, and local services.
The builder exports the image filesystem and carries its OCI environment into
the guest. A fixture may override variables using its `env` mapping. Docker
export omits volume contents, and guest startup uses the replay init in place
of the OCI entrypoint. Bake volume contents into the image filesystem and
have the adapter start, wait for, and stop any required services. Use absolute
paths in the fixture config. The default working directory is `/`. Include
`/bin/sh`, mount utilities, and Python 3. Use a guest kernel with SysRq
power-off support. Images with local
network services also need `ip` to bring up loopback. The builder uses local
Docker images, sudo, and `mkfs.ext4`.

The guest starts one adapter per session and writes one tool event per line to
its stdin. Each event has `step`, `name`, and `arguments`. The adapter replies
with one JSON object per line and flushes stdout. Send diagnostic logs to
stderr. Each reply must contain `cpu_seconds` measured for the live tool
execution, including any workers or services that executed the action. The
adapter may also report the return code and tool output. It must preserve
tool state across requests and shut down on stdin EOF. Handle expected tool
errors as tool results and exit unsuccessfully for replay infrastructure
failures. For Terminal-Bench, keep one terminal alive for the whole session
and pass through both `keystrokes` and `min_wait_seconds`.

For mini-SWE-agent sessions without apparent network calls, the builder
defaults to the associated SWE-bench image and executes Bash in `/testbed`.
For sessions with network calls, supply a prepared image with offline
fixtures and a tool adapter to route calls to those fixtures. For the other
workloads, supply the corresponding stateful adapters in the runtime images.
Missing fixture entries are reported as `needs-fixture`.

Use the Cloud Hypervisor binary, kernel, and initramfs configured by
`setup_microvm_scale_client.sh`. Set `RESULTS_INFERENCE_ENDPOINT` to the
standalone results server before starting a client:

```bash
source scripts/cloud-hypervisor.env
export RESULTS_INFERENCE_ENDPOINT=http://INFERENCE_HOST_IPV4:8080/v1/inference
python3 scripts/run_results_microvm_replay.py /path/to/built/disk.ext4 \
  --output traces/results-replay-run
```

The runner boots a fresh writable copy of the disk as the guest root. It
collects `timings.jsonl` and `summary.json` from the disk after shutdown and
keeps the serial and VMM logs in the output directory. Build disks with
`busybox-static` from the scale client setup. Disks built before network
inference need to be rebuilt.

Disk catalogs can contain either `disk.ext4` or `disk.ext4.zst` beside each
manifest. The client uses `zstd` to expand compressed disks into private
sparse writable copies before boot.

The disk contains the runtime, starting state, and a session identifier.
The inference server's catalog holds the recordings and tool actions.
Each guest inference event sends a POST to `/v1/inference`. The server
waits the recorded duration and returns the recorded response when
available, along with the tool actions that followed it. The guest
executes those actions and records HTTP round-trip elapsed time separately
from the recorded inference duration. Repeated source step numbers,
simulated user turns, and evaluation calls retain their original ordering.

### Inference server

Create a data-only catalog with
`python3 scripts/build_results_microvm_replay.py --output traces/results-inference-catalog`.
Copy that directory and `scripts/serve_results_microvm_inference.py` to the
inference host, then run on that host:

```bash
python3 scripts/serve_results_microvm_inference.py traces/results-inference-catalog \
  --host INFERENCE_HOST_IPV4 --port 8080
```

The server serves the six workloads concurrently. Repeat `--workload NAME`
to limit which workloads it serves. The client uses the server URL from
`RESULTS_INFERENCE_ENDPOINT` or `--inference-endpoint`, boots the guests,
and relays requests from private TAP interfaces. Client TAP setup requires
sudo and uses a temporary per-guest rule when firewalld is active.

## Docker container comparison

From the repository root, generate a data-only catalog for one workload and
check which sessions have an OCI runtime. The catalog keeps the existing
trace IDs, recorded inference delays and responses, and tool actions.

```bash
python3 scripts/build_results_microvm_replay.py --workload mini-swe-agent \
  --output traces/container-mini-catalog
python3 scripts/run_results_container_replay.py \
  --catalog traces/container-mini-catalog --workload mini-swe-agent \
  --output traces/container-mini-run --dry-run
```

Each selected session needs its prepared OCI image in the local Docker daemon.
The mini-SWE-agent catalog supplies the recorded image and working directory
when the tool calls can be replayed by Bash. Supply a stateful adapter and
the seeded runtime for other sessions using `--fixtures`. Use the same
session-ID keys and `image`, `workdir`, `python`, `adapter` and `env`
fields as the disk builder. The Docker runner also accepts a `files` mapping
from absolute paths inside the container to local read-only inputs. Relative
source paths resolve from the fixture file's directory. For a tau2 simulator
image built with `traces/Dockerfile.tau2-replay` and the matching source and
database, generate verified fixtures with:

```bash
python3 scripts/prepare_tau2_replay_disks.py --container-fixtures \
  --image results-replay/tau2:all --source traces/container-tau2-catalog \
  --output traces/container-tau2-fixtures
```

Give the Docker runner `--fixtures traces/container-tau2-fixtures/fixtures.json`
for that catalog. The preparer writes `container-validation.json` with any simulator
response differences. Workloads using Compose or VM startup scripts need a
prepared container runtime that starts the corresponding services for the
session.

Run the sampler on the Docker host with access to the local daemon and all
container processes' `/proc/<pid>/smaps` files. The following command assumes
those permissions are available through sudo:

```bash
sudo python3 scripts/run_results_container_replay.py \
  --catalog traces/container-mini-catalog --workload mini-swe-agent \
  --fixtures /path/to/fixtures.json --output traces/container-mini-run
```

The runner launches every selected session once in seeded order, with the
same 4–6 second launch gaps and 3–5 minute follow-up user waits as the microVM
experiment. It runs until the sessions finish. Use `--concurrency` to cap the
live batch, repeated `--session` flags for a subset, `--timeout` for a
per-session cutoff, or `--no-user-wait` to skip synthetic user waits.
Each container uses its existing OCI layers and a fresh writable overlay.
By default, the runner serves the selected traces on the gateway of a private
Docker bridge. Pass `--inference-endpoint` to use the existing remote service.

`memory.jsonl` contains one record per sampling pass with individual containers
and simultaneous totals. The sampler follows each container's cgroup v2
processes and descends into child cgroups. It records:

- Process RSS, PSS, anonymous resident bytes, and the kernel's shared and
  private clean and dirty bytes.
- Counts of virtual memory areas (VMAs), inode-backed and inode-zero VMAs,
  shared-mode (`MAP_SHARED`) VMAs, and VMAs with resident anonymous or
  shared pages. A private mapping can contain pages shared by multiple
  processes. An inode-backed VMA can contain anonymous copy-on-write pages.
- Cgroup memory charge, anonymous memory, file memory, and shared memory.
  The cgroup file value includes shared memory and may include unmapped
  page cache.

Summed RSS can count shared pages multiple times. PSS apportions each page
across its mappers. The batch `summary.json` reports per-session peaks and
highest simultaneous sums from readable samples. Each session directory
retains its replay timings, summary, and container log.

### Full-cohort physical page sharing

Use `--flood` to stage every selected container before a common release.
Each container starts its trace at release, bypassing the staggered launch
schedule. Follow-up user waits stay enabled unless `--no-user-wait` is set.
Run each workload separately and omit `--session` to select the whole workload:

```bash
sudo /usr/bin/python3 scripts/run_results_container_replay.py \
  --catalog traces/results-inference-catalog --workload tau2-bench \
  --fixtures traces/container-tau2-fixtures/fixtures.json \
  --output traces/tau2-physical-sharing --flood --page-sharing-seconds 15
```

Physical frame sampling needs NumPy in the host sampler's Python and host
`CAP_SYS_ADMIN` to read the physical frame numbers in `/proc/PID/pagemap`.
Each PFN is deduplicated within its container, then counted as shared when
the same PFN appears in at least two replay containers. `physical_pages` in
`memory.jsonl` gives the unique mapped frames and the cross-container shared
subset. Linux pagemap groups file-backed pages and shared anonymous mappings
such as shmem under the same bit. The output includes this class, frames
observed with the bit clear, and frames observed with both classes.
Multiply the counts by `page_size_bytes` in the summary to obtain bytes.
[Linux pagemap documentation](https://www.kernel.org/doc/html/latest/admin-guide/mm/pagemap.html)

Compare samples with the same number of containers. `peak_page_sample_containers`
reports the largest cohort covered by a complete scan, and a flood run with
physical sampling exits unsuccessfully if it never captures a complete scan
of the full cohort. Each scan walks running processes sequentially. Pages may
change or migrate during the scan, and its `scan_seconds` records the duration.
These counts cover present mapped pages in resident VMAs. Unmapped page cache
and swapped-out pages are outside the count.

Add `--page-attribution` to retain a mapping breakdown with each complete
physical sample in `memory.jsonl`. Each row gives the file path or anonymous
mapping label, the virtual mapping mode, the pagemap class, and distinct
physical frame counts for that mapping. The row distinguishes frames
shared anywhere in the cohort from those shared by at least two containers
under the same path, mode, and class. A frame may appear in multiple rows if
it has different mapping names or modes. Use the cohort totals for unique
physical pages. `single_container_pages` means the frame was seen in
exactly one sampled container. Linux's per-process `Private_Clean` and
`Private_Dirty` count a different property, and `MAP_PRIVATE` describes the
virtual mapping mode. For example, several private mappings of a library can
point to the same physical frames. Raw PFNs are kept only during the scan.
The breakdown also reports how many cohort-shared frames have the kernel's
anonymous, swap-backed, KSM or zero-page flags. Flags can overlap and are
read at the end of the scan.

This lists the top shared mappings from the last complete 50-container
attribution sample:

```bash
jq -c 'select((.containers | length) == 50 and .page_attribution != null)
  | .page_attribution[:10]' traces/tau2-physical-sharing/memory.jsonl | tail -n 1 | jq .
```

The workload's `summary.json` includes full-cohort sample counts and the
peak RSS sample under `full_cohort`. If physical sampling is enabled, it
also includes the peak RSS sample with a complete PFN scan, the peak
cross-container sharing sample, and the last complete PFN sample. Each
of those snapshots keeps its own process statistics, physical frame counts
and bytes, and mapping origins when attribution is enabled. The peak RSS
sample with a PFN scan may occur at a different time from the overall peak
RSS sample.

To run all six workloads sequentially with page attribution enabled,
start the batch from the repository root with a fresh output directory:

```bash
sudo /usr/bin/python3 -B scripts/run_results_container_flood.py --output traces/container-flood-all
```

The batch reads the catalog from `traces/results-inference-catalog` and
looks for fixtures in
`traces/container-fixtures/<workload>.json` or
`traces/container-fixtures/<workload>/fixtures.json`. It also recognizes
the prepared tau2 fixtures at `traces/container-tau2-fixtures/fixtures.json`.
See `batch-summary.json` for workload status and each workload directory
for its detailed report. A failed workload is recorded and the next one
starts after the runner exits. The command returns a failure status if any
workload failed.

Pass `--exclude-workload EnterpriseOps-Gym` to leave out the EnterpriseOps
cohort. Prepared fixture directories can be updated independently:

- DABstep uses `Dockerfile.dabstep-replay` and
  `prepare_dabstep_container_replay.py`. The preparer checks the task context
  hashes and replays every interpreter action. The validation report records
  tool output drift separately from changes to tool success or error states.
- Harvey Labs uses the upstream sandbox image and source checkout with
  `prepare_harvey_container_replay.py --smoke-test`. The probe checks the
  first tool action in each session. The native adapter runs the harness and
  shell commands inside the session container.
- `prepare_terminal_container_replay.py --task TASK` builds a selected
  recorded Terminal-Bench environment and checks that its PTY retains
  shell state. For a Compose task, its fixture starts the services on a
  private network for that session. The sampler counts the replay shell and
  service cgroups together, and deduplicates physical frames within the
  whole session before measuring sharing between sessions.

To run the three prepared cohorts with a cold cache before each workload:

```bash
sudo /usr/bin/python3 -B scripts/run_results_container_flood.py \
  --workload DABstep --workload harvey-labs --workload tau2-bench \
  --cold-start --output traces/container-flood-ready-cold
```

Each workload gets a fresh host scratch directory under `/tmp`. The batch
removes it after the runner exits and the runner removes the session
containers and their writable layers. Before each workload, the batch runs
`sync` and asks Linux to drop clean page cache, including cached pages for
`/tmp` files, and reclaimable inode and directory-entry caches. It records
host memory before and after each reset in `batch-summary.json`. A failed
run or reset stops the cold-start batch. This affects caches for the entire
host. Existing host files, live process memory, and tmpfs contents remain
in place.
[Linux drop_caches documentation](https://docs.kernel.org/admin-guide/sysctl/vm.html#drop-caches)

To run mini-SWE-agent, Terminal-Bench, and EnterpriseOps-Gym sequentially
with the same cold-start settings and detailed page reports:

```bash
sudo ./scripts/run_remaining_container_flood.sh --output traces/container-flood-remaining-cold
```

The launcher checks every selected session and local image before clearing
caches. Use `--check-only` to print missing inputs without starting a run.
`prepare_remaining_container_inputs.py` writes the exact SWE-bench image
list, the traces that need offline HTTP fixtures, and EnterpriseOps service
routes. EnterpriseOps seed candidates are evidence for matching work.
To generate EnterpriseOps fixtures, pass `--verified-enterprise-mapping`
with a JSON mapping from catalog session ID to the session's services.
Each service entry needs the original `seed_database_file` in the archive
and its recorded `context` mapping, which can be empty when the original
session had no context headers. The fixture uses one private seeded service
container per recorded service.

### Client frequency policy

On the client, install the persistent CPUFreq policy. It pins both limits
at 2.4 GHz on node 0 and 1.6 GHz on node 1.
The systemd timer applies it at boot and checks it every 30 seconds.
These are CPUFreq requests. On the Xeon E5-2670 v3 client, a short pinned
load measured about 2.6 GHz on node 0 and 1.6 GHz on node 1. The processor can
choose a higher turbo frequency after the driver requests a turbo P-state.
[Linux kernel documentation](https://docs.kernel.org/6.8/admin-guide/pm/intel_pstate.html#turbo-p-states-support)

```bash
sudo install -m 0755 scripts/numa_cpu_frequency_policy.py /usr/local/sbin/results-numa-frequency
sudo install -m 0644 scripts/systemd/results-numa-frequency.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now results-numa-frequency.timer
sudo systemctl start results-numa-frequency.service
python3 scripts/numa_cpu_frequency_policy.py --check --node0-mhz 2400 --node1-mhz 1600
```

## One-hour experiments

Every experiment guest starts with 2 GiB of configured RAM and a 2 GiB
admission reservation, regardless of workload. Cloud Hypervisor backs guest
RAM as pages are touched. Pass `--catalog` multiple times if the disks were
built into separate catalogs.

```bash
python3 scripts/results_microvm_experiment.py run \
  --catalog traces/results-replay-disks \
  --workload DABstep --output traces/dabstep-hour --seed 42
```

The run admits distinct sessions from the chosen workload, in randomized
order, with independent 4–6 second gaps. Admission accounts for host RAM in
use and the portion of active-session reservations that is still outstanding.
The guard is 90% of the configured 186 GiB budget across both NUMA nodes.
At the guard, new admissions pause. If system usage itself crosses the
guard, the newest active session is stopped. Admission resumes when there
is room for another distinct session. Once the catalog is exhausted, no
session is repeated.

Guests wait a seeded, independently sampled 3–5 minutes before each
follow-up agent inference, after the previous agent turn's tools. The initial
agent turn has no synthetic user wait. The session timing log records the
sampled waits, and HTTP elapsed time excludes them. The experiment clock
starts when admission opens, runs for one hour by default, and stops active
guests at the cutoff. The admission log marks cutoffs, and runner output
keeps any guest timings that were written to disk. Rebuild disks using the
current guest driver to enable profiling and user pacing.

## Two-tier NUMA pressure baseline

`swebench_microvm_scale_experiment.py --remote-node 1` exposes the
temporary two-frequency setup and restores previous limits at exit. The
results pressure experiment uses 2,400 MHz on node 0 and 1,600 MHz on node 1.
Install the persistent client policy above to enforce those limits across
reboots.

```bash
python3 scripts/numa_cpu_frequency_policy.py --check --node0-mhz 2400 --node1-mhz 1600
```

Set `RESULTS_INFERENCE_ENDPOINT` to the server for the matching trace catalog
and configure the guest kernel and initramfs. Put the output on scratch storage
with room for the private writable copies of the replay disks. On the roughly
504 GiB client, the three catalogs below contain 49–50 distinct sessions per
workload. Use 10 GiB per guest with `--prefault` so a single workload can
approach both memory guards. Actual pressure depends on how many guests overlap.

```bash
python3 scripts/results_numa_pressure_experiment.py \
  --catalog traces/results-replay-disks-fetched-dabstep \
  --catalog traces/results-replay-disks-fetched-mini \
  --catalog traces/results-replay-disks-fetched-tau2 \
  --memory-mib 10240 --prefault --seed 42 --resident-impact --cold-start \
  --output /path/to/scratch/results-numa-pressure
```

The workloads run sequentially, with guest cleanup between them. Each gets
its full window even when its catalog runs out early.

| Workload | Window |
|---|---:|
| DABstep, EnterpriseOps-Gym | 60 min |
| mini-SWE-agent, tau2-bench | 90 min |
| harvey-labs, terminal-bench | 120 min |

Repeat `--workload` to select workloads and their order. Use `--duration-seconds`
to override the window for a smoke run. The baseline shuffles each
workload's distinct sessions with a fixed seed, launches them at 4–6 second
intervals when admission allows, and injects 3–5 minute waits before follow-up
agent turns. It fills node 0 first, then uses node 1 as
admission room runs out. CPU affinity and VMM memory binding use the same
node for each guest throughout that guest's lifetime. CPUFreq limits are
verified at startup and during the run. `--prefault` populates guest RAM at
startup to generate controlled pressure. Omit it to measure the pressure
generated by the traces' demand-backed working sets.

The 90% default guard applies to each node and to the host. Node usage
estimates subtract free pages and clean file cache, and the host guard uses
`MemAvailable`. Each workload directory contains `admission.jsonl`, which
records sampled memory, guest VMM PSS, admissions, and cutoffs. The SLO clock
starts at admission and includes synthetic user waits. `session_elapsed_seconds`
on a successful `exit` measures wall time through replay exit. On `cutoff` it
measures the observed time through the end of the window. Guard stops and
failed exits also carry elapsed time and have distinct outcomes.
`pressure-summary.json` reports whether both
nodes simultaneously measured usage within one configured guest allocation
of their respective guards while both had resident guests. The experiment
exits unsuccessfully if it misses that condition or encounters a guest
failure. The experiment is the comparison baseline for the dynamic
placement sketch in `vm_placement.py`.

`results_workload_slos.json` holds the workload deadlines in seconds. Each
recorded session gets a seeded 180–300 second wait between consecutive
recorded steps, and the nearest-rank p90 of the resulting session durations
is the workload SLO. Regenerate the deadlines from the recorded inference and
tool wall times with:

```bash
python3 scripts/results_workload_slo.py build --trace-catalog traces/results-inference-catalog \
  --recorded-results results > scripts/results_workload_slos.json
```

The pressure harness logs the first observed deadline crossing for each VM
and writes `slo-results.json`. A cutoff before the deadline leaves the outcome
unknown. Classify an existing trial with `python3 scripts/results_workload_slo.py
score /path/to/workload/control`. The baseline guest mode adds waits before
follow-up agent inference. Tau2-Bench also has tool-only and simulated-user
steps. Use managed placement for the recorded-step pacing that matches its
SLO budget.

The placement sketch forecasts session completion by adding elapsed wall time
to estimated remaining inference, tool execution, and user waits. An active
wait contributes only its unexpired portion. A negative projected slack flags
a predicted miss, while elapsed wall time crossing the deadline records an
actual violation. A resident is eligible to spill only when its projected
slack covers the estimated spill and restore time.

To measure the effect of one additional session, add `--resident-impact`.
Each workload runs twice for the window above. Both trials reserve one guest's
worth of admission room on node 1 and at the host level. When the remaining
resident capacity cannot fit another guest and both nodes have resident VMMs
near their admission guards, the control marks that time and stops admitting.
The treatment replays the same resident traces, launch offsets, NUMA assignments,
and wait seeds, then starts one additional session on node 1 at the matching
time. A changed resident cohort or unavailable capacity invalidates the pair.
On the dedicated client, `--cold-start` checks for leftover VMMs, synchronizes
filesystem writes, drops reclaimable host caches, and logs the resulting memory
baseline before each arm. The running host, including the kernel and inference
server, still uses DRAM. Keep the kernel outside temporary trial storage, for
example `/var/lib/results-microvm/vmlinuz-5.15.0-204-generic` on this client.

`resident-impact.json` gives each resident's completion-time change from the
matched arrival, the outcome in each trial, and changes in matched inference
request intervals that start after that arrival. Request intervals include the
intervening inference, tools, and synthetic user wait. A cutoff leaves the
completion delta unset, while fully observed request intervals still contribute.
The report flags residents that met the workload SLO in control and violated
it in treatment.
The experiment uses the reserved slot to admit the extra guest within the hard
memory guards.

For Intel clients with uncore IMC events, run the bandwidth collector alongside
the experiment with permission to open system-wide performance counters.

```bash
sudo python3 scripts/numa_dram_bandwidth.py > /path/to/scratch/numa-bandwidth.jsonl
```

The collector samples read and write CAS events across the memory controller
channels and reports DRAM bytes per second per NUMA node. The monotonic timestamps
match `admission.jsonl`. These counts include traffic from the host and every
guest using that node's memory. The placement sketch's historical bandwidth
decision requires per-VM traffic, while this client's Intel RDT capabilities
expose cache occupancy only. Its node-wide DRAM counters give context for the
pressure trials.

For the SLO-aware controller, run a separate trial with `--dynamic-placement`
in place of `--resident-impact`. Supply `--trace-catalog` and `--bandwidth-log`
from the matching inference catalog and the running collector. For Harvey and
Terminal-Bench, use `--shared-boot` with the prepared shared ext4 image and
`--fetch-setup` with the directory of per-session setup plans.

On the dedicated client, `python3 scripts/run_results_workload.py tau2-bench`
starts the local inference server and bandwidth collector and runs the dynamic
trial with the workload's configured duration. Replace `tau2-bench` with the
desired workload name. This launcher adds 25 ms to each inference response and
the forecast uses the same delay while retaining the existing SLO thresholds.

Managed guests send live inference, tool, and wait start/finish events. The
controller forecasts from the completed phases, the sampled future waits,
and the observed tool speed. It uses the VM's memory node read-plus-write
bandwidth as its proxy. A stale sample disables CPU-only promotion. The
`--bandwidth-limit-bytes` setting defaults to 1,250,000 bytes/s (10 Mbit/s).
Full moves use a cgroup CPU/memory binding and verify resident pages before
resuming. Disk spill uses a durable Cloud Hypervisor checkpoint while the
runner keeps the guest's TAP and writable disk. Admission pauses while a
placement action is in flight and queues when it cannot fit or spill safely.

Pass `--discard-private-disks` to reclaim each writable guest disk after the
runner exits and extracts the logs.

To measure the full-session peak instead, give the full-replay profiler one
or more builder output directories containing `inventory.json` and built
disks. It selects one prepared session per workload and runs the sessions
sequentially without synthetic user waits.

```bash
python3 scripts/profile_results_microvm_memory.py \
  --catalog traces/results-replay-disks --output traces/full-session-memory --seed 42
```

The report records peak sampled VMM PSS and replay duration for each workload.

## Offline tool CPU profiling

`profile_results_tool_cpu.py` profiles all six workloads by default. It
selects sessions present in the source catalog with an existing disk marked
built. This selects 272 sessions in the consolidated disk catalog.

```bash
python3 scripts/profile_results_tool_cpu.py \
  --trace-catalog traces/results-inference-catalog \
  --disk-catalog traces/results-replay-disks \
  --output traces/results-tool-cpu
```

The offline guest runs only recorded tool actions in order. It makes no
inference requests and injects no user waits. It uses a fresh writable copy
of the prepared disk for each session, with loopback available for fixture
services. The original disks, traces, timings and plots stay in place.
Preparation and fixture startup finish before tool CPU accounting begins.

The guest records the change in cgroup v2 `cpu.stat` usage for each tool
action, including the adapter, commands, descendants, and services in the
tool cgroup. This is CPU use summed across guest CPUs. Tool adapters must
send a flushed `{"ready": true}` line after initialization and a flushed
JSON result after each tool action completes. They must keep their work
inside `RESULTS_TOOL_CGROUP` or its descendants and wait for the action's
work before reporting completion. Any terminal synchronization required by
the tool is separate from synthetic user waits. Native Bash needs no adapter.

Use `--adapter WORKLOAD=/path/to/adapter.py` for a workload adapter, or
`--adapter SESSION_ID=/path/to/adapter.py` for a session-specific override.
Overrides are installed only in the disposable disk and run with its Python
and runtime dependencies. Existing fixture adapters that lack the readiness
handshake need an updated adapter. The tool-only path verifies a fixed
2.4 GHz on both NUMA nodes. Use a client configured for that uniform-frequency
profile when collecting comparable tool CPU data.

`steps.jsonl` sums CPU seconds across actions for each original step. It
includes zero for steps with no tool actions. `coverage.json` records the
outcome of each selected session. The batch exits nonzero for incomplete coverage
and preserves completed steps and per-session logs. Use `--resume` with the
same settings to reuse verified sessions while retrying unfinished ones.
Use `--workload` or `--session` to profile a subset.

Plot the complete profile with the recorded inference and session timings.
The EnterpriseOps-Gym session curve uses the sum of recorded event durations
because its traces lack a session wall clock.

```bash
python3 scripts/plot_results_runtime_cdfs.py \
  --profile traces/results-tool-cpu --output traces/results-runtime-cdfs
```

## Explicit container cohorts and mixed-workload page sharing

The container results below are historical. They are not the private-memory
microVM baseline for the paired deduplication study described at the end.

The sequential container runner accepts `--selection selection.json`, a JSON
object mapping workload names to lists of distinct, exact catalog session IDs.
Readiness checks and execution use the same selection; the batch summary saves
it. This supports explicit 15-session cohorts without replacing the original
catalog. `--no-user-wait` omits synthetic follow-up waits while retaining saved
inference delays and executing recorded tool actions.

`run_results_container_mixed.py` validates all selected workloads, resolves
fixture input paths, and runs them together through the normal container replay
entry point with a common release gate. For example, from the scripts directory:

```bash
sudo python3 -B run_results_container_mixed.py \
  --catalog ../traces/results-inference-catalog \
  --fixtures-dir container-study-20261210/cohort-fixtures \
  --selection container-study-20261210/mixed-selection.json \
  --preparation container-study-20261210/mixed-preparation \
  --output container-study-20261210/mixed-run --no-user-wait
```

Use `--check-only` to save readiness without launching. The selected mixed
cohort contains 30 distinct sessions, five per workload across six workloads;
YIG is excluded. The plan records the 90% DRAM occupancy target. This is a
measurement target, not an allocation request: sessions are never duplicated
and artificial memory padding is not added. Actual host occupancy is saved in
each memory sample as `1 - MemAvailable / MemTotal`, alongside mapped PFN counts.

Mixed samples retain per-session workload labels and include `workload_sharing`:
unique PFNs, PFNs shared across workloads, pairwise workload intersections,
within-workload sharing counts, and mapping origins for each workload. A frame
shared across three workloads counts once globally and appears in three pair
intersections, so pair counts must not be summed. Sharing among sessions of a
single workload does not become cross-workload sharing. Sidecar memory and PFNs
are combined with their session before any inter-session comparison.

Both runners preserve detailed `memory.jsonl`, per-session logs and timings,
and full-cohort snapshots in `summary.json`. A mixed run drops caches once before
the cohort and removes only its own temporary directory afterward. Keep study
runs separate from build and validation runs.

## Paired private-memory microVM baseline and deduplication runs

The frozen preparation record is
`container-study-20261210/paired-microvm/protocol.json`. It records exact
session IDs and catalog manifest SHA-256 hashes for the within-workload and
mixed-workload cohorts, candidate disk paths, missing disks, and required
validation. Its status is preparation, not a completed experiment.

Each fixed-cohort experiment must run a baseline and every deduplication policy
against the same original traces, recorded inference responses/delays, tool
actions, initial files, service seeds/request contexts, VM resources, launch
schedule and seed. Start each run from pristine private disks. Include session
sidecars inside the session's VM accounting. Alternate baseline/policy order
across repeated pairs and record host starting conditions.

The normal VM runner accepts `--guest-memory-policy private --ram-only` for
the baseline and `--guest-memory-policy ksm --ram-only` for a KSM comparison.
Both explicitly prefault private guest memory and disable THP/hugepages;
only guest RAM mergeability changes. The output/disk must reside on tmpfs
and host swap must be disabled. Raw disk copies never use reflinks. These
options reject managed placement, which has its own memory configuration.
They save `memory-policy.json`; this records requested settings and does not
replace runtime verification of mappings, PFNs, residency or KSM effects.
Do not change global KSM settings for unrelated host workloads.

Report measured memory savings at the same cohort size:
`(baseline_bytes - policy_bytes) / baseline_bytes`. Report runtime, dedup CPU,
convergence, replay coverage and phase-aligned page observations alongside it.
Separate guest RAM from VMM overhead and private tmpfs disk memory. Attribute
identical 4 KiB page contents to guest files/libraries and offsets when possible;
report zero/free, guest kernel and anonymous pages separately. Hash matches
estimate potential sharing; only actual physical merging establishes savings.

The capacity experiment is separate: increase the deterministic cohort prefix
under each policy to approach 90% host DRAM while retaining safety headroom.
Its session count may differ by policy. Never use those unequal session counts
as the fixed-cohort memory comparison. Existing container measurements do not
substitute for a microVM baseline.

### Building missing disks for the paired study

`prepare_results_paired_microvm_disks.py` consumes the frozen protocol, builds
the missing disks from local runtime images, and embeds every fixture input.
The selected EnterpriseOps CSM service root, original service user/environment,
SQL seed and original routing adapter live inside the VM. Service readiness is
checked before the adapter seeds the database. No sidecar is left on the host.
The raw rootfs and disk are built on tmpfs; verified zstd disks and evidence are
persisted under `traces/results-replay-disks-paired-20261210`. Each disk records
its trace identity, source manifest hash, input hashes and embedded service
image layers. The builder verifies ext4 integrity and compressed-stream
integrity, saves failures per session, and can resume verified completed disks.

From the scripts directory:

```bash
sudo -n python3 -B prepare_results_paired_microvm_disks.py
sudo -n python3 -B validate_results_paired_microvm_disks.py --jobs 4
```

Validation uses the normal VM replay runner, private prefaulted guest RAM,
tmpfs disks, and the original recorded inference delays. Its default is full
EnterpriseOps traces and the first agent turn for Harvey/Terminal tasks; its
report explicitly records this coverage. Pass `--full` to validate complete
traces for every disk. These preparation runs are not paired experiment data.
Enterprise validation also requires exact matches for successful recorded
reads before database mutations, complete tool coverage, and no unexpected
tool errors. This verifies the seed and request context inside the actual VM.
Exported service roots recreate Docker's `/etc/hosts`, which is not included in
an image export and is required for the service's internal localhost API calls.
Successful disposable validation disks are removed after their logs/timings
are copied to `container-study-20261210/paired-microvm/validation`.

After all disk checks pass, join the provenance and readiness evidence:

```bash
sudo -n python3 -B finalize_results_paired_microvm_preparation.py
```

The revised Terminal cohort has ten sessions and retains all five mixed-cohort
sessions. It fills the remaining five in original selection order from tasks
without Compose sidecars. The exact list is in
`container-study-20261210/paired-microvm/within-selection.json`. The original
fifteen-session selection and all completed results remain unchanged.

### Starting the private-memory baseline

`run_results_paired_microvm_study.py` runs the frozen within-workload cohorts
sequentially (EnterpriseOps 15, Terminal-Bench 10, mini-SWE-agent 15), then the
30-session mixed cohort. It stages every VM before a common inference release
and retains completed tool/service contexts until the cohort's final sample.
The run saves its own copy of the protocol and Python sources. Original
recorded inference delays and actions remain in use; synthetic user waits are
disabled. This fixed-cohort baseline does not attempt to fill 90% of DRAM.

```bash
sudo -n python3 -u -B run_results_paired_microvm_study.py \
  --policy private \
  --output "$PWD/container-study-20261210/paired-microvm/baseline-private-01" \
  --ram-root /mnt/results-ram-20261210/baseline-private-01
```

Use a fresh output and RAM directory for each run. `status.json` records the
current cohort, ready VMs, active replays and completed resident VMs. The
sampler verifies every guest RAM mapping is fully resident, uses 4 KiB pages,
and has mergeability disabled. Ready/final snapshots save host PFN vectors
and require zero shared guest frames for the private baseline.
The PFN sampler stops all owned VMMs before reading any RAM mapping, rereads
the vectors to verify stability, and resumes them in a `finally` block. It
records the cohort pause duration. Live sequential scans can falsely report
sharing when earlier physical frames migrate and are reused by a later VM.
An already stopped VMM remains stopped after sampling.

VMM/kernel
host mappings are outside that guest RAM comparison. Per-process VMM RSS,
PSS, anonymous/private memory, mapping counts and host occupancy are sampled
throughout. Each writable disk and VM output live on tmpfs with swap disabled;
only reports/logs are copied to persistent storage, and only owned temporary
VM directories are removed. Host reclaimable caches are dropped between
cohorts.

The guest page sampler captures all resident userspace process pages, including
services, at ready, turn 1, every tenth turn and final checkpoints. It temporarily
stops tool/service processes and records the sampling duration. Each guest PFN
has a SHA-256 fingerprint plus PID, mapping path, permissions and file offset;
aliases within a VM count once. Kernel/free RAM is not content-hashed. Zero
userspace pages are reported separately. `page-content-summary.json` summarizes
potential sharing across sessions/workloads and origins; it does not claim
deduplication savings from hash matches. Raw compressed snapshots preserve all
origin records. Checkpoints align by semantic turn rather than wall time.
Guest summaries separate active replay duration from time spent retained at
the cohort barrier. EnterpriseOps also passes recorded-response checks before
the cohort can be marked complete.

### Continuing into duplicate-content searches

`continue_results_microvm_dedup_studies.py` waits for the selected baseline run
to complete. It then runs separate private-memory baselines for DABstep,
Harvey and tau2 using the five distinct session IDs per workload already in
the frozen mixed cohort. These supplement the 15 EnterpriseOps, 15 mini-SWE
and 10 Terminal-Bench within-workload cohorts. All six separate-workload
baselines must complete before the intra-workload searches start. The
inter-workload search of the complete 30-session mixed baseline follows all
six intra-workload searches. Any incomplete baseline or changed runtime source
stops the continuation and records the cause; no smaller cohort is substituted.

Continuations are recorded under
`container-study-20261210/paired-microvm/dedup-sequence-*`, with `plan.json`
and `status.json`. The current continuation is `dedup-sequence-02`. Its supervisor is detached from the interactive command
session. Analysis uses saved copies of its source and supplemental protocol.
It preserves the completed separate-workload reports from `baseline-private-03`
and waits for the full mixed-only retry in `baseline-mixed-retry-01`. This retry
fixes a sampler race when a process exits between enumeration and reading its
`/proc` files; source-version differences are recorded. The continuation checks
that all trace IDs, resource settings and other runtime sources match before
using the retry. A failed mixed attempt never counts as a complete baseline.

`search_results_microvm_duplicate_pages.py` builds a SQLite content index from
the raw compressed snapshots. Guest PFNs are namespaced by session. It keeps
zero pages separate, requires full ready/final coverage, records per-checkpoint
session coverage, and distinguishes between-session/workload multiset duplicate
copies from the larger ideal global-merge bound. The inter-workload report
also states the additional unique-content reuse after ideal within-workload
deduplication. Primary file paths and offsets are indexed; all mapping aliases
remain available in the original snapshots. The database and report include
input fingerprints and preserve exact trace identities.

These searches leave memory private. SHA-256 matches estimate potential reuse;
they do not demonstrate realized memory savings. KSM-enabled replays, if
selected as an additional phase, require matching private baselines and their
own convergence, memory and runtime measurements. Kernel/free guest RAM and
private RAM-backed disk contents are outside these userspace content searches.

### Complete private RAM-backed root filesystems and code attribution

The expanded study is under
`container-study-20261210/paired-microvm/ramdisk-expanded-01`. Its fresh baseline
uses the same 55 distinct trace identities across the six separate workload
cohorts and the same 30-session mixed selection. Each VM has 3072 MiB of private,
prefaulted guest RAM to accommodate the additional collectors. Earlier runs used
2048 MiB; their allocation totals are not a matched comparison for this study.

`--ramdisk-attribution --tool-observation` enables complete writable-root
inspection and observations during live tool execution. The guest stops its
observers, syncs, and issues FIFREEZE before announcing the resident barrier.
While the guest root remains frozen, the host mounts only that owned backing
file with `loop,ro,noload`, inventories every regular inode, records hardlink and
symlink paths and FIEMAP extents, and inspects ELF contents. FITHAW happens before
adapter/service teardown. Filesystem contents are captured before disposable
disks are removed; original images and existing results remain untouched.

The catalog `baseline/ramdisk-content.sqlite` retains:

- Actual allocated 4096-byte backing pages, including metadata, journal, slack
  and free-space residue. Sparse holes and allocated zero pages are separate.
- Every regular file's full hash, logical page contents, valid EOF length,
  inode aliases, and physical/logical extents. Extents connect backing offsets
  to guest paths and file offsets.
- Compressed content witnesses for nonzero pages. Every repeated digest is
  checked byte-for-byte. These witnesses permit later reconstruction and
  investigation; report-storage compression does not share running VM pages.
- ELF build IDs, SONAME/dependencies, sections, available function symbols and
  exact function-body hashes, compiler `.comment` metadata, and relocations.
  Relocatable `.o` function offsets are resolved relative to their sections.
- Python source function text and AST hashes where the host parser supports
  the source syntax. Sources with unsupported syntax remain fully byte-indexed.

Backing allocation is measured and indexed before loop/filesystem inspection.
The inspector records any extra backing pages its own reads create, rather
than counting observer-created zero backing as workload residency. File-page
tails are explicitly zero-padded for logical file comparison; raw backing pages
retain their actual slack bytes. Instrumentation files are tagged separately.
Raw-page, whole-file, and function overlap metrics must not be added together.

Guest sched tracepoints record exec/fork/exit events and compiler launches.
The live observer records maps and sampled GOT/JUMP_SLOT/GLOB_DAT/IFUNC,
relative code-pointer, and C++ vtable targets. Targets normalize to ELF content
identity plus file offset so ASLR differences are visible separately from page
byte equality. A binding target is not a function-call count; it can still be
a lazy resolver. Compiler presence and build metadata also differ from proof
that a compiler executed. Stripped symbols, static archive member attribution,
and interpreter/JIT dispatch semantics have explicit coverage limits.

Periodic resident-page snapshots capture tool processes while alive, preserve
argv and pagemap flags, and retain guest kpageflags. A file lock serializes
samplers. This improves anonymous/file/COW interpretation and separates replay
infrastructure from application processes. Soft-dirty is not a per-page
Private_Dirty measurement. ELF identity hashing can warm guest file cache;
observer wall/CPU time and sampler CPU are recorded rather than treating that
cache residency as evidence of application use.

`finish_results_ramdisk_study.py` waits for all seven complete cohorts, then
runs the saved `analyze_results_ramdisks.py`. Analysis compares within-workload
and cross-workload backing pages, whole files, function bodies, compiler
executions and observed normalized dispatch sites. Function examples are
byte-verified against the retained file contents. The expanded analysis status
is in `analysis-status.json`; replay/collection status is in
`baseline/status.json`. Independent in-guest tmpfs mounts and guest kernel/free
RAM are separate from the ext4 root-backing content inventory.

The active expanded replay is `baseline-retry-02/status.json`. It preserves the
complete 15-session EnterpriseOps cohort and its content catalog from `baseline`
and reruns all remaining full cohorts after a job-control regression was fixed.
The guest sampler now pauses ancestors first and resumes descendants first;
resuming an interactive shell ahead of a stopped foreground job can trigger
`set -e`. A real PTY regression test exercises this behavior. `--resume-from`
requires matching cohort identities, memory/CPU/policy controls and unchanged
guest/ELF/disk-attribution sources; reused cohort sources and the sampling
recovery patch are recorded. The analyzer continuation uses the same saved
analysis source and the resumed catalog. Old failure evidence and all complete
reports remain preserved.
