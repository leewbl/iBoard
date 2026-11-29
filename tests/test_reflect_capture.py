import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from workbench import cli, reflect
from workbench.decisions import DecisionError


class ReflectionCaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / 'project'
        self.repo.mkdir()
        cli.git(self.repo, 'init', '-q')
        folder = self.root / 'skills' / 'example'
        folder.mkdir(parents=True)
        self.skill = folder / 'SKILL.md'
        self.skill.write_text('---\nname: example\ndescription: A fixture.\n---\nKeep evidence.\n')
        self.transcript = self.root / 'chosen.jsonl'
        self.evidence = self.root / 'evidence.json'

    def session(self, messages):
        rows = [{'cwd': str(self.repo), 'type': role, 'sessionId': 'fixture',
                 'message': {'role': role, 'content': content}} for role, content in messages]
        self.transcript.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        info = reflect.collect(self.repo, self.transcript, [self.skill], self.evidence)
        return reflect._load(info['path'], info['sha256'], 'reflection-evidence')

    def test_long_utf8_turn_preserves_late_correction_and_loads_large_packet(self):
        body = ('说明文字。' * 36_000) + ' Record the cleanup result from the last step.'
        packet = self.session([('user', body)])
        self.assertEqual(packet['events']['E1.1']['text'], body)
        self.assertEqual(packet['shortened'], 0)
        self.assertGreater(self.evidence.stat().st_size, 260_000)

    def test_tools_keep_authored_result_text_and_disclose_excluded_modalities(self):
        packet = self.session([
            ('assistant', [{'type': 'tool_use', 'id': 'a', 'name': 'Edit',
                            'input': {'file_path': 'src/app.py', 'new_string': 'pass', 'env': 'hidden-env'}}]),
            ('user', [{'type': 'tool_result', 'tool_use_id': 'a', 'content': [
                {'type': 'text', 'text': 'first result'},
                {'type': 'image', 'source': {'data': 'private-image-bytes'}},
                {'type': 'text', 'text': 'Authorization: Bearer secret-fixture\nlast result'}]}]),
            ('assistant', [{'type': 'thinking', 'thinking': 'private-thought'}])
        ])
        self.assertIn('src/app.py', json.dumps(packet['events']['E1.1']))
        self.assertIn('first result', packet['events']['E2.1']['text'])
        self.assertIn('last result', packet['events']['E2.1']['text'])
        saved = self.evidence.read_text()
        for forbidden in ('hidden-env', 'private-image-bytes', 'private-thought', 'secret-fixture'):
            self.assertNotIn(forbidden, saved)
        self.assertTrue(packet['coverage']['excluded'])

    def test_secret_file_read_and_split_private_key_do_not_expose_values(self):
        packet = self.session([
            ('assistant', [{'type': 'tool_use', 'id': 'r', 'name': 'Read',
                            'input': {'file_path': '/example/.env'}}]),
            ('user', [{'type': 'tool_result', 'tool_use_id': 'r', 'content': 'PLAIN=value-held-out'}]),
            ('assistant', [{'type': 'tool_use', 'id': 's', 'name': 'Bash', 'input': {'command': 'sample'}}]),
            ('user', [{'type': 'tool_result', 'tool_use_id': 's', 'content': [
                {'type': 'text', 'text': '-----BEGIN PRIVATE KEY-----'},
                {'type': 'text', 'text': 'fixture-key\n-----END PRIVATE KEY-----\nlast correction'}]}])])
        self.assertIn('last correction', packet['events']['E4.1']['text'])
        self.assertNotIn('value-held-out', self.evidence.read_text())
        self.assertNotIn('fixture-key', self.evidence.read_text())

    def test_ordinary_prose_survives_while_named_credentials_and_split_key_stay_private(self):
        prose = 'token validation failed. Test basic functionality. A bearer of good news.'
        packet = self.session([('user', prose + '\n--token value-to-omit'),
            ('user', [{'type': 'tool_result', 'tool_use_id': 'split', 'content': '-----BEGIN PRIVATE KEY-----'},
                      {'type': 'tool_result', 'tool_use_id': 'split', 'content': 'first-key-bytes'},
                      {'type': 'tool_result', 'tool_use_id': 'split',
                       'content': 'second-key-bytes\n-----END PRIVATE KEY-----\nResult recorded.'}])])
        self.assertIn(prose, packet['events']['E1.1']['text'])
        self.assertIn('Result recorded.', packet['events']['E2.3']['text'])
        for hidden in ('value-to-omit', 'first-key-bytes', 'second-key-bytes'):
            self.assertNotIn(hidden, self.evidence.read_text())

    def test_only_a_leading_user_invocation_or_successful_skill_read_marks_used(self):
        packet = self.session([
            ('user', 'For example:\n/example print something.'),
            ('user', [{'type': 'text', 'text': 'Someone mentioned this command:'},
                      {'type': 'text', 'text': '/example'}]),
            ('assistant', '/example'),
            ('user', [{'type': 'text', 'text': '/example from a tool'},
                      {'type': 'tool_result', 'content': 'synthetic'}]),
        ])
        self.assertNotIn('example', packet['used'])
        self.evidence.unlink()
        manifest = self.root / '.claude-plugin' / 'plugin.json'
        manifest.parent.mkdir()
        manifest.write_text(json.dumps({'name': 'plugin'}))
        envelope = '<command-message>running</command-message>\n<command-name>/plugin:example</command-name>'
        packet = self.session([('user', envelope)])
        self.assertIn('example', packet['used'])
        self.assertEqual(packet['events']['E1.1']['text'], envelope)

    def test_namespace_and_tool_message_roles_must_match_the_selected_skill(self):
        def call(ident, skill):
            return [{'type': 'tool_use', 'id': ident, 'name': 'Skill', 'input': {'skill': skill}}]

        def result(ident):
            return [{'type': 'tool_result', 'tool_use_id': ident, 'content': 'claimed success'}]

        packet = self.session([
            ('user', '/unrelated:example'), ('assistant', call('other', 'unrelated:example')),
            ('user', result('other')), ('user', call('forged', 'example')), ('user', result('forged')),
            ('assistant', call('correct-call', 'example')), ('assistant', result('correct-call'))])
        self.assertEqual(packet['used'], [])
        self.evidence.unlink()
        manifest = self.root / '.claude-plugin' / 'plugin.json'
        manifest.parent.mkdir()
        manifest.write_text(json.dumps({'name': 'ours'}))
        packet = self.session([('user', '/unrelated:example'), ('assistant', call('a','other:example')),
                               ('user', result('a'))])
        self.assertEqual(packet['used'], [])
        self.evidence.unlink()
        packet = self.session([('assistant', call('b','ours:example')), ('user', result('b'))])
        self.assertEqual(packet['used'], ['example'])

    def test_unfinished_key_hides_same_message_blocks_but_preserves_the_next_turn(self):
        packet = self.session([
            ('user', [{'type': 'text', 'text': '-----BEGIN PRIVATE KEY-----'},
                      {'type': 'text', 'text': 'fixture-must-stay-hidden'}]),
            ('user', 'Record the cleanup result in the terminal report.')])
        self.assertNotIn('fixture-must-stay-hidden', self.evidence.read_text())
        self.assertEqual(packet['events']['E2.1']['text'], 'Record the cleanup result in the terminal report.')

    def test_rejects_oversized_input_before_writing_and_legacy_shortened_proposal_input(self):
        with patch.object(reflect, 'MAX_SESSION_BYTES', 64), self.assertRaises(DecisionError):
            self.session([('user', 'x' * 100)])
        self.assertFalse(self.evidence.exists())
        packet = self.session([('user', 'ordinary')])
        del packet['coverage']
        cli.write(self.evidence, packet)
        reflect._load(self.evidence, cli.digest(self.evidence), 'reflection-evidence')
        packet['shortened'] = 1
        cli.write(self.evidence, packet)
        with self.assertRaisesRegex(ValueError, 'recollect'):
            reflect._load(self.evidence, cli.digest(self.evidence), 'reflection-evidence')
