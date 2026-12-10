#!/usr/bin/env python3
"""Compare private RAM-disk bytes and connect runtime bindings to ELF symbols."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import zlib

COMPILER=re.compile(r'^(gcc|g\+\+|cc|c\+\+|clang(?:\+\+)?|cc1(?:plus)?|rustc|go|javac|as|ld|lld|zig)(?:[-.]\d[\w.-]*)?$')


def file_bytes(db,file_id,offset,length):
    result=bytearray();end=offset+length
    for row in db.execute('SELECT offset,valid_bytes,hash,zero FROM file_pages WHERE file=? AND offset>=? AND offset<? ORDER BY offset',
                          (file_id,offset//4096*4096,end)):
        if row['zero']:data=bytes(4096)
        else:
            encoding,payload=db.execute('SELECT encoding,data FROM page_contents WHERE hash=?',(row['hash'],)).fetchone()
            data=zlib.decompress(payload) if encoding=='zlib' else payload
        begin=max(offset,row['offset'])-row['offset'];until=min(end,row['offset']+row['valid_bytes'])-row['offset']
        result.extend(data[begin:until])
    if len(result)!=length:raise ValueError('retained file content has a gap')
    return bytes(result)


def analyze(study,output):
    status=json.loads((study/'status.json').read_text())
    if status['status']!='completed':raise ValueError('all complete cohorts are required before analysis')
    plan=json.loads((study/'run-plan.json').read_text())
    db=sqlite3.connect(study/'ramdisk-content.sqlite');db.row_factory=sqlite3.Row
    for cohort,ids in plan['cohorts']:
        rows=db.execute('SELECT session,status FROM disks WHERE cohort=?',(cohort,)).fetchall()
        if len(rows)!=len(ids) or {r['session'] for r in rows}!=set(ids) or any(r['status']!='completed' for r in rows):
            raise ValueError(f'incomplete or mismatched disk cohort: {cohort}')
    output.mkdir(parents=True,exist_ok=False)
    db.executescript('''
      CREATE INDEX IF NOT EXISTS raw_content_lookup ON raw_pages(hash,disk);
      CREATE INDEX IF NOT EXISTS raw_disk_lookup ON raw_pages(disk,page);
      CREATE INDEX IF NOT EXISTS files_disk_lookup ON files(disk,sha);
      CREATE INDEX IF NOT EXISTS file_sha_lookup ON files(sha);
      CREATE INDEX IF NOT EXISTS file_page_lookup ON file_pages(file,offset);
      CREATE INDEX IF NOT EXISTS paths_file_lookup ON paths(file);
      CREATE INDEX IF NOT EXISTS elf_function_lookup ON functions(elf,file_offset);
      CREATE INDEX IF NOT EXISTS function_content_lookup ON functions(hash,size);
      CREATE INDEX IF NOT EXISTS extent_file_lookup ON extents(file,physical);
      CREATE TABLE IF NOT EXISTS runtime_bindings(cohort TEXT,session TEXT,workload TEXT,pid INTEGER,
        source_sha BLOB,slot INTEGER,kind TEXT,symbol TEXT,source_path TEXT,target_sha BLOB,
        target_offset INTEGER,target_path TEXT,target_address INTEGER);
      CREATE TABLE IF NOT EXISTS runtime_execs(cohort TEXT,session TEXT,workload TEXT,pid INTEGER,
        filename TEXT,exe TEXT,argv_json TEXT,is_compiler INTEGER);
    ''')
    # Ingest observed execution independently of inventory/presence.
    observation_coverage={}
    for cohort,ids in plan['cohorts']:
        for vm in json.loads((study/cohort/'cohort.json').read_text()):
            directory=study/cohort/vm['key'];sid=vm['session'];workload=vm['workload']
            with (directory/'process-events.jsonl').open() as stream:
                for line in stream:
                    event=json.loads(line)
                    if event.get('kind')!='exec':continue
                    filename=event.get('filename','');exe=event.get('exe','')
                    compiler=bool(COMPILER.match(Path(exe or filename).name))
                    db.execute('INSERT INTO runtime_execs VALUES(?,?,?,?,?,?,?,?)',
                               (cohort,sid,workload,event['pid'],filename,exe,json.dumps(event.get('argv',[])),int(compiler)))
            with (directory/'runtime-observations.jsonl').open() as stream:
                for line in stream:
                    event=json.loads(line)
                    if event.get('kind')!='dispatch_binding' or not event.get('target_executable'):continue
                    db.execute('INSERT INTO runtime_bindings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                               (cohort,sid,workload,event['pid'],bytes.fromhex(event['source_sha256']),
                                event['slot_vaddr'],event['slot_kind'],event.get('slot_symbol'),event['source_path'],
                                bytes.fromhex(event['target_sha256']) if event.get('target_sha256') else None,
                                event['target_file_offset'],event['target_path'],event['target_address']))
            profile=json.loads((directory/'process-profile.json').read_text())
            observer=json.loads((directory/'runtime-observer-summary.json').read_text())
            observation_coverage[cohort+'/'+sid]={'exec_lost_notices':profile['lost_event_notices'],**observer}
        db.commit()
    db.executescript('''
      CREATE INDEX binding_sites ON runtime_bindings(cohort,source_sha,slot,target_sha,target_offset);
      CREATE TABLE raw_owner_counts AS SELECT d.cohort,p.hash,d.id AS disk,d.session,d.workload,COUNT(*) copies
        FROM raw_pages p JOIN disks d ON d.id=p.disk WHERE p.zero=0 GROUP BY d.cohort,p.hash,p.disk;
      CREATE TABLE raw_content_groups AS SELECT cohort,hash,SUM(copies) copies,COUNT(*) sessions,
        COUNT(DISTINCT workload) workloads,MAX(copies) max_session_copies
        FROM raw_owner_counts GROUP BY cohort,hash;
      CREATE TABLE raw_workload_max AS SELECT cohort,hash,MAX(copies) max_copies FROM
        (SELECT cohort,hash,workload,SUM(copies) copies FROM raw_owner_counts GROUP BY cohort,hash,workload)
        GROUP BY cohort,hash;
      CREATE INDEX raw_group_lookup ON raw_content_groups(cohort,hash);
      CREATE INDEX raw_workload_lookup ON raw_workload_max(cohort,hash);
    ''')
    reports={}
    for cohort,ids in plan['cohorts']:
        mixed=cohort=='mixed';predicate='g.workloads>1' if mixed else 'g.sessions>1'
        values=db.execute(f'''SELECT COUNT(*) contents,COALESCE(SUM(g.copies),0) copies,
            COALESCE(SUM(g.copies-g.max_session_copies),0)*4096 session_duplicate_bytes,
            COALESCE(SUM(g.copies-w.max_copies),0)*4096 workload_duplicate_bytes,
            COALESCE(SUM(g.workloads-1),0)*4096 cross_increment_after_ideal_intra,
            COALESCE(SUM(g.copies-1),0)*4096 global_merge_bound
            FROM raw_content_groups g JOIN raw_workload_max w USING(cohort,hash)
            WHERE g.cohort=? AND {predicate}''',(cohort,)).fetchone()
        totals=dict(db.execute('''SELECT SUM(allocated_bytes) allocated_ramdisk_bytes,SUM(raw_pages)*4096 indexed_bytes,
            SUM(zero_pages)*4096 zero_bytes,SUM(capacity_bytes)-SUM(raw_pages)*4096 sparse_hole_bytes,
            SUM(files) regular_file_inodes,SUM(file_bytes) logical_file_bytes FROM disks WHERE cohort=?''',(cohort,)).fetchone())
        files=db.execute('''SELECT hex(f.sha) sha,f.size,COUNT(*) inode_copies,COUNT(DISTINCT d.session) sessions,
             COUNT(DISTINCT d.workload) workloads,MIN(p.path) example_path FROM files f
             JOIN disks d ON d.id=f.disk JOIN (SELECT file,MIN(path) path FROM paths WHERE file IS NOT NULL GROUP BY file) p ON p.file=f.id
             WHERE d.cohort=? AND f.instrumentation=0 AND f.size>0 GROUP BY f.sha,f.size
             HAVING COUNT(DISTINCT d.workload)>? AND COUNT(DISTINCT d.session)>1 ORDER BY f.size*(COUNT(*)-1) DESC LIMIT 50''',
                         (cohort,1 if mixed else 0)).fetchall()
        funcs=db.execute('''WITH implementations AS (SELECT DISTINCT elf,file_offset,size,hash FROM functions
                    WHERE kind='function' AND hash IS NOT NULL AND size>=32)
             SELECT hex(i.hash) body_sha256,i.size,COUNT(DISTINCT d.session) sessions,
                    COUNT(DISTINCT d.workload) workloads,COUNT(DISTINCT i.elf) elf_variants
             FROM implementations i JOIN files f ON f.sha=i.elf JOIN disks d ON d.id=f.disk
             WHERE d.cohort=? AND f.instrumentation=0 GROUP BY i.hash,i.size
             HAVING COUNT(DISTINCT d.session)>1 AND COUNT(DISTINCT d.workload)>?
             ORDER BY i.size DESC LIMIT 50''',(cohort,1 if mixed else 0)).fetchall()
        functions=[]
        for f in funcs:
            entry=dict(f);entry['names']=[r[0] for r in db.execute('SELECT DISTINCT name FROM functions WHERE hash=? AND size=? LIMIT 12',
                                                                 (bytes.fromhex(f['body_sha256']),f['size']))]
            definitions=db.execute('''SELECT DISTINCT fn.elf,fn.file_offset,MIN(fl.id) file FROM functions fn
               JOIN files fl ON fl.sha=fn.elf JOIN disks d ON d.id=fl.disk
               WHERE fn.hash=? AND fn.size=? AND d.cohort=? GROUP BY fn.elf,fn.file_offset''',
                                   (bytes.fromhex(f['body_sha256']),f['size'],cohort)).fetchall()
            first=None
            for definition in definitions:
                body=file_bytes(db,definition['file'],definition['file_offset'],f['size'])
                if hashlib.sha256(body).hexdigest()!=f['body_sha256'].lower():raise ValueError('retained function body digest differs')
                if first is not None and body!=first:raise ValueError('function digest collision or corrupted body')
                first=body
            entry['byte_verified_implementation_locations']=len(definitions)
            functions.append(entry)
        python_examples=[dict(r) for r in db.execute('''SELECT hex(p.source_hash) source_body_sha256,MIN(p.qualname) example_qualname,
               COUNT(DISTINCT d.session) sessions,COUNT(DISTINCT d.workload) workloads,MAX(p.line_end-p.line_start+1) lines
               FROM python_functions p JOIN files f ON f.sha=p.source JOIN disks d ON d.id=f.disk
               WHERE d.cohort=? AND f.instrumentation=0 GROUP BY p.source_hash
               HAVING COUNT(DISTINCT d.session)>1 AND COUNT(DISTINCT d.workload)>?
               ORDER BY MAX(p.line_end-p.line_start+1) DESC LIMIT 30''',(cohort,1 if mixed else 0))]
        sites=db.execute('''SELECT hex(source_sha) source_sha256,slot,kind,MIN(symbol) symbol,
              hex(target_sha) target_sha256,target_offset,MIN(target_path) target_path,
              COUNT(DISTINCT session) sessions,COUNT(DISTINCT workload) workloads,
              COUNT(DISTINCT target_address) distinct_absolute_addresses
              FROM runtime_bindings WHERE cohort=? AND target_sha IS NOT NULL
              GROUP BY source_sha,slot,target_sha,target_offset
              HAVING COUNT(DISTINCT session)>1 AND COUNT(DISTINCT workload)>?
              ORDER BY COUNT(DISTINCT session) DESC LIMIT 50''',(cohort,1 if mixed else 0)).fetchall()
        bindings=[]
        for site in sites:
            entry=dict(site);entry['target_functions']=[r[0] for r in db.execute('''SELECT DISTINCT name FROM functions
                 WHERE elf=? AND file_offset<=? AND file_offset+size>? AND kind='function' LIMIT 8''',
                 (bytes.fromhex(site['target_sha256']),site['target_offset'],site['target_offset']))]
            bindings.append(entry)
        compilers=[dict(r) for r in db.execute('''SELECT filename,exe,COUNT(*) exec_events,COUNT(DISTINCT session) sessions,
                    COUNT(DISTINCT workload) workloads FROM runtime_execs WHERE cohort=? AND is_compiler=1
                    GROUP BY filename,exe''',(cohort,))]
        installed=[dict(r) for r in db.execute('''SELECT DISTINCT p.path,hex(f.sha) sha256,e.build_id,e.compiler_json
                  FROM files f JOIN paths p ON p.file=f.id JOIN disks d ON d.id=f.disk LEFT JOIN elfs e ON e.sha=f.sha
                  WHERE d.cohort=? AND f.kind IN ('elf_compiler','compiler_binary_candidate') LIMIT 200''',(cohort,))]
        report={'status':'completed','cohort':cohort,'selected_sessions':ids,'raw_ramdisk_totals':totals,
                'nonzero_raw_page_reuse':dict(values),'whole_file_identity_examples':[dict(r) for r in files],
                'exact_function_body_examples':functions,'observed_equivalent_dispatch_sites':bindings,
                'matching_python_source_function_examples':python_examples,
                'observed_compiler_executions':compilers,'installed_compiler_candidates':installed,
                'file_to_raw_page_mapping':'files -> extents -> raw_pages; extents retain exact logical/physical byte ranges',
                'byte_identity':'all nonzero raw/file-page bytes retained in page_contents; repeated digests checked byte-for-byte',
                'scope_notes':['Raw backing includes live files, metadata, slack and free-space residue; sparse holes and allocated zero pages separate.',
                               'Raw-page, whole-file and function metrics overlap and must not be added.',
                               'Equal raw function bytes can reference different data; inspect relocations and observed bindings separately.',
                               'Normalized dispatch targets/sites are semantic address equivalence, not equal ASLR pointer bytes or call counts.',
                               'Compiler presence differs from observed exec events; .comment is build provenance, not proof of use.',
                               'ELF symbol coverage depends on available symbols; static archives and interpreter/JIT call semantics are not fully resolved.']}
        (output/(cohort+'.json')).write_text(json.dumps(report,indent=2)+'\n');reports[cohort]=str(output/(cohort+'.json'))
    db.commit();db.close()
    (output/'observation-coverage.json').write_text(json.dumps(observation_coverage,indent=2)+'\n')
    index={'status':'completed','reports':reports,'catalog':str(study/'ramdisk-content.sqlite')}
    (output/'summary.json').write_text(json.dumps(index,indent=2)+'\n')
    print(json.dumps(index,indent=2),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--study',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();analyze(args.study,args.output)


if __name__=='__main__':main()
