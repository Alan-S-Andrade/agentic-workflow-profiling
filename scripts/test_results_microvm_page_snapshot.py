from pathlib import Path
import tempfile
import os
import fcntl
import pty
import select
import signal
import subprocess
import termios
import time
import unittest
from unittest.mock import patch

import results_microvm_page_snapshot as sampler


class ProcessExitTests(unittest.TestCase):
    def test_sampler_does_not_turn_foreground_job_pause_into_shell_exit(self):
        master,slave=pty.openpty()
        def terminal():
            os.setsid();fcntl.ioctl(0,termios.TIOCSCTTY,0)
        shell=subprocess.Popen(['/bin/bash','--noprofile','--norc','-i'],stdin=slave,stdout=slave,stderr=slave,
                               preexec_fn=terminal,env={**os.environ,'TERM':'dumb'})
        os.close(slave);child=None
        try:
            os.write(master,b'set -e\nsleep 1; echo JOB_FINISHED\n')
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                children=Path(f'/proc/{shell.pid}/task/{shell.pid}/children').read_text().split()
                if children:child=int(children[0]);break
                time.sleep(.01)
            self.assertIsNotNone(child)
            class ProcView:
                def iterdir(self):return [Path(f'/proc/{shell.pid}'),Path(f'/proc/{child}')]
            original_path=sampler.Path;original_kill=os.kill
            def paths(path):return ProcView() if str(path)=='/proc' else original_path(path)
            def kill(pid,sig):
                self.assertIn(pid,(shell.pid,child));original_kill(pid,sig)
                if pid==shell.pid and sig==signal.SIGCONT:time.sleep(.05)
            with patch.object(sampler,'Path',side_effect=paths),patch.object(sampler.os,'kill',side_effect=kill):
                sampler.snapshot('job-control-test')
            output=b'';deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                ready,_,_=select.select([master],[],[],.1)
                if ready:
                    try:output+=os.read(master,65536)
                    except OSError:break
                if b'\r\nJOB_FINISHED\r\n' in output:break
            self.assertIn(b'\r\nJOB_FINISHED\r\n',output)
            self.assertIsNone(shell.poll())
        finally:
            for pid in (child,shell.pid):
                if pid:
                    try:os.kill(pid,signal.SIGCONT)
                    except ProcessLookupError:pass
            shell.terminate()
            try:shell.wait(timeout=3)
            except subprocess.TimeoutExpired:shell.kill();shell.wait()
            os.close(master)

    def test_process_exiting_between_enumeration_and_pause_is_skipped(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            process = root/'proc/326'
            process.mkdir(parents=True)
            (process/'exe').touch()
            # No status file: the PID exited after its exe was enumerated.
            def redirected(path):
                return root/str(path).lstrip('/')
            with patch.object(sampler, 'Path', side_effect=redirected), patch.object(sampler.os, 'kill') as kill:
                result = sampler.snapshot('ready')
            self.assertEqual(result['exited_during_capture'], [326])
            self.assertEqual(result['errors'], [])
            self.assertEqual(result['pages'], {})
            kill.assert_not_called()


if __name__ == '__main__':
    unittest.main()
