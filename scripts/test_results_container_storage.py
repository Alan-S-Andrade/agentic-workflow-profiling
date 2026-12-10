import json
import unittest
from unittest.mock import Mock, patch

import results_container_storage as storage


class RamStorageTests(unittest.TestCase):
    def test_disk_backing_is_rejected(self):
        with patch.object(storage, 'filesystem_type', return_value=0xEF53):
            with self.assertRaisesRegex(ValueError, 'not on DRAM'):
                storage.require_tmpfs('/disk/path')

    def test_disk_bind_mount_is_rejected_even_when_layers_are_ram_backed(self):
        row = dict(Id='sandbox', GraphDriver=dict(Name='overlay2', Data=dict(
            LowerDir='/ram/lower', UpperDir='/ram/upper', WorkDir='/ram/work')),
            Mounts=[dict(Source='/disk/input')])
        verifier = storage.RamStorageVerifier.__new__(storage.RamStorageVerifier)
        verifier.docker = Mock(return_value=json.dumps([row]))
        def require(path):
            if str(path).startswith('/disk'):
                raise ValueError('disk bind mount')
        with patch.object(storage, 'require_tmpfs', side_effect=require):
            with self.assertRaisesRegex(ValueError, 'disk bind mount'):
                verifier.containers(['sandbox'])


if __name__ == '__main__':
    unittest.main()
