"""Preload a separate tmpfs Docker store and run a strictly DRAM-backed study."""
import argparse
import hashlib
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
    parser.add_argument('--namespace', required=True)
    args = parser.parse_args()
    root, study = args.ram_root.resolve(), args.study.resolve()
    reports = study / 'dram-only'
    reports.mkdir(exist_ok=True)
    state = dict(status='verifying-ram-runtime', bootstrap_pid=os.getpid(), ram_root=str(root))
    def update(**fields):
        state.update(fields)
        save(reports / 'status.json', state)
    original = ['docker', '--host', 'unix:///var/run/docker.sock']
    target = ['docker', '--host', 'unix://' + str(root / 'control/docker.sock')]
    try:
        info = json.loads(subprocess.check_output(target + ['info', '--format', '{{json .}}'], text=True))
        filesystem = subprocess.check_output(['findmnt', '-n', '-o', 'FSTYPE', '-T', info['DockerRootDir']], text=True).strip()
        if filesystem != 'tmpfs' or Path(info['DockerRootDir']).resolve() != root / 'data':
            raise ValueError('Docker storage is not on the dedicated DRAM filesystem')
        if info['Driver'] != 'overlay2':
            raise ValueError('expected layered overlay2 on tmpfs')
        swap = next(line for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('SwapTotal:'))
        if int(swap.split()[1]):
            raise ValueError('swap must be disabled for a DRAM-only study')
        save(reports / 'docker-info.json', info)
        selection = json.loads((study / 'mixed-selection.json').read_text())
        fixtures = json.loads((study / 'mixed-run-final-preparation/mixed-fixtures.json').read_text())
        references = {config['image'] for config in fixtures.values()}
        for config in fixtures.values():
            if config.get('service_plan'):
                references.update(s['image'] for s in json.loads(Path(config['service_plan']).read_text())['services'].values())
        originals = {reference: json.loads(subprocess.check_output(original + ['image', 'inspect', reference], text=True))[0]
                     for reference in sorted(references)}
        image_ids = {reference: row['Id'] for reference, row in originals.items()}
        save(reports / 'image-identities.json', image_ids)
        update(status='preloading-images-into-dram', images=len(set(image_ids.values())), filesystem='tmpfs', swap_bytes=0)
        def normalized(config):
            return {key:value for key,value in config.items() if value is not None and value != ''
                    and value != [] and value != {} and value is not False}
        def loaded():
            identifiers = subprocess.check_output(target + ['image','ls','-aq','--no-trunc'],text=True).split()
            return json.loads(subprocess.check_output(target + ['image','inspect',*identifiers],text=True)) if identifiers else []
        def matches(source, candidate):
            return (source['RootFS'] == candidate['RootFS'] and source['Architecture'] == candidate['Architecture']
                    and source['Os'] == candidate['Os'] and normalized(source['Config']) == normalized(candidate['Config']))
        candidates = loaded()
        missing = sorted({row['Id'] for row in originals.values() if not any(matches(row,c) for c in candidates)})
        if missing:
            with (root / 'reports/image-loading.log').open('a') as log:
                producer = subprocess.Popen(original + ['image', 'save', *missing], stdout=subprocess.PIPE, stderr=log)
                consumer = subprocess.Popen(target + ['image', 'load', '--quiet'], stdin=producer.stdout, stdout=log, stderr=subprocess.STDOUT)
                producer.stdout.close()
                consumed, produced = consumer.wait(), producer.wait()
                if consumed or produced:
                    raise RuntimeError(f'Image stream failed: save={produced}, load={consumed}')
            candidates = loaded()
        mapping = {}
        for reference, source in originals.items():
            verified = [candidate for candidate in candidates if matches(source,candidate)]
            if len(verified) != 1:
                raise ValueError(f'{reference}: no unique matching layer/config identity in RAM store')
            image_ids[reference] = verified[0]['Id']
            mapping[reference] = dict(original_id=source['Id'], ram_config_id=verified[0]['Id'],
                                      rootfs_layer_digests=source['RootFS']['Layers'], runtime_config_verified=True)
        save(reports/'verified-image-mapping.json',mapping)
        update(status='copying-sandbox-inputs-into-dram')
        inputs = root / 'inputs'
        inputs.mkdir(exist_ok=True)
        mirrored = {}
        def mirror(source):
            source = Path(source).resolve(strict=True)
            if source not in mirrored:
                destination = inputs / (hashlib.sha256(str(source).encode()).hexdigest()[:20] + '-' + source.name)
                if source.is_dir():
                    shutil.copytree(source, destination, symlinks=False)
                else:
                    shutil.copy2(source, destination)
                mirrored[source] = destination
            return str(mirrored[source])
        for session, config in fixtures.items():
            config['recorded_image_reference'] = config['image']
            config['image'] = image_ids[config['image']]
            config['files'] = {target: mirror(source) for target, source in config.get('files', {}).items()}
            if config.get('service_plan'):
                plan = json.loads(Path(config['service_plan']).read_text())
                for service in plan['services'].values():
                    service['image'] = image_ids[service['image']]
                destination = inputs / (hashlib.sha256(session.encode()).hexdigest() + '-services.json')
                save(destination, plan)
                config['service_plan'] = str(destination)
        catalog_source = study.parent.parent / 'traces/results-inference-catalog'
        inventory = json.loads((catalog_source / 'inventory.json').read_text())
        wanted = {s for sessions in selection.values() for s in sessions}
        inventory = [row for row in inventory if row['session'] in wanted]
        if len(inventory) != len(wanted):
            raise ValueError('recorded session inventory is incomplete')
        catalog = root / 'catalog'
        catalog.mkdir(exist_ok=True)
        for row in inventory:
            destination = catalog / row['manifest']
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(catalog_source / row['manifest'], destination)
        save(catalog / 'inventory.json', inventory)
        save(root / 'control/fixtures.json', fixtures)
        save(root / 'control/selection.json', selection)
        scripts = Path(__file__).resolve().parent
        for path in scripts.glob('*.py'):
            shutil.copy2(path, root / 'code' / path.name)
        save(reports / 'input-mirrors.json', {str(k): str(v) for k,v in mirrored.items()})
        env = {**os.environ, 'RESULTS_DOCKER_HOST': 'unix://' + str(root / 'control/docker.sock'),
               'TMPDIR': str(root / 'tmp'), 'DOCKER_TMPDIR': str(root / 'tmp')}
        command = ['nsenter', '--net=/run/netns/' + args.namespace, sys.executable, '-B',
                   str(root / 'code/run_results_container_pressure.py'), '--catalog', str(catalog),
                   '--fixtures', str(root / 'control/fixtures.json'), '--selection', str(root / 'control/selection.json'),
                   '--output', str(root / 'pressure'), '--initial', '128', '--max-sessions', '12288',
                   '--launch-workers', '16', '--warmup-seconds', '90', '--target', '.9',
                   '--require-ram-storage', str(root)]
        with (root / 'reports/pressure.log').open('w') as log:
            child = subprocess.Popen(command, cwd=root / 'code', env=env, stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=subprocess.STDOUT)
            update(status='starting-dram-only-ramp', pressure_pid=child.pid, command=command)
            while child.poll() is None:
                status_path = root / 'pressure/status.json'
                if status_path.exists():
                    progress = json.loads(status_path.read_text())
                    update(**progress, storage_protocol='all sandbox layers and inputs on tmpfs; swap disabled')
                time.sleep(10)
            code = child.returncode
        for name in ('status.json','summary.json','memory.jsonl'):
            source = root / 'pressure' / name
            if source.exists():
                shutil.copy2(source, reports / name)
        shutil.copy2(root / 'reports/pressure.log', reports / 'pressure.log')
        if code:
            update(status='failed', error=f'DRAM pressure run exited {code}; see pressure.log')
            return code
        update(status='completed', storage_protocol='all sandbox layers and inputs on tmpfs; swap disabled')
        return 0
    except BaseException as exc:
        update(status='failed', error=str(exc))
        raise


if __name__ == '__main__':
    raise SystemExit(main())
