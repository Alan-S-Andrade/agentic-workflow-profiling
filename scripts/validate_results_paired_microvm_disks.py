#!/usr/bin/env python3
"""Check built paired-study disks through the normal VM replay entry point.

Readiness mode runs complete EnterpriseOps traces (its adapter verifies all
routes) and the first agent turn for other workloads. Use --full for complete
traces everywhere. These are preparation checks, not the paired experiment.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time

from results_container_storage import require_tmpfs
from serve_results_microvm_inference import InferenceServer

ROOT = Path(__file__).resolve().parent


def validate_enterprise_responses(session, output):
    recorded = [r for r in map(json.loads, (ROOT.parent / 'results' / session).read_text().splitlines())
                if r.get('role') == 'tool']
    replayed = [r for r in map(json.loads, (output / 'timings.jsonl').read_text().splitlines())
                if r.get('kind') == 'tool']
    changed = set()
    checks = []
    unexpected_errors = []
    def decode(value):
        text = value['content'][0]['text']
        try:
            return json.loads(text)
        except ValueError:
            return text
    for i, (expected, actual) in enumerate(zip(recorded, replayed), 1):
        service = expected['response']['gym_server']
        result = expected['response']['result']['result']
        output = actual.get('output', {})
        got_result = output.get('result') or {}
        if (not result.get('isError') and
                (output.get('success') is False or output.get('error') or got_result.get('isError'))):
            unexpected_errors.append({'action': i, 'tool': expected['name']})
        if not expected['name'].startswith(('get_', 'list_', 'find_', 'search_', 'retrieve_',
                                            'email_list_', 'email_get_')):
            changed.add(service)
        # Match the mapping verifier: only successful reads before mutations
        # establish seed/context fidelity. Recorded transient errors do not.
        if service in changed or result.get('isError'):
            continue
        try:
            got = actual['output']['result']
            match = not got.get('isError') and decode(result) == decode(got)
        except (KeyError, TypeError, IndexError, ValueError):
            match = False
        checks.append({'action': i, 'tool': expected['name'], 'exact_match': match})
    return {'recorded_tool_actions': len(recorded), 'replayed_tool_actions': len(replayed),
            'pre_mutation_reads': checks,
            'unexpected_tool_errors': unexpected_errors,
            'exact_seed_context_match': bool(checks) and all(c['exact_match'] for c in checks),
            'action_coverage_complete': len(recorded) == len(replayed)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, default=ROOT.parent / 'traces/results-replay-disks-paired-20261210')
    parser.add_argument('--output', type=Path, default=ROOT / 'container-study-20261210/paired-microvm/validation')
    parser.add_argument('--ram-root', type=Path, default=Path('/mnt/results-ram-20261210/paired-validation/batch'))
    parser.add_argument('--workload', action='append')
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--full', action='store_true')
    parser.add_argument('--timeout', type=int, default=1800)
    args = parser.parse_args()
    args.ram_root.mkdir(parents=True, exist_ok=True)
    require_tmpfs(args.ram_root)
    args.output.mkdir(parents=True, exist_ok=True)
    rows = json.loads((args.catalog / 'inventory.json').read_text())
    rows = [row for row in rows if row['status'] == 'built'
            and (not args.workload or row['workload'] in args.workload)]
    if not rows or args.jobs < 1:
        parser.error('need built disks and a positive worker count')
    server = InferenceServer(('127.0.0.1', 0), [args.catalog / row['manifest'] for row in rows])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    env = dict(os.environ)
    env.setdefault('MICROVM_KERNEL', '/tmp/results-vm-test-20261207/vmlinuz')
    env.setdefault('MICROVM_INITRAMFS', '/boot/initrd.img-5.15.0-204-generic')
    report_path = args.output / 'report.json'
    report = json.loads(report_path.read_text()) if report_path.exists() else {}

    def validate(row):
        sid = row['session']
        key = hashlib.sha256(sid.encode()).hexdigest()[:16]
        disk = (args.catalog / row['manifest']).with_name('disk.ext4.zst')
        mode = 'full' if args.full or row['workload'] == 'EnterpriseOps-Gym' else 'first-agent-turn'
        previous = report.get(sid, {})
        if (previous.get('status') == 'completed' and previous.get('disk_sha256') == row['disk_sha256']
                and (previous.get('mode') == 'full' or mode != 'full')):
            return sid, previous
        output = args.output / key
        output.mkdir(exist_ok=True)
        ram = args.ram_root / (key + '-' + str(time.time_ns()))
        command = ['python3', '-B', str(ROOT / 'run_results_microvm_replay.py'), str(disk),
                   '--output', str(ram), '--cpus', '2', '--memory-mib', '2048',
                   '--guest-memory-policy', 'private', '--ram-only', '--timeout', str(args.timeout),
                   '--inference-endpoint', f'http://127.0.0.1:{server.server_port}/v1/inference']
        if mode != 'full':
            command.append('--profile-first-turn')
        print(f'validating {mode}: {sid}', flush=True)
        with (output / 'runner.log').open('w') as log:
            result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, env=env)
        for name in ('summary.json', 'timings.jsonl', 'memory-policy.json', 'memory.json', 'serial.log', 'vmm.log'):
            if (ram / name).exists():
                shutil.copy2(ram / name, output / name)
        summary = json.loads((output / 'summary.json').read_text()) if (output / 'summary.json').exists() else {}
        record = dict(status='completed' if result.returncode == 0 else 'failed', mode=mode,
                      exit_code=result.returncode, workload=row['workload'], disk_sha256=row['disk_sha256'],
                      summary=summary, artifacts=str(output), recorded_inference_timing=True,
                      experiment_measurement=False)
        if result.returncode == 0 and row['workload'] == 'EnterpriseOps-Gym':
            response_check = validate_enterprise_responses(sid, output)
            (output / 'response-validation.json').write_text(json.dumps(response_check, indent=2) + '\n')
            record['response_validation'] = response_check
            if (not response_check['exact_seed_context_match'] or not response_check['action_coverage_complete']
                    or response_check['unexpected_tool_errors']):
                record['status'] = 'response_validation_failed'
        if result.returncode == 0:
            # Remove only this disposable validation disk after copying evidence.
            shutil.rmtree(ram)
        print(f"{record['status']}: {sid}", flush=True)
        return sid, record

    try:
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            futures = [pool.submit(validate, row) for row in rows]
            for future in as_completed(futures):
                sid, record = future.result()
                report[sid] = record
                temporary = report_path.with_suffix('.tmp')
                temporary.write_text(json.dumps(report, indent=2) + '\n')
                temporary.replace(report_path)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    if any(report[row['session']]['status'] != 'completed' for row in rows):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
