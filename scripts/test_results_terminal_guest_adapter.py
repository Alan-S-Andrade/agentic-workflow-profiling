import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import ast
from types import SimpleNamespace
from unittest.mock import Mock


class TerminalAdapterTests(unittest.TestCase):
    def test_startup_readiness_survives_wall_clock_jump(self):
        source = Path(__file__).with_name('results_terminal_guest_adapter.py').read_text()
        function = next(node for node in ast.parse(source).body
                        if isinstance(node, ast.FunctionDef) and node.name == 'wait_for_prompt')
        namespace = dict(drain=Mock(side_effect=['', 'root@container:~#']),
                         time=SimpleNamespace(monotonic=Mock(side_effect=[0, 1000, 1001])))
        exec(compile(ast.Module(body=[function], type_ignores=[]), '<adapter-startup>', 'exec'), namespace)
        self.assertTrue(namespace['wait_for_prompt']().endswith('#'))
        self.assertEqual(namespace['drain'].call_count, 2)
        namespace['time'].monotonic.assert_not_called()

    def test_pause_between_deadline_check_and_select_cannot_make_timeout_negative(self):
        # The adapter owns a PTY at import time; load only the actual drain function.
        source = Path(__file__).with_name('results_terminal_guest_adapter.py').read_text()
        function = next(node for node in ast.parse(source).body
                        if isinstance(node, ast.FunctionDef) and node.name == 'drain')
        def select_checked(read, write, errors, timeout):
            self.assertGreaterEqual(timeout, 0)
            return [], [], []
        namespace = dict(time=SimpleNamespace(monotonic=Mock(side_effect=[0, .5, 2, 2])),
                         select=SimpleNamespace(select=select_checked), master=0)
        exec(compile(ast.Module(body=[function], type_ignores=[]), '<adapter-drain>', 'exec'), namespace)
        self.assertEqual(namespace['drain'](1), '')

    def test_large_paste_and_recorded_control_c(self):
        body = '\n'.join('# ' + 'x' * 140 for _ in range(400)) + '\n'
        commands = ["cat > payload.txt <<'EOF'\n" + body + "EOF\nprintf 'paste_done\\n'\n",
                    'sleep 60\n', 'C-c', "printf 'control_done\\n'\n",
                    'python3 -q\n', '1 + 1\n', 'C-d', "printf 'eof_done\\n'\n"]
        events = ''.join(json.dumps(dict(name='terminal', arguments=dict(
            keystrokes=command, min_wait_seconds=.3))) + '\n' for command in commands)
        adapter = Path(__file__).with_name('results_terminal_guest_adapter.py')
        with TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, str(adapter), '--local'], cwd=directory,
                                    input=events, text=True, capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((Path(directory) / 'payload.txt').read_text(), body)
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual(len(rows), 8)
            self.assertIn('paste_done', rows[0]['output'])
            self.assertIn('control_done', rows[3]['output'])
            self.assertIn('eof_done', rows[-1]['output'])


if __name__ == '__main__':
    unittest.main()
