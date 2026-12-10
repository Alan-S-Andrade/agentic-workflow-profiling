#!/usr/bin/env python3
"""Index baseline page fingerprints and search distinct-session duplication.

Guest PFNs are namespaced by session. SHA-256 equality is potential content
reuse, not proof of physical sharing or measured memory savings.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3


def search(cohort, output, kind):
    summary = json.loads((cohort / 'summary.json').read_text())
    if summary['status'] != 'completed' or summary['policy'] != 'private':
        raise ValueError('search requires a complete private-memory baseline cohort')
    sessions = json.loads((cohort / 'cohort.json').read_text())
    names = [s['session'] for s in sessions]
    if len(names) != len(set(names)) or len(names) != summary['selected_sessions']:
        raise ValueError('cohort must contain all selected distinct sessions')
    workloads = {s['workload'] for s in sessions}
    if kind == 'within' and len(workloads) != 1:
        raise ValueError('within-workload search requires one workload')
    if kind == 'inter' and len(workloads) < 2:
        raise ValueError('inter-workload search requires multiple workloads')
    output.mkdir(parents=True, exist_ok=False)
    partial = output / 'pages.sqlite.partial'
    db = sqlite3.connect(partial)
    db.executescript('''
      PRAGMA journal_mode=OFF;
      PRAGMA synchronous=OFF;
      PRAGMA temp_store=MEMORY;
      CREATE TABLE sessions(id INTEGER PRIMARY KEY, session TEXT UNIQUE, workload TEXT);
      CREATE TABLE snapshots(checkpoint TEXT, session INTEGER, source TEXT, sha256 TEXT,
                             pause_seconds REAL, capture_errors INTEGER);
      CREATE TABLE frames(checkpoint TEXT, hash BLOB, session INTEGER, guest_pfn INTEGER,
                          zero INTEGER, origin_kind TEXT, path TEXT, file_offset INTEGER);
    ''')
    try:
        for number, session in enumerate(sessions):
            db.execute('INSERT INTO sessions VALUES(?,?,?)', (number, session['session'], session['workload']))
            source = cohort / session['key'] / 'page-snapshots'
            for file in sorted(source.glob('*.gz')):
                packed = file.read_bytes()
                sample = json.loads(gzip.decompress(packed))
                label = sample['label']
                db.execute('INSERT INTO snapshots VALUES(?,?,?,?,?,?)',
                           (label, number, str(file.resolve()), hashlib.sha256(packed).hexdigest(),
                            sample['capture_seconds'], len(sample['errors'])))
                batch = []
                for pfn, page in sample['pages'].items():
                    origins = page['origins']
                    files = [origin for origin in origins if origin[1].startswith('/')]
                    origin = files[0] if files else origins[0]
                    path, offset = origin[1:3]
                    category = 'file' if files else 'anonymous_or_special'
                    batch.append((label, bytes.fromhex(page['sha256']), number, int(pfn),
                                  int(page['zero']), category, path, offset))
                    if len(batch) >= 10000:
                        db.executemany('INSERT INTO frames VALUES(?,?,?,?,?,?,?,?)', batch)
                        batch.clear()
                db.executemany('INSERT INTO frames VALUES(?,?,?,?,?,?,?,?)', batch)
                db.commit()
        db.executescript('''
          CREATE INDEX content_lookup ON frames(checkpoint,hash,session);
          CREATE TABLE session_copies AS
            SELECT f.checkpoint,f.hash,f.session,s.workload,COUNT(*) AS copies
            FROM frames f JOIN sessions s ON s.id=f.session WHERE f.zero=0
            GROUP BY f.checkpoint,f.hash,f.session;
          CREATE TABLE matches AS
            SELECT checkpoint,hash,SUM(copies) AS copies,COUNT(*) AS sessions,
                   COUNT(DISTINCT workload) AS workloads,MAX(copies) AS max_session_copies
            FROM session_copies GROUP BY checkpoint,hash;
          CREATE UNIQUE INDEX match_lookup ON matches(checkpoint,hash);
          CREATE TABLE workload_copies AS
            SELECT checkpoint,hash,workload,SUM(copies) AS copies
            FROM session_copies GROUP BY checkpoint,hash,workload;
          CREATE TABLE max_workload_copies AS
            SELECT checkpoint,hash,MAX(copies) AS max_copies
            FROM workload_copies GROUP BY checkpoint,hash;
          CREATE UNIQUE INDEX workload_lookup ON max_workload_copies(checkpoint,hash);
        ''')
        checkpoints = {}
        predicate = 'm.sessions>1' if kind == 'within' else 'm.workloads>1'
        for label, count, errors, pause in db.execute('''
                SELECT checkpoint,COUNT(DISTINCT session),SUM(capture_errors),SUM(pause_seconds)
                FROM snapshots GROUP BY checkpoint''').fetchall():
            eligible = db.execute(f'''SELECT COUNT(*),COALESCE(SUM(m.copies),0),
                COALESCE(SUM(m.copies-1),0),COALESCE(SUM(m.copies-m.max_session_copies),0),
                COALESCE(SUM(m.workloads-1),0),COALESCE(SUM(m.copies-w.max_copies),0)
                FROM matches m JOIN max_workload_copies w USING(checkpoint,hash)
                WHERE m.checkpoint=? AND {predicate}''', (label,)).fetchone()
            zero = db.execute('SELECT COUNT(*) FROM frames WHERE checkpoint=? AND zero=1', (label,)).fetchone()[0]
            top = db.execute(f'''SELECT hex(m.hash),m.copies,m.sessions,m.workloads
                FROM matches m WHERE m.checkpoint=? AND {predicate}
                ORDER BY m.copies DESC LIMIT 100''', (label,)).fetchall()
            origins = db.execute(f'''SELECT f.origin_kind,f.path,COUNT(*),COUNT(DISTINCT f.hash)
                FROM frames f JOIN matches m USING(checkpoint,hash)
                WHERE f.checkpoint=? AND f.zero=0 AND {predicate}
                GROUP BY f.origin_kind,f.path ORDER BY COUNT(*) DESC''', (label,)).fetchall()
            checkpoints[label] = {
                'sessions_observed': count, 'selected_sessions': len(sessions),
                'full_cohort': count == len(sessions), 'capture_errors': errors,
                'total_capture_pause_seconds': pause, 'zero_frames_excluded': zero,
                'matching_nonzero_contents': eligible[0], 'eligible_frame_copies': eligible[1],
                'potential_global_merge_bytes_for_eligible_contents': eligible[2]*4096,
                'between_session_multiset_duplicate_bytes': eligible[3]*4096,
                'additional_cross_workload_bytes_after_ideal_within_workload_dedup': eligible[4]*4096 if kind == 'inter' else 0,
                'between_workload_multiset_duplicate_bytes': eligible[5]*4096 if kind == 'inter' else 0,
                'top_contents': [dict(sha256=h.lower(), frame_copies=n, sessions=s, workloads=w) for h,n,s,w in top],
                'primary_origins': [dict(kind=k, path=p, eligible_frame_copy_bytes=n*4096,
                                         matching_contents=c) for k,p,n,c in origins],
            }
        for label in ('ready', 'finished'):
            if label not in checkpoints or not checkpoints[label]['full_cohort']:
                raise ValueError(f'missing complete {label} checkpoint')
        db.commit()
    finally:
        db.close()
    partial.replace(output / 'pages.sqlite')
    report = {'status': 'completed', 'kind': kind, 'cohort': str(cohort.resolve()),
              'selected_sessions': names, 'workloads': sorted(workloads), 'page_size': 4096,
              'checkpoints': checkpoints,
              'scope': 'resident guest userspace including service processes; kernel/free guest RAM and private RAM disks are not content-searched',
              'meaning': 'SHA-256 matches are potential content reuse, not achieved savings; no deduplication is enabled by this search',
              'multiset_definition': 'sum of copies minus largest owner copy count; owner=session or workload as labeled',
              'global_merge_definition': 'copies minus one for eligible contents; includes repeated copies within an owner',
              'origins': 'one primary origin indexed per guest PFN; all alias origins remain in source compressed snapshots',
              'time_alignment': 'per-trace semantic checkpoints; incomplete later-turn checkpoints are labeled'}
    (output / 'report.json').write_text(json.dumps(report, indent=2)+'\n')
    print(f'{kind}: searched {len(sessions)} distinct sessions; {output / "report.json"}', flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cohort', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--kind', choices=('within','inter'), required=True)
    args = parser.parse_args()
    search(args.cohort, args.output, args.kind)


if __name__ == '__main__':
    main()
