#!/usr/bin/env python3
"""Derive content/origin/privacy breakdowns from completed baseline searches."""
import argparse
from collections import Counter
import gzip
import json
from pathlib import Path
import sqlite3


def synthesize(root):
    result = {'page_bytes': 4096, 'checkpoint': 'finished', 'cohorts': {},
              'limitations': ['SHA-256 equivalence, not retained byte-by-byte verification',
                              'Origin is the guest VMA path, not per-page physical backing or dirty/COW state',
                              'Kernel/free guest RAM and RAM disks are not content-searched',
                              'Final checkpoints omit exited tool processes and include replay infrastructure']}
    for report_file in sorted((root/'intra-workload').glob('*/report.json')) + [root/'inter-workload/report.json']:
        report = json.loads(report_file.read_text())
        kind = report['kind']
        db = sqlite3.connect(f'file:{report_file.with_name("pages.sqlite")}?mode=ro', uri=True)
        predicate = 'm.sessions>1' if kind == 'within' else 'm.workloads>1'
        groups = {h: {'copies': n, 'sessions': s, 'workloads': w,
                       'duplicate_bytes': (n-mx if kind == 'within' else n-wmx)*4096,
                       'types': set()}
                  for h,n,s,w,mx,wmx in db.execute(f'''SELECT m.hash,m.copies,m.sessions,m.workloads,
                      m.max_session_copies,w.max_copies FROM matches m JOIN max_workload_copies w
                      USING(checkpoint,hash) WHERE m.checkpoint='finished' AND {predicate}''')}
        frame_count, zero_count = db.execute("SELECT COUNT(*),SUM(zero) FROM frames WHERE checkpoint='finished'").fetchone()
        rollup = Counter()
        permissions = Counter()
        libraries = {}
        process_names = Counter()
        private_copies = writable_private_copies = seen = 0
        captures = []
        for sid, file in db.execute("SELECT s.session,n.source FROM snapshots n JOIN sessions s ON s.id=n.session WHERE checkpoint='finished'"):
            sample = json.loads(gzip.decompress(Path(file).read_bytes()))
            captures.append({'session': sid, 'processes': [{'pid': p['pid'], 'comm': p['comm']}
                                                          for p in sample['processes']]})
            for process in sample['processes']:
                rollup.update(process['memory'])
                process_names[process['comm']] += 1
            for page in sample['pages'].values():
                h = bytes.fromhex(page['sha256'])
                if h not in groups:
                    continue
                seen += 1
                origins = page['origins']
                flags = {o[3] for o in origins}
                permissions['+'.join(sorted(flags))] += 1
                private_copies += all(f.endswith('p') for f in flags)
                writable_private_copies += any(f.startswith('rw') and f.endswith('p') for f in flags)
                for _, path, _, _ in origins:
                    category = ('file_origin' if path.startswith('/') else
                                'anonymous_vma' if path in ('[heap]','[anonymous]','[stack]') or path.startswith('[anon:')
                                else 'special')
                    groups[h]['types'].add(category)
                for name in {Path(o[1]).name for o in origins if o[1].startswith('/')}:
                    library = libraries.setdefault(name, {'hashes': set(), 'copies': 0})
                    library['hashes'].add(h)
                    library['copies'] += 1
        breakdown = {}
        for group in groups.values():
            category = next(iter(group['types'])) if len(group['types']) == 1 else 'mixed_origins'
            item = breakdown.setdefault(category, {'contents': 0, 'frame_copies': 0, 'duplicate_bytes': 0})
            item['contents'] += 1
            item['frame_copies'] += group['copies']
            item['duplicate_bytes'] += group['duplicate_bytes']
        final = report['checkpoints']['finished']
        total = final['between_session_multiset_duplicate_bytes' if kind == 'within' else 'between_workload_multiset_duplicate_bytes']
        assert sum(g['duplicate_bytes'] for g in breakdown.values()) == total
        assert seen == final['eligible_frame_copies']
        derived = {'kind': kind, 'sessions': len(report['selected_sessions']),
                   'resident_userspace_frame_bytes': frame_count*4096,
                   'nonzero_resident_userspace_frame_bytes': (frame_count-zero_count)*4096,
                   'zero_bytes_excluded': zero_count*4096, 'duplicate_bytes': total,
                   'categories': breakdown, 'eligible_frame_copies': seen,
                   'eligible_frame_copies_all_private_vmas': private_copies,
                   'eligible_frame_copies_any_writable_private_vma': writable_private_copies,
                   'mapping_permissions_frame_copies': dict(permissions),
                   'guest_process_rollup_sums_bytes': dict(rollup), 'process_names': dict(process_names),
                   'captures': captures,
                   'library_families': [{'name': k, 'matching_contents': len(v['hashes']),
                                         'eligible_frame_copy_bytes': v['copies']*4096}
                                        for k,v in sorted(libraries.items(), key=lambda kv: len(kv[1]['hashes']), reverse=True)],
                   'source_report': str(report_file.resolve())}
        if kind == 'inter':
            derived['incremental_after_ideal_intra_bytes'] = final['additional_cross_workload_bytes_after_ideal_within_workload_dedup']
            examples = []
            for family in ('libc.so.6','libcrypto.so.3','libm.so.6','libpython3.12.so.1.0','libstdc++.so.6.0.33'):
                found = db.execute('''SELECT f.hash,COUNT(DISTINCT s.workload),COUNT(DISTINCT f.session)
                  FROM frames f JOIN sessions s ON s.id=f.session JOIN matches m USING(checkpoint,hash)
                  WHERE f.checkpoint='finished' AND f.zero=0 AND m.workloads>1 AND f.path LIKE ?
                  GROUP BY f.hash ORDER BY COUNT(DISTINCT s.workload) DESC,COUNT(DISTINCT f.session) DESC LIMIT 1''',
                                   ('%/'+family,)).fetchone()
                if not found:
                    continue
                h, workloads, sessions = found
                locations = db.execute('''SELECT s.workload,f.path,f.file_offset,COUNT(DISTINCT f.session)
                    FROM frames f JOIN sessions s ON s.id=f.session WHERE f.checkpoint='finished' AND f.hash=?
                    GROUP BY s.workload,f.path,f.file_offset ORDER BY s.workload,f.path,f.file_offset''', (h,)).fetchall()
                examples.append({'family': family, 'sha256': h.hex(), 'workloads': workloads, 'sessions': sessions,
                                 'origins': [{'workload': w, 'path': p, 'offset_bytes': o, 'sessions': n}
                                             for w,p,o,n in locations]})
            derived['exact_page_fingerprint_examples'] = examples
        result['cohorts'][report_file.parent.name] = derived
        db.close()
        print(report_file.parent.name, round(total/1024**2, 3), 'MiB', flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parent/'container-study-20261210/paired-microvm/dedup-sequence-02')
    args = parser.parse_args()
    data = synthesize(args.root)
    out = args.root/'content-synthesis.json'
    temporary = out.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2)+'\n')
    temporary.replace(out)
    print(out, flush=True)


if __name__ == '__main__':
    main()
