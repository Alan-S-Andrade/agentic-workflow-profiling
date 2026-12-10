import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from analyze_results_ramdisks import analyze
from inspect_results_ramdisk import SCHEMA,ContentStore


class AnalysisTests(unittest.TestCase):
    def exercise(self,mixed):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);study=root/'study';study.mkdir();cohort='mixed' if mixed else 'within-example'
            group=study/cohort;group.mkdir()
            ids=['trace-a','trace-b'];(study/'status.json').write_text(json.dumps({'status':'completed'}))
            (study/'run-plan.json').write_text(json.dumps({'cohorts':[[cohort,ids]]}))
            db=sqlite3.connect(study/'ramdisk-content.sqlite');db.executescript(SCHEMA);store=ContentStore(db)
            body=b'implementation-body'.ljust(32,b'!');data=b'header'.ljust(16,b'_')+body
            sha=hashlib.sha256(data).digest();page=data.ljust(4096,b'\0');page_sha=store.put(page)
            db.execute('INSERT INTO elfs VALUES(?,?,?,?,?,?,?)',(sha,'test-build','test.so','EM_X86_64','["test compiler"]','[]',b''))
            db.execute('INSERT INTO functions VALUES(?,?,?,?,?,?,?)',(sha,'compute',0x1010,16,32,hashlib.sha256(body).digest(),'function'))
            vms=[]
            for i,sid in enumerate(ids):
                workload=('b' if i else 'a') if mixed else 'a';key=f'session-{i}';out=group/key;out.mkdir()
                vms.append({'session':sid,'workload':workload,'key':key})
                disk=db.execute('''INSERT INTO disks(session,workload,cohort,checkpoint,status,capacity_bytes,
                    allocated_bytes,raw_pages,zero_pages,files,file_bytes) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                                (sid,workload,cohort,'finished','completed',4096,4096,1,0,1,len(data))).lastrowid
                db.execute('INSERT INTO raw_pages VALUES(?,?,?,?)',(disk,0,page_sha,0))
                file=db.execute('INSERT INTO files(disk,inode,size,allocated_bytes,sha,kind,instrumentation) VALUES(?,?,?,?,?,?,?)',
                                (disk,1,len(data),4096,sha,'elf_compiler',0)).lastrowid
                db.execute('INSERT INTO paths VALUES(?,?,?,?,?)',(disk,file,'/lib/test.so','regular',None))
                db.execute('INSERT INTO file_pages VALUES(?,?,?,?,?)',(file,0,len(data),page_sha,0))
                (out/'process-events.jsonl').write_text(json.dumps({'kind':'exec','pid':100,'filename':'/usr/bin/gcc','exe':'/usr/bin/gcc','argv':['gcc','-c','x.cc']})+'\n')
                (out/'runtime-observations.jsonl').write_text(json.dumps({'kind':'dispatch_binding','pid':100,
                    'source_sha256':sha.hex(),'slot_vaddr':0x2000,'slot_kind':'JUMP_SLOT','slot_symbol':'compute',
                    'source_path':'/lib/test.so','target_sha256':sha.hex(),'target_file_offset':16,'target_path':'/lib/test.so',
                    'target_address':0x700000+i*0x10000,'target_executable':True})+'\n')
                (out/'process-profile.json').write_text(json.dumps({'lost_event_notices':0}))
                (out/'runtime-observer-summary.json').write_text(json.dumps({'dispatch_reads':1}))
            (group/'cohort.json').write_text(json.dumps(vms));db.commit();db.close()
            output=root/'reports';analyze(study,output);report=json.loads((output/(cohort+'.json')).read_text())
            metric='workload_duplicate_bytes' if mixed else 'session_duplicate_bytes'
            self.assertEqual(report['nonzero_raw_page_reuse'][metric],4096)
            self.assertEqual(report['observed_equivalent_dispatch_sites'][0]['distinct_absolute_addresses'],2)
            self.assertEqual(report['observed_equivalent_dispatch_sites'][0]['target_functions'],['compute'])
            self.assertEqual(report['exact_function_body_examples'][0]['byte_verified_implementation_locations'],1)
            self.assertTrue(report['observed_compiler_executions'])

    def test_within_workload_bytes_and_normalized_targets(self):self.exercise(False)
    def test_cross_workload_bytes_and_normalized_targets(self):self.exercise(True)


if __name__=='__main__':unittest.main()
