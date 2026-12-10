import unittest

import numpy as np

from results_container_pages import ANON, FILE, PhysicalPages, workload_sharing


def session(frames, path='/lib/example.so'):
    pages = PhysicalPages(attribute=True)
    for frame, kind in frames.items():
        pages.block(frame // 65536)[frame % 65536] = kind
    pages.mappings[path, 'p', 'file_or_shared_anon'].append(np.array(list(frames), dtype=np.uint64))
    return pages


class WorkloadSharingTests(unittest.TestCase):
    def test_within_workload_sharing_does_not_become_cross_workload_sharing(self):
        a, b = PhysicalPages(attribute=True), PhysicalPages(attribute=True)
        a.add_container(session({1: ANON, 2: FILE}))
        a.add_container(session({1: ANON, 2: FILE}))
        b.add_container(session({2: FILE, 3: ANON}, '/different/library.so'))
        result = workload_sharing({'a': a, 'b': b})
        self.assertEqual(result['unique_pages'], 3)
        self.assertEqual(result['within_workload']['a']['cross_container_shared_pages'], 2)
        self.assertEqual(result['cross_workload_shared_pages'], 1)
        self.assertEqual(result['pairs'][0]['shared_pages'], 1)
        self.assertEqual({row['mapping'] for row in result['origins']},
                         {'/lib/example.so', '/different/library.so'})
        self.assertTrue(all(row['cross_workload_shared_pages'] == 1 for row in result['origins']))

    def test_three_workload_overlap_is_counted_once_globally(self):
        groups = {}
        for name in ('a', 'b', 'c'):
            groups[name] = PhysicalPages()
            groups[name].add_container(session({65537: FILE}))
        result = workload_sharing(groups)
        self.assertEqual(result['cross_workload_shared_pages'], 1)
        self.assertEqual(sum(row['shared_pages'] for row in result['pairs']), 3)


if __name__ == '__main__':
    unittest.main()
