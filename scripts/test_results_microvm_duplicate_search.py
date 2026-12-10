import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from search_results_microvm_duplicate_pages import search


class SearchTests(unittest.TestCase):
    def cohort(self, root, different_workloads):
        sessions = [{'session': 'trace-a', 'workload': 'a', 'key': 'session-0'},
                    {'session': 'trace-b', 'workload': 'b' if different_workloads else 'a', 'key': 'session-1'}]
        (root/'cohort.json').write_text(json.dumps(sessions))
        (root/'summary.json').write_text(json.dumps({'status':'completed','policy':'private','selected_sessions':2}))
        x = hashlib.sha256(b'x'*4096).hexdigest()
        y = hashlib.sha256(b'y'*4096).hexdigest()
        zero = hashlib.sha256(bytes(4096)).hexdigest()
        for index, rows in enumerate(((x,x,zero),(x,y,zero))):
            directory = root/f'session-{index}'/'page-snapshots'
            directory.mkdir(parents=True)
            for label in ('ready','finished'):
                pages = {str(i+5): {'sha256':h,'zero':h==zero,'origins':[[1,'/lib/test.so',i*4096,'r--p']]}
                         for i,h in enumerate(rows)}
                snapshot = {'label':label,'pages':pages,'capture_seconds':.1,'errors':[]}
                (directory/(label+'.gz')).write_bytes(gzip.compress(json.dumps(snapshot).encode()))

    def test_guest_pfns_are_namespaced_and_zero_pages_excluded(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            self.cohort(root,False)
            report=search(root,root/'out','within')['checkpoints']['finished']
            self.assertEqual(report['zero_frames_excluded'],2)
            self.assertEqual(report['matching_nonzero_contents'],1)
            self.assertEqual(report['eligible_frame_copies'],3)
            self.assertEqual(report['potential_global_merge_bytes_for_eligible_contents'],8192)
            self.assertEqual(report['between_session_multiset_duplicate_bytes'],4096)

    def test_cross_workload_gain_is_separate_from_within_workload_copies(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            self.cohort(root,True)
            report=search(root,root/'out','inter')['checkpoints']['finished']
            self.assertEqual(report['between_workload_multiset_duplicate_bytes'],4096)
            self.assertEqual(report['additional_cross_workload_bytes_after_ideal_within_workload_dedup'],4096)
            self.assertEqual(report['potential_global_merge_bytes_for_eligible_contents'],8192)


if __name__=='__main__':
    unittest.main()
