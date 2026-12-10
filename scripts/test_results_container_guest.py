import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import results_microvm_guest as guest
import run_results_container_replay as runner


class ContainerReplayTests(unittest.TestCase):
    def test_retention_runs_before_interpreter_context_is_closed(self):
        adapter = Mock()
        adapter.wait.return_value = 0
        adapter.poll.return_value = 0
        def hold():
            adapter.stdin.close.assert_not_called()
        reply = dict(step=1, phase='agent', inference_seconds=0, actions=[], done=True)
        with TemporaryDirectory() as directory, patch.object(guest, 'ROOT', Path(directory)), \
                patch.object(guest, 'request_turn', return_value=reply), \
                patch.object(guest.subprocess, 'Popen', return_value=adapter):
            retained = Mock(side_effect=hold)
            result = guest.replay({'runtime': {'adapter': ['/fake/interpreter']}},
                                 {'results_replay_endpoint': 'http://unused'}, sync=Mock(), hold=retained)
            self.assertEqual(result['status'], 'completed')
            retained.assert_called_once()
            adapter.stdin.close.assert_called_once()

    def test_frozen_scan_unpauses_every_container_on_sampling_failure(self):
        inspected = json.dumps([dict(Id=name, State=dict(Running=True, Paused=True))
                                for name in ('main', 'sidecar')])
        def docker(*args, **kwargs):
            return inspected if args[0] == 'inspect' else ''
        report = {}
        with patch.object(runner, 'docker', side_effect=docker) as called, \
                patch.object(runner, 'sample_batch', side_effect=ValueError('scan failed')):
            with self.assertRaisesRegex(ValueError, 'scan failed'):
                runner.sample_frozen([], ['main', 'sidecar'], None, 0, report, None)
        called.assert_any_call('unpause', 'main', 'sidecar')
        self.assertEqual(len(report['page_scan_pauses']), 1)

    def test_container_can_supply_sync_without_changing_vm_default(self):
        reply = dict(step=1, phase='agent', inference_seconds=.25, actions=[], done=True)
        with TemporaryDirectory() as directory, patch.object(guest, 'ROOT', Path(directory)), \
                patch.object(guest, 'request_turn', return_value=reply):
            sync = Mock()
            result = guest.replay({'runtime': {}}, {'results_replay_endpoint': 'http://unused'}, sync=sync)
            self.assertEqual(result['status'], 'completed')
            sync.assert_called_once()
            timing = json.loads((Path(directory) / 'timings.jsonl').read_text())
            self.assertEqual(timing['recorded_inference_seconds'], .25)
        self.assertIs(guest.replay.__kwdefaults__['sync'], guest.os.sync)


if __name__ == '__main__':
    unittest.main()
