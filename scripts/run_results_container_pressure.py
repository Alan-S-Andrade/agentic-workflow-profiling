"""Ramp isolated trace-backed session replicas toward a measured DRAM target.

Completed contexts remain resident until measurement, then finish normally.
Every replica keeps its source recording identity; no memory padding is used.
"""
import argparse
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import signal
import threading
import time
from types import SimpleNamespace
import uuid

import run_results_container_replay as replay
from run_results_container_flood import drop_host_caches
from serve_results_microvm_inference import InferenceHandler, InferenceServer


def host_memory():
    fields = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        key, _, value = line.partition(':')
        if key in ('MemTotal', 'MemAvailable'):
            fields[key] = int(value.split()[0]) * 1024
    fields['occupied_fraction'] = 1 - fields['MemAvailable'] / fields['MemTotal']
    return fields


def save(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


class PressureHandler(InferenceHandler):
    def do_POST(self):
        if self.path != '/v1/resident':
            return super().do_POST()
        try:
            size = int(self.headers['Content-Length'])
            if not 0 < size < 16384:
                raise ValueError('invalid request size')
            body = json.loads(self.rfile.read(size))
            source = self.server.workflows[body['session']]
            if source[0] != body['trace_id']:
                raise ValueError('incorrect trace revision')
        except (KeyError, ValueError, TypeError):
            return self.send_json(400, {'error': 'unknown execution or trace identity'})
        with self.server.resident_lock:
            self.server.resident.add(body['session'])
        self.send_json(200, {'ok': True})


class PressureSession(replay.Session):
    def launch(self, *args):
        super().launch(*args)
        if getattr(self, 'bridge_name', None):
            row, = json.loads(replay.docker('inspect', self.container_id))
            endpoint = row['NetworkSettings']['Networks'][args[0]]
            import subprocess
            subprocess.run(['ip','neigh','replace',endpoint['IPAddress'],'lladdr',endpoint['MacAddress'],
                            'nud','permanent','dev',self.bridge_name],check=True)
        if getattr(self, 'storage_verifier', None):
            self.storage_evidence = self.storage_verifier.containers([self.container_id, *self.service_ids])

    def start_services(self):
        # Periodic Docker health probes can be killed externally while a cgroup
        # is frozen. Probe readiness explicitly once, then keep snapshots stable.
        probes = {}
        for name, spec in self.services.items():
            spec['logging'] = {'driver': 'json-file', 'options': {'max-size':'10m', 'max-file':'2'}}
            test = spec.get('healthcheck', {}).get('test')
            if test:
                probes[name] = test[1:] if test[0] == 'CMD' else ['/bin/sh', '-c', test[1]]
            spec['healthcheck'] = {'disable': True}
        super().start_services()
        rows = json.loads(replay.docker('inspect', *self.service_ids))
        for row in rows:
            name = row['Config']['Labels']['com.docker.compose.service']
            if name not in probes:
                continue
            deadline = time.monotonic() + 90
            while True:
                if replay.docker('exec', row['Id'], *probes[name], check=False).returncode == 0:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(f'{name}: service readiness probe exceeded 90 seconds')
                time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, required=True)
    parser.add_argument('--fixtures', type=Path, required=True)
    parser.add_argument('--selection', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--initial', type=int, default=128)
    parser.add_argument('--max-sessions', type=int, default=12288)
    parser.add_argument('--launch-workers', type=int, default=8)
    parser.add_argument('--warmup-seconds', type=float, default=90)
    parser.add_argument('--target', type=float, default=.9)
    parser.add_argument('--reserve-gib', type=float, default=20)
    parser.add_argument('--deadline-hours', type=float, default=12)
    parser.add_argument('--calibration-only', action='store_true', help='measure the initial population, then release retained contexts')
    parser.add_argument('--require-ram-storage', type=Path, help='reject any disk-backed sandbox storage or bind mounts')
    parser.add_argument('--network-shard-size', type=int, default=128)
    args = parser.parse_args()
    if (not 0 < args.initial <= args.max_sessions or not 0 < args.target <= .9 or args.launch_workers < 1
            or not 1 <= args.network_shard_size <= 200):
        parser.error('invalid population, target or worker count')
    output = args.output.resolve()
    if output.exists():
        parser.error('output must be fresh')
    output.mkdir(parents=True)
    replay.DOCKER_TIMEOUT = 300
    storage_verifier = None
    if args.require_ram_storage:
        from results_container_storage import RamStorageVerifier, require_tmpfs
        storage_verifier = RamStorageVerifier(args.require_ram_storage, replay.docker)
        for path in (args.catalog, args.fixtures, args.selection, output, Path(__file__)):
            require_tmpfs(path)
        if Path('/proc/self/ns/net').stat().st_ino == Path('/proc/1/ns/net').stat().st_ino:
            raise ValueError('sharded RAM pressure study must use its isolated network namespace')
    selection = json.loads(args.selection.read_text())
    requested = [session for sessions in selection.values() for session in sessions]
    sources = replay.load_sessions(SimpleNamespace(catalog=args.catalog, workload='mixed',
                                                  fixtures=args.fixtures, session=requested))
    images, prepared, source_names = {}, {}, {}
    for source, (path, manifest, runtime) in sources.items():
        image, python, config, mounts = replay.prepare_runtime(runtime, args.fixtures, images)
        services = replay.prepare_services(runtime, args.fixtures, images)
        prepared[source] = (manifest, image, python, config, mounts, services)
        source_names.setdefault(manifest['workload'], deque()).append(source)
    subnets = deque(map(str, replay.service_subnets(min(3072, args.max_sessions))))
    prefix = 'results-pressure-' + uuid.uuid4().hex[:10]
    network = prefix + '-net'
    control = output / 'control'
    control.mkdir()
    gate = output / 'start-gate'
    gate.mkdir()
    status_path = output / 'status.json'
    report = dict(status='starting', selected_sessions=[], sessions={}, full_cohort={
        'complete_memory_samples': 0, 'complete_page_samples': 0}, simultaneous_peaks={},
        peak_observed_containers=0, physical_page_peaks={}, peak_page_sample_containers=0,
        page_size_bytes=os.sysconf('SC_PAGE_SIZE'), page_attribution=True,
        replicas=True, retain_completed_contexts=True, target=args.target,
        network_shard_size=args.network_shard_size if args.require_ram_storage else None,
        storage_protocol=storage_verifier.info if storage_verifier else {'backing_filesystem': 'not restricted'},
        target_tolerance=.005, service_readiness='explicit startup probe; periodic probes disabled',
        source_sessions=requested, source_trace_ids={s: sources[s][1]['trace_id'] for s in sources},
        phase_snapshots=[], started_utc=datetime.now(timezone.utc).isoformat())
    active, replica_indices, failures = [], Counter(), []
    started = time.monotonic()
    deadline = started + args.deadline_hours * 3600
    sequence, desired, next_ramp, target_since = 0, args.initial, None, None
    phase_measured = set()
    target_measured = False
    releasing = False
    stage_released = False
    server = None

    def resident_names():
        with server.resident_lock:
            return server.resident.copy()

    def status(phase, **extra):
        resident = resident_names() if server else set()
        filesystem = shutil.disk_usage(output)
        value = dict(status=phase, pid=os.getpid(), elapsed_seconds=time.monotonic() - started,
                     live_sessions=len(active), resident_completed=sum(s.manifest['session'] in resident for s in active),
                     replaying=sum(s.manifest['session'] not in resident for s in active),
                     live_by_workload=dict(Counter(s.manifest['workload'] for s in active)),
                     desired_population=desired, admitted_sessions=sequence, failures=len(failures),
                     memory=host_memory(), filesystem_free_bytes=filesystem.free,
                     filesystem_used_bytes=filesystem.used, filesystem_total_bytes=filesystem.total,
                     ram_storage_verified=storage_verifier is not None,
                     updated_utc=datetime.now(timezone.utc).isoformat(), **extra)
        save(status_path, value)

    def page_sample(label, stream):
        from results_container_pages import PhysicalPages
        ids = [cid for actor in active for cid in (actor.container_id, *actor.service_ids)]
        report['selected_sessions'] = [s.manifest['session'] for s in active]
        status('measuring-frozen-cohort', snapshot_label=label)
        before = report['full_cohort']['complete_page_samples']
        replay.sample_frozen(active, ids, stream, time.monotonic() - started, report,
                             lambda: PhysicalPages(attribute=True))
        complete = report['full_cohort']['complete_page_samples'] > before
        report['phase_snapshots'].append(dict(label=label, sessions=len(active),
                                             complete=complete, memory=host_memory()))
        save(output / 'summary.json', report)
        return complete

    def memory_sample(label, stream):
        ids = [cid for actor in active for cid in (actor.container_id, *actor.service_ids)]
        states = {r['Id']: r['State'] for r in json.loads(replay.docker('inspect', *ids))}
        report['selected_sessions'] = [s.manifest['session'] for s in active]
        replay.sample_batch(active, states, stream, time.monotonic()-started, report, None)
        representatives = {}
        for actor in active:
            representatives.setdefault(actor.manifest['recorded_session'], actor)
        selected_ids = [cid for actor in representatives.values()
                        for cid in (actor.container_id, *actor.service_ids)]
        sizes = json.loads(replay.docker('inspect', '--size', *selected_ids))
        report['phase_snapshots'].append(dict(label=label, sessions=len(active),
            physical_pages_sampled=False, memory=host_memory(),
            disk_free_bytes=shutil.disk_usage(output).free,
            representative_containers=len(sizes),
            representative_writable_bytes=sum(row.get('SizeRw',0) for row in sizes)))
        save(output/'summary.json', report)

    def make_actor():
        nonlocal sequence
        counts = Counter(s.manifest['workload'] for s in active)
        workload = min(source_names, key=lambda w: counts[w])
        names = source_names[workload]
        source = names[0]
        names.rotate(-1)
        manifest, image, python, config, mounts, services = prepared[source]
        sequence += 1
        replica_indices[source] += 1
        alias = source + f'#execution-{sequence:07d}'
        descriptor = dict(session=alias, recorded_session=source, workload=workload,
                          trace_id=manifest['trace_id'], runtime=config, runtime_image_id=image,
                          replica_index=replica_indices[source],
                          disable_periodic_healthchecks=True,
                          log_driver='json-file',
                          retain_until=f'/results-pressure-control/release-{sequence:07d}')
        server.workflows[alias] = server.workflows[source]
        actor = PressureSession(f'{prefix}-{sequence}', descriptor, output / f'session-{sequence:07d}',
            image, python, mounts + replay.mount(control, '/results-pressure-control'),
            sequence, 0, services=deepcopy(services))
        actor.storage_verifier = storage_verifier
        if services:
            if not subnets:
                raise RuntimeError('private sidecar network subnet pool exhausted')
            actor.service_subnet = subnets.popleft()
        return actor

    def cleanup_active():
        (control / 'release-all').touch()
        for actor in active[:]:
            try:
                replay.docker('unpause', actor.container_id, *actor.service_ids, check=False)
                replay.docker('stop', '--time', '2', actor.container_id, check=False)
                report['sessions'][actor.manifest['session']] = actor.collect(None, 'pressure run stopped')
                replay.remove_container(actor)
                active.remove(actor)
            except Exception as exc:
                report.setdefault('cleanup_errors', []).append(str(exc))

    signal.signal(signal.SIGTERM, replay.interrupted)
    from results_container_pages import require_pagemap
    require_pagemap()
    try:
        with ExitStack() as stack, (output / 'memory.jsonl').open('w', buffering=1) as stream:
            networks = {}
            def get_network(index):
                if index not in networks:
                    name = network + f'-{index}'
                    bridge = f'r{prefix[-7:]}n{index}' if args.require_ram_storage else None
                    options = ['--subnet',f'10.224.{index}.0/24','--opt',
                               'com.docker.network.bridge.name='+bridge] if args.require_ram_storage else []
                    replay.docker('network','create','--driver','bridge','--internal',*options,name)
                    info, = json.loads(replay.docker('network','inspect',name))
                    gateway = next(c['Gateway'] for c in info['IPAM']['Config'] if ':' not in c['Gateway'])
                    networks[index] = name, gateway, bridge
                return networks[index]
            def remove_networks():
                for name, _, _ in networks.values():
                    replay.remove_network(name)
            _, gateway, _ = get_network(0)
            stack.callback(remove_networks)
            server = stack.enter_context(InferenceServer(('0.0.0.0' if args.require_ram_storage else gateway, 0),
                                                         [v[0] for v in sources.values()]))
            server.RequestHandlerClass = PressureHandler
            server.resident, server.resident_lock = set(), threading.Lock()
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
            stack.callback(cleanup_active)
            report['cache_reset'] = drop_host_caches()
            save(output / 'summary.json', report)
            with ThreadPoolExecutor(max_workers=args.launch_workers) as pool:
                while True:
                    memory = host_memory()
                    now = time.monotonic()
                    if now > deadline:
                        raise TimeoutError('pressure study deadline reached before completing the target measurement')
                    if shutil.disk_usage(output).free < args.reserve_gib * 1024**3:
                        raise RuntimeError('sandbox filesystem headroom reserve reached; stopped admission')
                    resident = resident_names()
                    if memory['occupied_fraction'] > .92:
                        # Release only completed contexts; never replace real memory with padding.
                        victims = [s for s in active if s.manifest['session'] in resident][:max(1, len(active)//20)]
                        if not victims:
                            raise RuntimeError('memory exceeded 92% without completed contexts available for release')
                        ids = [cid for s in victims for cid in (s.container_id, *s.service_ids)]
                        states = {r['Id']: r['State'] for r in json.loads(replay.docker('inspect', *ids))}
                        replay.sample_batch(victims, states, stream, now - started, report, None)
                        for actor in victims:
                            (control / Path(actor.manifest['retain_until']).name).touch()
                        desired = max(args.initial, len(active) - len(victims))
                    if not releasing and memory['occupied_fraction'] >= args.target - .005:
                        target_since = target_since or now
                        if now - target_since >= 60 and len(resident & {s.manifest['session'] for s in active}) == len(active):
                            target_measured = page_sample('target-pressure', stream)
                            if target_measured:
                                releasing = True
                                (control / 'release-all').touch()
                    else:
                        target_since = None
                    if not releasing and memory['occupied_fraction'] < args.target - .005 and len(active) < desired:
                        count = min(args.launch_workers, desired - len(active))
                        batch = []
                        for _ in range(count):
                            actor = make_actor()
                            shard = (sequence-1)//args.network_shard_size if args.require_ram_storage else 0
                            actor.launch_network, actor.gateway, actor.bridge_name = get_network(shard)
                            active.append(actor)
                            batch.append(actor)
                        futures = {pool.submit(s.launch,s.launch_network,
                                   f'http://{s.gateway}:{server.server_port}/v1/inference',False,gate):s for s in batch}
                        for future in as_completed(futures):
                            future.result()
                            actor = futures[future]
                            if getattr(actor, 'storage_evidence', None):
                                with (output / 'storage-verification.jsonl').open('a') as audit:
                                    audit.write(json.dumps(dict(session=actor.manifest['session'],
                                        containers=actor.storage_evidence)) + '\n')
                        status('staging' if not stage_released else 'ramping')
                        if not stage_released and len(active) >= args.initial:
                            (gate / 'release').touch()
                            stage_released = True
                            next_ramp = time.monotonic() + args.warmup_seconds
                        continue
                    if active:
                        ids = [cid for s in active for cid in (s.container_id, *s.service_ids)]
                        states = {r['Id']: r['State'] for r in json.loads(replay.docker('inspect', *ids))}
                        for actor in active[:]:
                            state = states[actor.container_id]
                            sidecar_failed = any(not states[c]['Running'] for c in actor.service_ids)
                            if not state['Running'] or sidecar_failed:
                                if sidecar_failed and state['Running']:
                                    replay.docker('stop', '--time', '2', actor.container_id)
                                result = actor.collect(state['ExitCode'], 'service exited' if sidecar_failed else None)
                                report['sessions'][actor.manifest['session']] = result
                                if result['returncode'] != 0 or result.get('error'):
                                    failures.append(result)
                                replay.remove_container(actor)
                                if actor.service_subnet:
                                    subnets.append(actor.service_subnet)
                                active.remove(actor)
                                server.workflows.pop(actor.manifest['session'], None)
                        if failures:
                            raise RuntimeError(f'{len(failures)} replica execution failures; see summary.json')
                    if releasing and not active:
                        break
                    if stage_released and not releasing and next_ramp and now >= next_ramp and len(active) >= desired:
                        if args.calibration_only:
                            if not page_sample(f'calibration-{desired}', stream):
                                raise RuntimeError('calibration did not produce a complete physical-page sample')
                            releasing = True
                            (control / 'release-all').touch()
                            continue
                        if desired in (128, 256, 512) and desired not in phase_measured:
                            if desired == 128:
                                page_sample(f'calibration-{desired}', stream)
                            memory_sample(f'calibration-{desired}-memory-and-filesystem', stream)
                            phase_measured.add(desired)
                        occupied = host_memory()['occupied_fraction']
                        if occupied < args.target - .005:
                            if desired >= args.max_sessions:
                                raise RuntimeError('maximum population reached below DRAM target')
                            # Shrink admission batches near the target to avoid overshoot.
                            growth = desired if occupied < .65 else max(8, int(desired * min(.25, (args.target-occupied)/max(occupied,.01))))
                            desired = min(args.max_sessions, desired + growth)
                        next_ramp = time.monotonic() + args.warmup_seconds
                    status('releasing' if releasing else 'observing')
                    save(output / 'summary.json', report)
                    time.sleep(5)
            report.update(status='completed', target_measured=target_measured, calibration_only=args.calibration_only)
    except BaseException as exc:
        report.update(status='failed', error=str(exc))
        raise
    finally:
        cleanup_active()
        save(output / 'summary.json', report)
        status(report['status'], error=report.get('error'))


if __name__ == '__main__':
    main()
