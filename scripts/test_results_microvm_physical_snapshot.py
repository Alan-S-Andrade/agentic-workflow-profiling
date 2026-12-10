import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import run_results_paired_microvm_study as study


def stopped(pid):
    line = next(s for s in Path(f'/proc/{pid}/status').read_text().splitlines() if s.startswith('State:'))
    return '\tT' in line or '\tt' in line


class PauseTests(unittest.TestCase):
    def check_pause(self, initially_stopped):
        process = subprocess.Popen(['sleep', '60'])
        try:
            if initially_stopped:
                os.kill(process.pid, signal.SIGSTOP)
                deadline = time.monotonic()+5
                while not stopped(process.pid):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
            with tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / 'vmm-pid').write_text(str(process.pid))
                def failure(*args):
                    self.assertTrue(stopped(process.pid))
                    raise RuntimeError('deliberate sampler failure')
                with patch.object(study, '_physical_snapshot', side_effect=failure):
                    with self.assertRaisesRegex(RuntimeError, 'deliberate sampler failure'):
                        study.physical_snapshot([{'ram': root}], root/'out.json', 'private', 2048)
                deadline = time.monotonic()+5
                while stopped(process.pid) != initially_stopped:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
        finally:
            os.kill(process.pid, signal.SIGCONT)
            process.terminate()
            process.wait(timeout=5)

    def test_sampler_failure_resumes_owned_vm(self):
        self.check_pause(False)

    def test_sampler_preserves_already_stopped_vm(self):
        self.check_pause(True)


if __name__ == '__main__':
    unittest.main()
