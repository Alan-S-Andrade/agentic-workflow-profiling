import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

from inspect_results_ramdisk import ContentStore,allocated_ranges,index_raw,SCHEMA
from results_elf_attribution import read_elf


class AttributionTests(unittest.TestCase):
    def test_duplicate_bytes_are_verified_against_retained_content(self):
        db=sqlite3.connect(':memory:');db.executescript(SCHEMA);store=ContentStore(db)
        data=b'x'*4096;sha=store.put(data);self.assertEqual(store.put(data),sha)
        self.assertEqual(store.verified,1)
        store.cache.clear()
        db.execute('UPDATE page_contents SET encoding=?,data=? WHERE hash=?',('raw',b'y'*4096,sha))
        with self.assertRaisesRegex(RuntimeError,'collision or corrupt'):store.put(data)
    def test_sparse_holes_are_not_counted_as_resident_zero_pages(self):
        with tempfile.TemporaryDirectory(dir='/dev/shm') as directory:
            path=Path(directory)/'disk'
            with path.open('wb') as stream:
                stream.write(b'x'*4096);stream.truncate(3*4096)
            db=sqlite3.connect(':memory:');db.executescript(SCHEMA)
            count,zeros=index_raw(db,1,path)
            self.assertEqual((count,zeros),(1,0))
            self.assertEqual(db.execute('select page,hash from raw_pages').fetchone(),
                             (0,hashlib.sha256(b'x'*4096).digest()))
            self.assertEqual(path.stat().st_blocks*512,4096)

    @unittest.skipUnless(shutil.which('g++'),'C++ compiler required for fixture')
    def test_functions_vtables_and_dynamic_relocations_have_real_file_offsets(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'fixture.cc';binary=root/'fixture.so'
            source.write_text('''
struct V { virtual int compute(int); virtual ~V(); };
int V::compute(int x) { return x+1; } V::~V() {}
extern "C" int alpha(int x) { return x+9; }
extern "C" int beta(int x) { return x+9; }
extern "C" int dispatch(V* p,int x) { return p->compute(x); }
''')
            subprocess.run(['g++','-shared','-fPIC','-O1','-fno-devirtualize',str(source),'-o',str(binary)],check=True)
            details=read_elf(binary)
            functions={s['name']:s for s in details['symbols'] if s['kind']=='function'}
            self.assertEqual(functions['alpha']['body_sha256'],functions['beta']['body_sha256'])
            self.assertNotEqual(functions['alpha']['file_offset'],functions['beta']['file_offset'])
            self.assertTrue(any(s['kind']=='vtable' for s in details['symbols']))
            self.assertTrue(any(r['kind']=='vtable' for r in details['dispatch_slots']))
            self.assertTrue(details['relocations'])
            self.assertTrue(details['compiler_comments'])
            data=binary.read_bytes();f=functions['alpha'];body=data[f['file_offset']:f['file_offset']+f['size']]
            self.assertEqual(hashlib.sha256(body).hexdigest(),f['body_sha256'])
            object_file=root/'fixture.o'
            subprocess.run(['g++','-c','-fPIC','-O1',str(source),'-o',str(object_file)],check=True)
            relocatable=read_elf(object_file)
            alpha=next(s for s in relocatable['symbols'] if s['name']=='alpha')
            self.assertIsNotNone(alpha['file_offset']);self.assertIsNotNone(alpha['body_sha256'])


if __name__=='__main__':unittest.main()
