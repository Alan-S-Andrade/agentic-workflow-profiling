"""Finish the prepared sequential and mixed studies and save validated coverage."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback


def read(path):
    return json.loads(path.read_text())


def save(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n')
    temporary.replace(path)


def validate(path, expected):
    report = read(path)
    if set(report['sessions']) != set(expected):
        raise ValueError(f'{path}: incomplete or unexpected session coverage')
    failures = {key: row for key, row in report['sessions'].items()
                if row['returncode'] != 0 or row.get('error')}
    if failures:
        raise ValueError(f'{path}: failed sessions: {json.dumps(failures)}')
    if not report['full_cohort']['complete_page_samples']:
        raise ValueError(f'{path}: no complete full-cohort physical-page samples')
    full = report['full_cohort']
    return dict(report=str(path), sessions=len(expected),
                complete_memory_samples=full['complete_memory_samples'],
                complete_page_samples=full['complete_page_samples'],
                peak_full_cohort_rss_bytes=full['peak_rss']['process_memory']['rss_bytes'],
                peak_full_cohort_pss_at_peak_rss_bytes=full['peak_rss']['process_memory']['pss_bytes'],
                peak_shared_snapshot=full['peak_shared_physical_pages'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--study', type=Path, required=True)
    parser.add_argument('--catalog', type=Path, required=True)
    parser.add_argument('--wait-hours', type=float, default=4)
    parser.add_argument('--mixed-output', type=Path)
    parser.add_argument('--after-pid', type=int, help='wait for an earlier study supervisor before starting')
    args = parser.parse_args()
    root = args.study.resolve()
    status_path = root / 'study-status.json'
    state = dict(status='waiting-for-sequential-batch', supervisor_pid=os.getpid(),
                 started_utc=datetime.now(timezone.utc).isoformat(),
                 accepted_runs={}, target_dram_fraction=.9, repeats=False)

    def update(**data):
        state.update(data, updated_utc=datetime.now(timezone.utc).isoformat())
        save(status_path, state)

    try:
        selection = read(root / 'selection.json')
        update()
        deadline = time.monotonic() + args.wait_hours * 3600
        if args.after_pid:
            while True:
                process = Path(f'/proc/{args.after_pid}')
                try:
                    command = (process / 'cmdline').read_bytes()
                    process_state = (process / 'stat').read_text().split(') ', 1)[1].split()[0]
                except FileNotFoundError:
                    break
                if process_state == 'Z' or not any(name in command for name in (
                        b'finish_container_studies.py', b'resume_container_studies.py',
                        b'run_results_container_mixed.py', b'run_results_container_replay.py')):
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError('Earlier mixed study supervisor did not exit before the wait deadline')
                update(status='waiting-for-prior-mixed-run', prior_supervisor_pid=args.after_pid)
                time.sleep(45)
        batch_path = root / 'runs-fixed-terminal/batch-summary.json'
        while True:
            batch = read(batch_path)['workloads']
            update(sequential_status={name: row['status'] for name, row in batch.items()})
            if any(row['status'] in ('failed', 'interrupted') for row in batch.values()):
                raise RuntimeError(f'Sequential batch failed: {batch_path}; {json.dumps(batch)}')
            if all(row['status'] == 'completed' for row in batch.values()):
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(f'Sequential batch still unfinished after {args.wait_hours:g} hours: {batch_path}')
            time.sleep(45)
        for workload, directory in [('mini-swe-agent', root / 'runs/mini-swe-agent'),
                                    ('terminal-bench', root / 'runs-fixed-terminal/terminal-bench'),
                                    ('EnterpriseOps-Gym', root / 'runs-fixed-terminal/EnterpriseOps-Gym')]:
            state['accepted_runs'][workload] = validate(directory / 'summary.json', selection[workload])
        update(status='running-mixed-cohort')
        mixed_output = args.mixed_output.resolve() if args.mixed_output else root / 'mixed-run'
        preparation = root / ('mixed-preparation' if mixed_output.name == 'mixed-run'
                              else mixed_output.name + '-preparation')
        mixed_log = root / (mixed_output.name + '.log')
        command = [sys.executable, '-B', str(Path(__file__).with_name('run_results_container_mixed.py')),
                   '--catalog', str(args.catalog.resolve()), '--fixtures-dir', str(root / 'cohort-fixtures'),
                   '--selection', str(root / 'mixed-selection.json'),
                   '--preparation', str(preparation), '--output', str(mixed_output),
                   '--no-user-wait', '--target-dram-fraction', '.9', '--freeze-page-samples']
        with mixed_log.open('w') as stream:
            child = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT)
            update(mixed_pid=child.pid, mixed_log=str(mixed_log))
            code = child.wait()
        if code:
            raise RuntimeError(f'Mixed cohort exited {code}; see {mixed_log}')
        mixed = read(root / 'mixed-selection.json')
        expected = [session for sessions in mixed.values() for session in sessions]
        state['accepted_runs']['mixed'] = validate(mixed_output / 'summary.json', expected)
        plan = read(preparation / 'mixed-plan.json')
        update(status='completed',
               actual_peak_host_dram_occupied_fraction=plan['actual_peak_host_dram_occupied_fraction'],
               target_dram_fraction_achieved=plan['target_dram_fraction_achieved'],
               peak_unique_mapped_bytes=plan['peak_unique_mapped_bytes'])
        if not state['target_dram_fraction_achieved']:
            update(occupancy_note='The 30 distinct sessions completed but did not reach 90% host DRAM occupancy. No repeats or artificial padding were added.')
    except BaseException as exc:
        update(status='failed', error=str(exc), traceback=traceback.format_exc())
        raise


if __name__ == '__main__':
    main()
