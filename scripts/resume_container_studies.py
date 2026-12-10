"""Recover the finished Terminal batch and durably run its remaining steps."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from finish_container_studies import main as finish, read, save, validate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--study', type=Path, required=True)
    parser.add_argument('--catalog', type=Path, required=True)
    args = parser.parse_args()
    root = args.study.resolve()
    selected = read(root / 'selection.json')
    batch_path = root / 'runs-fixed-terminal/batch-summary.json'
    batch = read(batch_path)
    validate(root / 'runs-fixed-terminal/terminal-bench/summary.json', selected['terminal-bench'])
    batch['workloads']['terminal-bench'].update(status='completed',
        recovery_note='Completion recovered from validated 15-session summary after outer batch process exited.')
    recovery = root / 'enterprise-frozen'
    link = root / 'runs-fixed-terminal/EnterpriseOps-Gym'
    if link.is_symlink() and link.resolve() == (root / 'enterprise-recovery/EnterpriseOps-Gym').resolve():
        link.unlink()
    if link.exists() or link.is_symlink() or recovery.exists():
        raise ValueError('Enterprise recovery output already exists; inspect before retrying')
    link.symlink_to(recovery / 'EnterpriseOps-Gym', target_is_directory=True)
    batch['workloads']['EnterpriseOps-Gym'].update(status='running', recovery_batch=str(recovery))
    save(batch_path, batch)
    command = [sys.executable, '-B', str(Path(__file__).with_name('run_results_container_flood.py')),
               '--workload', 'EnterpriseOps-Gym', '--catalog', str(args.catalog.resolve()),
               '--selection', str(root / 'selection.json'), '--fixtures-dir', str(root / 'cohort-fixtures'),
               '--cold-start', '--require-ready', '--no-user-wait', '--freeze-page-samples', '--output', str(recovery)]
    with (root / 'enterprise-frozen.log').open('w') as log:
        status = subprocess.call(command, stdout=log, stderr=subprocess.STDOUT)
    batch['workloads']['EnterpriseOps-Gym'].update(status='completed' if status == 0 else 'failed', returncode=status)
    save(batch_path, batch)
    if status:
        save(root / 'study-status.json', dict(status='failed', error=f'Enterprise recovery exited {status}',
                                            log=str(root / 'enterprise-frozen.log')))
        return status
    finish()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
