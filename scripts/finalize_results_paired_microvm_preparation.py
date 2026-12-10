#!/usr/bin/env python3
"""Join disk provenance and VM readiness evidence into the frozen study plan."""
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from validate_results_paired_microvm_disks import validate_enterprise_responses

ROOT = Path(__file__).resolve().parent


def main():
    state = ROOT / 'container-study-20261210/paired-microvm'
    catalog = ROOT.parent / 'traces/results-replay-disks-paired-20261210'
    inventory = json.loads((catalog / 'inventory.json').read_text())
    records = {}
    for name in ('validation', 'validation-other'):
        report = state / name / 'report.json'
        if report.exists():
            records.update(json.loads(report.read_text()))
    enterprise_checks = []
    for row in inventory:
        record = records[row['session']]
        if row['status'] != 'built' or record['status'] != 'completed':
            raise RuntimeError(f"disk or VM validation incomplete: {row['session']}")
        if record['disk_sha256'] != row['disk_sha256']:
            raise RuntimeError(f"validation covers a different disk: {row['session']}")
        if row['workload'] == 'EnterpriseOps-Gym':
            check = validate_enterprise_responses(row['session'], Path(record['artifacts']))
            if (not check['exact_seed_context_match'] or not check['action_coverage_complete']
                    or check['unexpected_tool_errors']):
                raise RuntimeError(f"recorded response validation failed: {row['session']}")
            enterprise_checks.append({'session': row['session'], **check})
            record['response_validation'] = check
        row['vm_replay_validation'] = record['mode']
    protocol = json.loads((state / 'protocol.json').read_text())
    indexed = {row['session']: row for row in inventory}
    for session in protocol['sessions']:
        row = indexed.get(session['session'])
        if row:
            disk = (catalog / row['manifest']).with_name('disk.ext4.zst')
            session.update(candidate_disks=[str(disk)], disk_sha256=row['disk_sha256'],
                           disk_validation=row['vm_replay_validation'],
                           vm_validation_artifacts=records[row['session']]['artifacts'])
        if not session['candidate_disks'] or not all(Path(p).is_file() for p in session['candidate_disks']):
            raise RuntimeError(f"selected disk missing: {session['session']}")
    assets = [ROOT / '.tools/cloud-hypervisor', Path('/tmp/results-vm-test-20261207/vmlinuz'),
              Path('/boot/initrd.img-5.15.0-204-generic'), ROOT / 'results_microvm_guest.py',
              ROOT / 'results_microvm_sidecar_adapter.py', ROOT / 'run_results_microvm_replay.py']
    protocol['preparation_asset_sha256'] = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in assets}
    protocol.update(status='selected_disks_present', experiment_status='not_run', missing_disk_sessions=[],
                    preparation_host={'hostname': os.uname().nodename,
                                      'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                                      'updated_utc': datetime.now(timezone.utc).isoformat()},
                    disk_inventory=str(catalog / 'inventory.json'),
                    new_disk_validation={'full_trace': sum(records[r['session']]['mode'] == 'full' for r in inventory),
                                         'first_agent_turn': sum(records[r['session']]['mode'] != 'full' for r in inventory),
                                         'older_existing_disks': 'validation unchanged; see candidate catalogs'},
                    validation_report=str(state / 'readiness.json'))
    for path, data in ((catalog / 'inventory.json', inventory), (state / 'readiness.json', records),
                       (state / 'enterprise-recorded-response-validation.json', enterprise_checks),
                       (state / 'protocol.json', protocol)):
        temporary = path.with_suffix(path.suffix + '.tmp')
        temporary.write_text(json.dumps(data, indent=2) + '\n')
        temporary.replace(path)
    print(f'Prepared {len(inventory)} new disks; {len(protocol["sessions"])} selected sessions have disks.')
    print(f'Enterprise seed/context response checks: {len(enterprise_checks)} passed.')


if __name__ == '__main__':
    main()
