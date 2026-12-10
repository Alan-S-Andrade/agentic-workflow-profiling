#!/usr/bin/env python3
"""Run frozen replay cohorts with private or KSM-eligible guest RAM."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import signal
import subprocess
import threading
import time

import numpy as np

from results_container_storage import require_tmpfs
from serve_results_microvm_inference import InferenceServer
from validate_results_paired_microvm_disks import validate_enterprise_responses

ROOT = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def host_memory():
    return {k: int(v.split()[0])*1024 for line in Path('/proc/meminfo').read_text().splitlines()
            for k, v in [line.split(':', 1)] if k in ('MemTotal', 'MemAvailable', 'SwapTotal', 'Shmem')}


def process_memory(pid):
    values = {}
    for line in Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines():
        if ':' in line:
            k, v = line.split(':', 1)
            if v.strip().endswith('kB'):
                values[k] = int(v.split()[0])*1024
    values['mapping_count'] = len(Path(f'/proc/{pid}/maps').read_text().splitlines())
    return values


def physical_snapshot(vms, output, policy, memory_mib):
    # PFNs can migrate and be reused between live, sequential scans. Stop the
    # entire owned cohort before reading any guest RAM page table.
    stopped = []
    started = time.monotonic()
    try:
        for vm in vms:
            pid = int((vm['ram'] / 'vmm-pid').read_text())
            status = Path(f'/proc/{pid}/status').read_text()
            state = next(s for s in status.splitlines() if s.startswith('State:'))
            if '\tT' not in state and '\tt' not in state:
                os.kill(pid, signal.SIGSTOP)
                stopped.append(pid)
        for pid in stopped:
            deadline = time.monotonic()+10
            while True:
                status = Path(f'/proc/{pid}/status').read_text()
                state = next(s for s in status.splitlines() if s.startswith('State:'))
                if '\tT' in state or '\tt' in state:
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError(f'VMM {pid} did not stop for PFN snapshot')
                time.sleep(.01)
        result = _physical_snapshot(vms, output, policy, memory_mib)
        result['cohort_pause_seconds'] = time.monotonic()-started
        result['sampling_consistency'] = 'all owned VMMs stopped; guest PFN vectors reread for stability'
        write(output, result)
        return result
    finally:
        for pid in stopped:
            try:
                os.kill(pid, signal.SIGCONT)
            except ProcessLookupError:
                pass


def _physical_snapshot(vms, output, policy, memory_mib):
    """Verify each complete guest RAM mapping; preserve its host PFN vector."""
    frames = []
    details = []
    for vm in vms:
        pid = int((vm['ram'] / 'vmm-pid').read_text())
        regions = []
        region = None
        for line in Path(f'/proc/{pid}/smaps').read_text().splitlines():
            if '-' in line.split()[0]:
                region = {'mapping': line}
                regions.append(region)
            elif region is not None and ':' in line:
                k, v = line.split(':', 1)
                region[k] = v.strip()
        candidates = [r for r in regions if int(r.get('Size', '0').split()[0]) == memory_mib*1024]
        if len(candidates) != 1:
            raise RuntimeError(f"cannot identify complete guest RAM for {vm['session']}")
        region = candidates[0]
        if ('mg' in region['VmFlags'].split()) != (policy == 'ksm'):
            raise RuntimeError(f"wrong guest mergeability: {vm['session']}")
        if region.get('KernelPageSize') != '4 kB' or region.get('AnonHugePages') != '0 kB':
            raise RuntimeError('guest RAM must use 4 KiB pages')
        first, last = (int(x, 16) for x in region['mapping'].split()[0].split('-'))
        with open(f'/proc/{pid}/pagemap', 'rb', buffering=0) as pm:
            entries = np.frombuffer(os.pread(pm.fileno(), (last-first)//4096*8, first//4096*8), dtype='=u8')
        if len(entries) != memory_mib*256 or not np.all(entries & np.uint64(1 << 63)):
            raise RuntimeError('guest RAM is not fully resident/prefaulted')
        pfns = entries & np.uint64((1 << 55)-1)
        if not np.all(pfns):
            raise RuntimeError('host PFN visibility is required')
        frames.append(pfns)
        file = output.parent / f'{output.stem}-{vm["key"]}.pfns.gz'
        with gzip.open(file, 'wb', compresslevel=1) as packed:
            packed.write(pfns.tobytes())
        details.append({'session': vm['session'], 'workload': vm['workload'], 'pid': pid,
                        'ram_mapping': region, 'pfn_vector': str(file),
                        'pfn_vector_format': 'native-endian uint64; index=page within recorded host RAM mapping; no general GPA translation assumed',
                        'vmm_memory': process_memory(pid)})
    unique, counts = np.unique(np.concatenate(frames), return_counts=True)
    for vm, expected, detail in zip(vms, frames, details):
        first, last = (int(x, 16) for x in detail['ram_mapping']['mapping'].split()[0].split('-'))
        with open(f'/proc/{detail["pid"]}/pagemap', 'rb', buffering=0) as pm:
            data = os.pread(pm.fileno(), (last-first)//4096*8, first//4096*8)
        actual = np.frombuffer(data, dtype='=u8') & np.uint64((1 << 55)-1)
        if not np.array_equal(expected, actual):
            raise RuntimeError(f"guest PFNs moved during stopped-cohort scan: {vm['session']}")
    shared = int(np.count_nonzero(counts > 1))
    if policy == 'private' and shared:
        raise RuntimeError(f'private baseline has {shared} shared guest frames')
    result = {'sessions': details, 'unique_guest_host_pfns': len(unique),
              'shared_guest_host_pfns': shared, 'guest_mapping_bytes': sum(len(f) for f in frames)*4096,
              'guest_physical_bytes': len(unique)*4096,
              'host_kernel_and_vmm_mappings': 'outside guest RAM; accounted separately in VMM RSS/PSS'}
    write(output, result)
    return result


def summarize_content(vms, output):
    checkpoints = defaultdict(dict)
    for vm in vms:
        for file in sorted((vm['output'] / 'page-snapshots').glob('*.gz')):
            sample = json.loads(gzip.decompress(file.read_bytes()))
            checkpoints[sample['label']][vm['session']] = (vm['workload'], sample)
    report = {}
    for label, sessions in checkpoints.items():
        index = {}
        zeros = 0
        captures = {}
        for sid, (workload, sample) in sessions.items():
            captures[sid] = {'processes': sample['processes'], 'errors': sample['errors'],
                             'capture_seconds': sample['capture_seconds']}
            for page in sample['pages'].values():
                if page['zero']:
                    zeros += 1
                    continue
                value = index.setdefault(page['sha256'], {'sessions': set(), 'workloads': set(),
                                                          'copies': 0, 'origins': set()})
                value['sessions'].add(sid)
                value['workloads'].add(workload)
                value['copies'] += 1
                value['origins'].update(origin[1] for origin in page['origins'])
        duplicated = [v for v in index.values() if len(v['sessions']) > 1]
        cross = [v for v in duplicated if len(v['workloads']) > 1]
        origins = Counter()
        for value in duplicated:
            for path in value['origins']:
                origins[path] += value['copies']-1
        report[label] = {'sessions': len(sessions), 'zero_guest_userspace_frames': zeros,
                         'nonzero_unique_contents': len(index),
                         'nonzero_cross_session_matching_contents': len(duplicated),
                         'potential_nonzero_cross_session_redundant_bytes': sum(v['copies']-1 for v in duplicated)*4096,
                         'potential_nonzero_cross_workload_redundant_bytes': sum(v['copies']-1 for v in cross)*4096,
                         'origin_candidate_bytes_nonadditive': {p: c*4096 for p, c in origins.most_common()},
                         'capture_details': captures}
    if any(len(checkpoints.get(label, {})) != len(vms) for label in ('ready', 'finished')):
        raise RuntimeError('missing full-cohort ready/finished content snapshots')
    write(output, {'checkpoints': report,
                   'scope': 'resident guest userspace pages; zero pages separate; guest kernel/free RAM unclassified',
                   'interpretation': 'SHA-256 matches estimate potential sharing, not achieved savings; origins overlap and must not be summed',
                   'timing': 'same semantic turn checkpoints per trace, not simultaneous cross-session content samples'})
    return report


def run_cohort(args, name, ids, rows, state):
    target = args.output / name
    target.mkdir(parents=True)
    ram = args.ram_root / name
    ram.mkdir(parents=True)
    require_tmpfs(ram)
    os.sync()
    Path('/proc/sys/vm/drop_caches').write_text('3\n')
    server = InferenceServer(('127.0.0.1', 0), [Path(rows[sid]['manifest']) for sid in ids])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    release, finish = ram / 'release', ram / 'finish'
    env = dict(os.environ)
    env.setdefault('CLOUD_HYPERVISOR_BIN', str(ROOT / '.tools/cloud-hypervisor'))
    env.setdefault('RESULTS_ELF_VENDOR',str(ROOT/'.tools/elf-analysis/vendor'))
    env.setdefault('MICROVM_KERNEL', '/tmp/results-vm-test-20261207/vmlinuz')
    env.setdefault('MICROVM_INITRAMFS', '/boot/initrd.img-5.15.0-204-generic')
    vms = []
    started = time.monotonic()
    state.update(status='staging', cohort=name, selected_sessions=len(ids), ready=0, resident=0)
    write(args.output / 'status.json', state)
    try:
        for number, sid in enumerate(ids):
            key = f'session-{number:04d}'
            vm_output, vm_ram = target / key, ram / key
            vm_output.mkdir()
            row = rows[sid]
            disks = sorted(row['candidate_disks'], key=lambda p: ('fetched' not in p, not p.endswith('.zst'), p))
            disk = Path(disks[0])
            command = ['python3', '-B', str(args.source_root / 'run_results_microvm_replay.py'), str(disk),
                       '--output', str(vm_ram), '--cpus', str(args.cpus), '--memory-mib', str(args.memory_mib),
                       '--guest-memory-policy', args.policy, '--ram-only', '--page-snapshots',
                       '--cohort-release', str(release), '--retain-until', str(finish),
                       '--inference-endpoint', f'http://127.0.0.1:{server.server_port}/v1/inference',
                       '--seed', '0', '--timeout', str(args.timeout)]
            if args.tool_observation:command.append('--tool-observation')
            if args.ramdisk_attribution:command.append('--freeze-root-for-attribution')
            with (vm_output / 'runner.log').open('w') as log:
                proc = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=env)
            vms.append({'session': sid, 'workload': row['workload'], 'key': key, 'output': vm_output,
                        'ram': vm_ram, 'process': proc, 'disk': str(disk)})
        write(target / 'cohort.json', [{k: str(v) if isinstance(v, Path) else v for k, v in vm.items() if k != 'process'} for vm in vms])
        released = False
        with (target / 'memory.jsonl').open('w', buffering=1) as memory_log:
            while True:
                ready = sum((v['ram'] / 'ready.json').exists() for v in vms)
                resident = sum((v['ram'] / 'resident.json').exists() for v in vms)
                for vm in vms:
                    if vm['process'].poll() is not None:
                        raise RuntimeError(f"VM exited before cohort retention gate: {vm['session']}; see {vm['output'] / 'runner.log'}")
                memory = host_memory()
                if 1-memory['MemAvailable']/memory['MemTotal'] > .92:
                    raise RuntimeError('host memory safety guard exceeded 92% occupancy')
                samples = []
                for vm in vms:
                    try:
                        pid = int((vm['ram'] / 'vmm-pid').read_text())
                        samples.append({'session': vm['session'], 'workload': vm['workload'], 'pid': pid,
                                        'vmm': process_memory(pid),
                                        'replay_finished': (vm['ram'] / 'resident.json').exists()})
                    except (FileNotFoundError, ProcessLookupError, PermissionError):
                        pass
                memory_log.write(json.dumps({'elapsed_seconds': time.monotonic()-started, 'host': memory,
                                             'ready': ready, 'resident': resident, 'sessions': samples})+'\n')
                state.update(status='running' if released else 'staging', ready=ready, resident=resident,
                             active_replays=len(ids)-resident if released else 0,
                             elapsed_seconds=time.monotonic()-started, host_memory=memory)
                write(args.output / 'status.json', state)
                if ready == len(ids) and not released:
                    print(f'{name}: all {ready} VMs ready; verifying private frames', flush=True)
                    physical_snapshot(vms, target / 'physical-ready.json', args.policy, args.memory_mib)
                    release.touch()
                    released = True
                    write(target / 'common-release.json', {'monotonic_seconds': time.monotonic(), 'sessions': len(ids)})
                    print(f'{name}: common release; {len(ids)} concurrent traces', flush=True)
                if released and resident == len(ids):
                    physical_snapshot(vms, target / 'physical-finished.json', args.policy, args.memory_mib)
                    if args.ramdisk_attribution:
                        for number,vm in enumerate(vms,1):
                            marker=vm['ram']/'resident.json'
                            if not read(marker).get('filesystem_frozen'):
                                raise RuntimeError(f"root filesystem is not frozen: {vm['session']}")
                            state.update(status='collecting_ramdisks',ramdisks_completed=number-1,
                                         ramdisks_total=len(vms),current_session=vm['session'])
                            write(args.output/'status.json',state)
                            with (vm['output']/'ramdisk-inspection.log').open('w') as log:
                                subprocess.run(['python3','-u','-B',str(args.source_root/'inspect_results_ramdisk.py'),
                                                '--disk',str(vm['ram']/'disk.ext4'),
                                                '--catalog',str(args.output/'ramdisk-content.sqlite'),
                                                '--output',str(vm['output']/'ramdisk-report.json'),
                                                '--session',vm['session'],'--workload',vm['workload'],
                                                '--cohort',name,'--checkpoint','finished',
                                                '--frozen-marker',str(marker)],check=True,env=env,
                                               stdout=log,stderr=subprocess.STDOUT)
                            print(f'{name}: inspected private RAM disk {number}/{len(vms)}',flush=True)
                    break
                if time.monotonic()-started > args.timeout-60:
                    raise TimeoutError(f'{name}: cohort timed out')
                time.sleep(2)
        finish.touch()
        sessions = []
        for vm in vms:
            result = vm['process'].wait(timeout=120)
            for path in vm['ram'].iterdir():
                if path.name == 'disk.ext4':
                    continue
                if path.is_dir():
                    shutil.copytree(path, vm['output'] / path.name, dirs_exist_ok=True)
                else:
                    shutil.copy2(path, vm['output'] / path.name)
            summary = read(vm['output'] / 'summary.json')
            if result or summary.get('status') != 'completed':
                raise RuntimeError(f"replay failed: {vm['session']}")
            entry = {'session': vm['session'], 'workload': vm['workload'], 'summary': summary}
            if vm['workload'] == 'EnterpriseOps-Gym':
                check = validate_enterprise_responses(vm['session'], vm['output'])
                entry['response_validation'] = check
                if (not check['exact_seed_context_match'] or not check['action_coverage_complete']
                        or check['unexpected_tool_errors']):
                    raise RuntimeError(f"Enterprise recorded-response mismatch: {vm['session']}")
            sessions.append(entry)
        content = summarize_content(vms, target / 'page-content-summary.json')
        write(target / 'summary.json', {'status': 'completed', 'cohort': name, 'policy': args.policy,
                                       'selected_sessions': len(ids), 'sessions': sessions,
                                       'content_checkpoints': list(content), 'cold_start': True,
                                       'ramdisk_attribution':args.ramdisk_attribution,
                                       'tool_observation':args.tool_observation,
                                       'ramdisk_catalog':str(args.output/'ramdisk-content.sqlite') if args.ramdisk_attribution else None,
                                       'cpus': args.cpus, 'memory_mib': args.memory_mib})
        shutil.rmtree(ram)
        print(f'{name}: completed {len(ids)} full traces with page snapshots', flush=True)
    finally:
        if ram.exists():
            release.touch()
            finish.touch()
        for vm in vms:
            if vm['process'].poll() is None:
                vm['process'].terminate()
        for vm in vms:
            try:
                vm['process'].wait(timeout=30)
            except subprocess.TimeoutExpired:
                vm['process'].kill()
                vm['process'].wait()
        server.shutdown()
        thread.join()
        server.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--protocol', type=Path, default=ROOT / 'container-study-20261210/paired-microvm/protocol.json')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--ram-root', type=Path, required=True)
    parser.add_argument('--policy', choices=('private', 'ksm'), default='private')
    parser.add_argument('--study', choices=('all', 'within', 'mixed'), default='all')
    parser.add_argument('--workload', action='append', help='select whole within-workload cohorts')
    parser.add_argument('--memory-mib', type=int, default=2048)
    parser.add_argument('--cpus', type=int, default=2)
    parser.add_argument('--timeout', type=int, default=14400)
    parser.add_argument('--ramdisk-attribution',action='store_true',help='inspect every full frozen writable RAM disk before cleanup')
    parser.add_argument('--tool-observation',action='store_true',help='observe execs, live libraries and dispatch targets during tools')
    parser.add_argument('--resume-from',type=Path,help='reuse only complete matching cohort reports and a complete RAM-disk catalog')
    args = parser.parse_args()
    if os.geteuid():
        parser.error('run as root for PFNs, private RAM verification and cold cache controls')
    if args.output.exists():
        parser.error('use a fresh output directory')
    args.output.mkdir(parents=True)
    args.ram_root.mkdir(parents=True)
    require_tmpfs(args.ram_root)
    if host_memory()['SwapTotal']:
        parser.error('swap must be disabled')
    protocol = read(args.protocol)
    rows = {r['session']: r for r in protocol['sessions']}
    for row in rows.values():
        if hashlib.sha256(Path(row['manifest']).read_bytes()).hexdigest() != row['manifest_sha256']:
            raise RuntimeError(f"source trace changed: {row['session']}")
    within = protocol['cohorts']['within_workload']
    order = ['EnterpriseOps-Gym', 'terminal-bench', 'mini-swe-agent']
    cohorts = []
    if args.study != 'mixed':
        for workload in order + sorted(set(within)-set(order)):
            if workload in within and (not args.workload or workload in args.workload):
                cohorts.append(('within-' + workload, within[workload]))
    if args.study != 'within' and not args.workload:
        cohorts.append(('mixed', [sid for ids in protocol['cohorts']['mixed_workload'].values() for sid in ids]))
    if not cohorts:
        parser.error('no selected cohorts')
    reused={}
    if args.resume_from:
        previous=read(args.resume_from/'run-plan.json')
        for key,value in (('policy',args.policy),('memory_mib',args.memory_mib),('cpus',args.cpus),
                          ('ramdisk_attribution',args.ramdisk_attribution),('tool_observation',args.tool_observation)):
            if previous.get(key)!=value:raise ValueError(f'resumed cohort changes control: {key}')
        runtime=('run_results_microvm_replay.py','results_microvm_guest.py','results_elf_attribution.py',
                 'inspect_results_ramdisk.py','results_microvm_runtime_observer.py','results_microvm_process_trace.py')
        for filename in runtime:
            if hashlib.sha256((ROOT/filename).read_bytes()).hexdigest()!=previous['source_sha256'][filename]:
                raise ValueError(f'resumed guest/attribution source changed: {filename}')
        selected=dict(previous['cohorts'])
        for name,ids in cohorts:
            report=args.resume_from/name/'summary.json'
            if report.exists() and read(report).get('status')=='completed':
                if selected.get(name)!=ids:raise ValueError('resumed cohort identities changed')
                reused[name]=str((args.resume_from/name).resolve())
                (args.output/name).symlink_to((args.resume_from/name).resolve(),target_is_directory=True)
        if args.ramdisk_attribution:
            source=sqlite3.connect(f'file:{args.resume_from/"ramdisk-content.sqlite"}?mode=ro',uri=True)
            stored=source.execute('SELECT cohort,status FROM disks').fetchall()
            if any(name not in reused or status!='completed' for name,status in stored):
                source.close();raise ValueError('catalog contains an incomplete cohort; preserve it and use a fresh study')
            destination=sqlite3.connect(args.output/'ramdisk-content.sqlite')
            source.backup(destination);destination.close();source.close()
            os.chmod(args.output/'ramdisk-content.sqlite',0o600)
        write(args.output/'reused-cohorts.json',{'cohorts':reused,'previous_run':str(args.resume_from),
              'sampling_patch':'descendant-first resume avoids changing interactive shell foreground-job state',
              'previous_source_sha256':previous['source_sha256']})
    write(args.output / 'protocol.json', protocol)
    source_dir = args.output / 'source'
    source_dir.mkdir()
    source_hashes = {}
    for source in ROOT.glob('*.py'):
        shutil.copy2(source, source_dir / source.name)
        source_hashes[source.name] = hashlib.sha256(source.read_bytes()).hexdigest()
    write(args.output / 'run-plan.json', {'policy': args.policy, 'cohorts': cohorts,
                                        'memory_mib': args.memory_mib, 'cpus': args.cpus,
                                        'ramdisk_attribution':args.ramdisk_attribution,
                                        'tool_observation':args.tool_observation,
                                        'source_sha256': source_hashes, 'hostname': os.uname().nodename,
                                        'reused_cohorts':reused,
                                        'started_utc': datetime.now(timezone.utc).isoformat(),
                                        'target': 'fixed cohort comparison; 90% DRAM capacity experiment is separate'})
    # Execute the saved VM runner so later workspace edits cannot change a run.
    args.source_root = source_dir
    state = {'pid': os.getpid(), 'policy': args.policy, 'cohorts': [name for name, _ in cohorts]}
    def stop(_signum, _frame):
        raise InterruptedError('study stopped')
    signal.signal(signal.SIGTERM, stop)
    try:
        for name, ids in cohorts:
            if name in reused:
                print(f'{name}: preserved complete cohort from {reused[name]}',flush=True)
                continue
            run_cohort(args, name, ids, rows, state)
        state.update(status='completed', active_replays=0, resident=0)
    except Exception as exc:
        state.update(status='failed', error=str(exc))
        write(args.output / 'status.json', state)
        raise
    write(args.output / 'status.json', state)


if __name__ == '__main__':
    main()
