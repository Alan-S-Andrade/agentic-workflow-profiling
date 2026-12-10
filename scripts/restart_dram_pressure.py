"""Restart the already-preloaded DRAM pressure study with sharded networks."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ram-root', type=Path, required=True)
    parser.add_argument('--study', type=Path, required=True)
    args = parser.parse_args()
    root = args.ram_root.resolve()
    report_dir = args.study.resolve() / 'dram-only'
    target = root / 'pressure-sharded'
    if target.exists():
        raise ValueError('pressure-sharded output already exists')
    smoke = json.loads((root / 'network-smoke/summary.json').read_text())
    if smoke['status'] != 'completed' or any(r['returncode'] != 0 or r.get('error') for r in smoke['sessions'].values()):
        raise ValueError('sharded-network smoke check did not pass')
    cmd = ['docker','--host','unix://'+str(root/'control/docker.sock')]
    if subprocess.check_output(cmd+['ps','--filter','label=results.replay=container','-q'],text=True).strip():
        raise ValueError('another replay cohort is still active')
    archive = report_dir / 'pressure-first-attempt'
    archive.mkdir(exist_ok=True)
    for name in ('status.json','summary.json','memory.jsonl'):
        source = root/'pressure'/name
        if source.exists():
            shutil.copy2(source,archive/name)
    command = ['nsenter','--net=/run/netns/results-ram-20261210',sys.executable,'-B',
               str(root/'code/run_results_container_pressure.py'),'--catalog',str(root/'catalog'),
               '--fixtures',str(root/'control/fixtures.json'),'--selection',str(root/'control/selection.json'),
               '--output',str(target),'--initial','1024','--max-sessions','12288','--launch-workers','16',
               '--warmup-seconds','90','--target','.9','--require-ram-storage',str(root),'--network-shard-size','128']
    env={**os.environ,'RESULTS_DOCKER_HOST':'unix://'+str(root/'control/docker.sock'),
         'TMPDIR':str(root/'tmp'),'DOCKER_TMPDIR':str(root/'tmp')}
    with (root/'reports/pressure-sharded.log').open('w') as log:
        child=subprocess.Popen(command,cwd=root/'code',env=env,stdin=subprocess.DEVNULL,
                               stdout=log,stderr=subprocess.STDOUT)
        save(report_dir/'status.json',dict(status='staging-sharded-ramp',pressure_pid=child.pid,
             initial_population=1024,network_shard_size=128,ram_storage_verified=True))
        while child.poll() is None:
            source=target/'status.json'
            if source.exists():
                state=json.loads(source.read_text())
                state.update(storage_protocol='all sandbox layers and inputs on tmpfs; swap disabled',
                             network_shard_size=128,raw_output=str(target))
                save(report_dir/'status.json',state)
            time.sleep(10)
    for name in ('status.json','summary.json','memory.jsonl','storage-verification.jsonl'):
        source=target/name
        if source.exists():
            shutil.copy2(source,report_dir/name)
    shutil.copy2(root/'reports/pressure-sharded.log',report_dir/'pressure-sharded.log')
    if child.returncode:
        state=json.loads((report_dir/'status.json').read_text())
        state.update(status='failed',returncode=child.returncode)
        save(report_dir/'status.json',state)
    return child.returncode


if __name__=='__main__':
    raise SystemExit(main())
