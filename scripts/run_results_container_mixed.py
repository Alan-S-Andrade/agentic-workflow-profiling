"""Prepare or run an explicit mixed-workload cohort using the normal container runner."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from run_results_container_flood import drop_host_caches, fixture_path
from run_results_container_replay import load_sessions, prepare_runtime, prepare_services


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, required=True)
    parser.add_argument('--fixtures-dir', type=Path, required=True)
    parser.add_argument('--selection', type=Path, required=True)
    parser.add_argument('--preparation', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--check-only', action='store_true')
    parser.add_argument('--freeze-page-samples', action='store_true')
    parser.add_argument('--no-user-wait', action='store_true', help='omit synthetic follow-up waits')
    parser.add_argument('--target-dram-fraction', type=float, default=.9)
    args = parser.parse_args()
    if not 0 < args.target_dram_fraction < 1:
        parser.error('target DRAM fraction must be between zero and one')
    selection = json.loads(args.selection.read_text())
    if not isinstance(selection, dict) or len(selection) < 2:
        parser.error('select at least two workloads')
    fixtures, sources, blocked, images = {}, {}, {}, {}
    for workload, requested in selection.items():
        if (not isinstance(requested, list) or not requested or
                not all(isinstance(session, str) for session in requested) or
                len(requested) != len(set(requested))):
            parser.error(f'{workload}: select distinct sessions')
        fixture = fixture_path(args.fixtures_dir, workload)
        try:
            sessions = load_sessions(SimpleNamespace(catalog=args.catalog, workload=workload,
                                                      fixtures=fixture, session=requested))
        except (OSError, ValueError, KeyError) as exc:
            blocked[workload] = str(exc)
            continue
        for session, (source, manifest, runtime) in sessions.items():
            try:
                image, _, config, _ = prepare_runtime(runtime, fixture, images)
                if not config.get('adapter') and workload != 'mini-swe-agent':
                    raise ValueError('missing stateful tool adapter')
                prepare_services(runtime, fixture, images)
                base = fixture.parent if fixture else Path.cwd()
                runtime = {**runtime, 'image': image, 'files': {
                    target: str((base / path).resolve()) for target, path in runtime.get('files', {}).items()}}
                if runtime.get('service_plan'):
                    runtime['service_plan'] = str((base / runtime['service_plan']).resolve())
                fixtures[session] = runtime
                sources[session] = str(source.resolve())
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
                blocked[session] = str(exc)
    args.preparation.mkdir(parents=True, exist_ok=True)
    plan = dict(selection=selection, distinct_sessions=sum(map(len, selection.values())),
                ready=len(fixtures), blocked=blocked, target_dram_fraction=args.target_dram_fraction,
                repeats=False, inference='trace-backed; original identities and timings',
                sources=sources, cold_start=True, user_wait=not args.no_user_wait)
    plan_path = args.preparation / 'mixed-plan.json'
    plan_path.write_text(json.dumps(plan, indent=2) + '\n')
    merged = args.preparation / 'mixed-fixtures.json'
    merged.write_text(json.dumps(fixtures, indent=2) + '\n')
    print(json.dumps(plan, indent=2), flush=True)
    if blocked or args.check_only:
        return int(bool(blocked))
    if args.output is None or args.output.exists():
        parser.error('use --output with a fresh run directory')
    command = [sys.executable, '-B', str(Path(__file__).with_name('run_results_container_replay.py')),
               '--catalog', str(args.catalog.resolve()), '--workload', 'mixed', '--fixtures', str(merged.resolve()),
               '--output', str(args.output.resolve()), '--flood', '--page-sharing-seconds', '15', '--page-attribution']
    if args.no_user_wait:
        command.append('--no-user-wait')
    if args.freeze_page_samples:
        command.append('--freeze-page-samples')
    plan['freeze_page_samples'] = args.freeze_page_samples
    for sessions in selection.values():
        for session in sessions:
            command.extend(('--session', session))
    with ExitStack() as stack:
        scratch = stack.enter_context(TemporaryDirectory(prefix='results-container-mixed-', dir='/tmp'))
        plan['cache_reset'] = drop_host_caches()
        plan['status'] = 'running'
        plan_path.write_text(json.dumps(plan, indent=2) + '\n')
        status = subprocess.call(command, env={**os.environ, 'TMPDIR': scratch, 'TMP': scratch, 'TEMP': scratch})
        plan.update(status='completed' if status == 0 else 'failed', returncode=status)
        summary_path = args.output / 'summary.json'
        if summary_path.is_file():
            summary = json.loads(summary_path.read_text())
            peak = summary.get('peak_host_dram_occupied_fraction')
            plan['actual_peak_host_dram_occupied_fraction'] = peak
            plan['target_dram_fraction_achieved'] = peak is not None and peak >= args.target_dram_fraction
            plan['peak_unique_mapped_bytes'] = summary.get('physical_page_peaks', {}).get(
                'unique_mapped_pages', 0) * summary.get('page_size_bytes', 4096)
        plan_path.write_text(json.dumps(plan, indent=2) + '\n')
        return status


if __name__ == '__main__':
    raise SystemExit(main())
