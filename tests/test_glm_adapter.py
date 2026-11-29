import json
import os
import signal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from model import claude_glm


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'glm.ini').write_text('test-secret')
        (self.root / '.claude').mkdir()
        (self.root / '.claude/settings.json').write_text(json.dumps({'env': {'ANTHROPIC_BASE_URL': 'https://open.bigmodel.cn/api/anthropic'}}))
        self.workspace = self.root / 'work'
        self.workspace.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_secret_not_in_arguments_or_result_and_sandbox_required(self):
        seen = {}
        class Process:
            returncode = 0
            def __init__(self, args, **kwargs):
                seen['args'] = args
                seen['env'] = kwargs['env']
                seen['settings'] = json.loads(Path(args[args.index('--settings') + 1]).read_text())
            def communicate(self, **kwargs):
                seen['prompt'] = kwargs['input']
                return ('response accidentally contains test-secret', '')
        with patch.object(claude_glm, 'ROOT', self.root), patch.object(Path, 'home', return_value=self.root), patch.object(claude_glm.subprocess, 'Popen', Process):
            result = claude_glm.execute(self.workspace, 'a task', 30)
        self.assertNotIn('test-secret', ' '.join(seen['args']))
        self.assertEqual(seen['env']['ANTHROPIC_API_KEY'], 'test-secret')
        self.assertEqual(seen['prompt'], 'a task')
        self.assertNotIn('test-secret', result['stdout'])
        self.assertTrue(seen['settings']['sandbox']['failIfUnavailable'])
        self.assertFalse(seen['settings']['sandbox']['allowUnsandboxedCommands'])
        self.assertIn('--restricted', seen['args'])

    def test_file_tool_mode_removes_shell_from_both_tool_lists(self):
        with patch.object(claude_glm, 'ROOT', self.root), patch.object(Path, 'home', return_value=self.root), patch.object(claude_glm.subprocess, 'Popen') as spawn:
            spawn.return_value.communicate.return_value = ('done', '')
            spawn.return_value.returncode = 0
            claude_glm.execute(self.workspace, 'implement', 75, file_tools_only=True)
            args = spawn.call_args.args[0]
            for flag in ('--tools', '--allowedTools'):
                self.assertEqual(args[args.index(flag) + 1], 'Read,Edit,Write,Glob,Grep')
            self.assertEqual(spawn.return_value.communicate.call_args.kwargs['timeout'], 75)

    def test_trace_retains_observations_and_final_output_without_tool_payload(self):
        stream = [
            {'type':'system', 'subtype':'init', 'model':'glm-test'},
            {'type':'assistant', 'message':{'content':[
                {'type':'thinking', 'thinking':'private-thought'},
                {'type':'text', 'text':'Checking test-secret'},
                {'type':'tool_use', 'name':'Read', 'id':'one', 'input':{'file_path':'private-input'}}]}},
            {'type':'user', 'message':{'content':[
                {'type':'tool_result', 'tool_use_id':'one', 'content':'private-output'}]}},
            {'type':'result', 'subtype':'success', 'is_error':False, 'result':'{"status":"ready"}'},
        ]
        with patch.object(claude_glm, 'ROOT', self.root), patch.object(Path, 'home', return_value=self.root), \
             patch.object(claude_glm.subprocess, 'Popen') as spawn:
            spawn.return_value.communicate.return_value = ('\n'.join(map(json.dumps, stream)), '')
            spawn.return_value.returncode = 0
            result = claude_glm.execute(self.workspace, 'a task', 30, capture_trace=True)
        self.assertIn('stream-json', spawn.call_args.args[0])
        self.assertEqual(result['stdout'], '{"status":"ready"}')
        self.assertEqual(result['model'], 'glm-test')
        self.assertEqual(result['provider'], 'zhipu')
        self.assertEqual([event['type'] for event in result['trace']], ['assistant', 'tool_use', 'tool_result'])
        self.assertTrue(result['trace_completed'])
        self.assertNotIn('private-', json.dumps(result))
        self.assertNotIn('test-secret', json.dumps(result))

    def test_rejects_untrusted_endpoint(self):
        (self.root / '.claude/settings.json').write_text(json.dumps({'env': {'ANTHROPIC_BASE_URL': 'https://example.com'}}))
        with patch.object(claude_glm, 'ROOT', self.root), patch.object(Path, 'home', return_value=self.root):
            with self.assertRaises(ValueError):
                claude_glm.execute(self.workspace, 'a task', 30)

    def test_interruption_stops_model_process_group_and_reraises(self):
        class Process:
            pid = 12345
            calls = 0
            def __init__(self, *args, **kwargs):
                self.new_session = kwargs['start_new_session']
            def communicate(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    raise KeyboardInterrupt()
                return ('', '')
        with patch.object(claude_glm, 'ROOT', self.root), patch.object(Path, 'home', return_value=self.root), \
             patch.object(claude_glm.subprocess, 'Popen', Process), patch.object(claude_glm.os, 'killpg') as kill:
            with self.assertRaises(KeyboardInterrupt):
                claude_glm.execute(self.workspace, 'a task', 30)
        kill.assert_called_once_with(12345, signal.SIGKILL)

    def test_explicit_evidence_directory_is_readable_but_cannot_be_written(self):
        evidence = self.root / 'tasks' / 'one'
        evidence.mkdir(parents=True)
        seen = {}
        class Process:
            returncode = 0
            def __init__(self, args, **kwargs):
                seen['args'] = args
                seen['settings'] = json.loads(Path(args[args.index('--settings') + 1]).read_text())
            def communicate(self, **kwargs):
                return ('review', '')
        with patch.object(claude_glm, 'ROOT', self.root), patch.object(Path, 'home', return_value=self.root), \
             patch.object(claude_glm.subprocess, 'Popen', Process):
            claude_glm.execute(self.workspace, 'review', 30, read_only=True, evidence_paths=[evidence])
        fs = seen['settings']['sandbox']['filesystem']
        self.assertIn(str(evidence.resolve()), fs['allowRead'])
        self.assertIn(str(evidence.resolve()), fs['denyWrite'])
        self.assertIn(str(self.workspace.resolve()), fs['denyWrite'])
        self.assertEqual(seen['args'][seen['args'].index('--tools') + 1], 'Bash,Read,Glob,Grep')
        self.assertEqual(seen['args'][seen['args'].index('--add-dir') + 1], str(evidence.resolve()))

    def test_explicit_key_file_supports_linked_checkouts_without_exposing_its_directory(self):
        shared = self.root / 'shared'
        shared.mkdir()
        key = shared / 'glm.ini'
        key.write_text('explicit-test-key')
        empty_checkout = self.root / 'checkout'
        empty_checkout.mkdir()
        with patch.dict(os.environ, {'IBOARD_GLM_KEY_FILE': str(key.resolve())}), \
             patch.object(claude_glm, 'ROOT', empty_checkout), patch.object(Path, 'home', return_value=self.root), \
             patch.object(claude_glm.subprocess, 'Popen') as spawn:
            spawn.return_value.communicate.return_value = ('explicit-test-key', '')
            spawn.return_value.returncode = 0
            result = claude_glm.execute(self.workspace, 'hello', 30)
            self.assertEqual(result['stdout'], '[REDACTED]')
            self.assertNotIn('IBOARD_GLM_KEY_FILE', spawn.call_args.kwargs['env'])
            with self.assertRaises(ValueError):
                claude_glm.execute(shared, 'check', 30, read_only=True)
            with self.assertRaises(ValueError):
                claude_glm.execute(self.workspace, 'check', 30, read_only=True, evidence_paths=[shared])
            spawn.assert_called_once()

    def test_evidence_cannot_expose_credentials_or_home_or_follow_links(self):
        evidence = self.root / 'evidence'
        evidence.mkdir()
        link = self.root / 'evidence-link'
        link.symlink_to(evidence, target_is_directory=True)
        regular = self.root / 'report.json'
        regular.write_text('{}')
        with patch.object(claude_glm, 'ROOT', self.root), patch.object(Path, 'home', return_value=self.root), \
             patch.object(claude_glm.subprocess, 'Popen') as spawn:
            for directory in (self.root, self.root.parent, Path('/'), self.root / '.claude', link, regular):
                with self.subTest(directory=str(directory)), self.assertRaises(ValueError):
                    claude_glm.execute(self.workspace, 'review', 30, read_only=True, evidence_paths=[directory])
            with self.assertRaises(ValueError):
                claude_glm.execute(self.workspace, 'implementation', 30, evidence_paths=[evidence])
        spawn.assert_not_called()


if __name__ == '__main__':
    unittest.main()
