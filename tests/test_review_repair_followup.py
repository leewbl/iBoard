from copy import deepcopy
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from workbench import cli, review_repair_followup as followup


class Fixture:
    def __init__(self, root):
        self.head = 'a' * 40
        self.root = root
        self.rows = [deepcopy(root)]
        self.closed = False
        self.actor = 'tester'
        self.posts = 0
        self.resolutions = 0

    def identity(self):
        return self.actor

    def set_deadline(self, deadline):
        pass

    def pull(self, repo, number):
        return {'number': number, 'url': f'https://github.com/{repo}/pull/{number}', 'state': 'OPEN',
                'headRefOid': self.head, 'baseRefOid': 'b' * 40, 'isDraft': True}

    def page(self, thread, cursor, count):
        return {'id': thread, 'path': 'labels.mjs', 'line': None, 'originalLine': 10, 'isOutdated': True,
                'isResolved': self.closed, 'pullRequest': self.pull('demo/sample', 7), 'comments': {
                    'nodes': deepcopy(self.rows), 'totalCount': len(self.rows), 'pageInfo': {'hasNextPage': False}}}

    def send_reply(self, repo, number, comment_number, body):
        assert (repo, number, comment_number) == ('demo/sample', 7, 19)
        self.posts += 1
        self.rows.append({'id': 'reply', 'body': body, 'author': {'login': self.actor}, 'replyTo': {'id': 'root'}})

    def resolve(self, thread):
        assert thread == 'thread'
        self.resolutions += 1
        self.closed = True


class PublishedRepairTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.plan, self.task = root/'plan.json', root/'task.json'
        cli.write(self.task, {'schema': cli.SCHEMA})
        source = {'id': 'root', 'body': 'Renaming item two changes the selection.',
                  'url': 'https://github.com/demo/sample/pull/7#discussion_r19', 'author': {'login': 'reporter'},
                  'createdAt': 'created', 'updatedAt': 'updated', 'replyTo': None, 'outdated': False}
        cli.write(self.plan, {'discussion': {'path': 'labels.mjs', 'comments': [source]}})
        self.forge = Fixture(source)
        self.head = self.forge.head
        self.digest = cli.digest(self.plan)
        proof = {'repo': 'demo/sample', 'pr': 7, 'thread': 'thread', 'comment': 'root',
                 'candidate': self.head, 'base': 'b' * 40, 'body': 'private local task output',
                 'runs': {k: {'sha256': hashlib.sha256(k.encode()).hexdigest()} for k in
                          ('TDD_RED_OWNER', 'TDD_RED', 'TDD_GREEN_OWNER', 'TDD_GREEN')}}
        gate = patch('workbench.review_repair_reply.verified_reply', return_value=proof)
        self.verified = gate.start()
        self.addCleanup(gate.stop)

    def run_action(self, action):
        return followup.follow(self.plan, self.digest, self.task, self.head, 'tester', action=action, reader=self.forge)

    def test_only_reply_after_remote_head_matches_then_resolve_once(self):
        self.forge.head = 'd' * 40
        with self.assertRaisesRegex(ValueError, 'already point'):
            self.run_action('reply')
        self.assertEqual(self.forge.posts, 0)
        self.forge.head = self.head
        preview = self.run_action('preview')
        self.assertEqual(preview['status'], 'published-candidate-confirmed')
        self.assertNotIn('private', preview['body'])
        self.assertEqual(self.forge.posts, 0)
        self.assertEqual(self.run_action('reply')['status'], 'replied')
        self.assertFalse(self.forge.closed)
        self.assertEqual(self.run_action('resolve')['status'], 'resolved')
        self.assertEqual(self.run_action('resolve')['status'], 'resolved')
        self.assertEqual((self.forge.posts, self.forge.resolutions), (1, 1))
        self.assertEqual(self.verified.call_count, 7)

    def test_edited_root_new_reply_closed_thread_wrong_account_and_bad_local_gate_block_writes(self):
        self.forge.rows[0]['updatedAt'] = 'edited'
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.run_action('resolve')
        self.forge.rows = [deepcopy(self.forge.root), {'id': 'different', 'body': 'still fails'}]
        with self.assertRaisesRegex(ValueError, 'different reply'):
            self.run_action('resolve')
        self.forge.rows.pop()
        self.forge.closed = True
        with self.assertRaisesRegex(ValueError, 'independently resolved'):
            self.run_action('resolve')
        self.forge.actor = 'someone-else'
        with self.assertRaisesRegex(ValueError, 'account'):
            self.run_action('reply')
        self.verified.side_effect = ValueError('missing candidate evidence')
        with self.assertRaisesRegex(ValueError, 'candidate evidence'):
            self.run_action('resolve')
        self.assertEqual((self.forge.posts, self.forge.resolutions), (0, 0))

    def test_unknown_reply_outcome_is_not_sent_twice(self):
        with patch.object(self.forge, 'send_reply', side_effect=TimeoutError('no response')):
            with self.assertRaises(TimeoutError):
                self.run_action('reply')
        with self.assertRaisesRegex(ValueError, 'reconcile'):
            self.run_action('resolve')
        self.assertEqual(self.forge.posts, 0)
        body = self.run_action('preview')['body']
        self.forge.send_reply('demo/sample', 7, 19, body)
        self.assertTrue(self.run_action('resolve')['resolved'])
        self.assertEqual(self.forge.posts, 1)

    def test_unknown_resolve_outcome_survives_readback_without_double_resolution(self):
        self.run_action('reply')
        with patch.object(self.forge, 'resolve', side_effect=TimeoutError('lost reply')):
            with self.assertRaises(TimeoutError):
                self.run_action('resolve')
        self.run_action('reply')
        with self.assertRaisesRegex(ValueError, 'previously attempted'):
            self.run_action('resolve')
        self.forge.closed = True
        self.assertTrue(self.run_action('resolve')['resolved'])
        self.assertEqual(self.forge.resolutions, 0)

    def test_operator_hold_blocks_mutation(self):
        from workbench import run_control
        run_control.hold(self.task, 'inspect current candidate')
        with self.assertRaisesRegex(ValueError, 'operator hold'):
            self.run_action('resolve')
        self.assertEqual(self.forge.posts, 0)

    def test_recheck_local_evidence_after_remote_read(self):
        self.verified.side_effect = [self.verified.return_value, ValueError('evidence moved')]
        with self.assertRaisesRegex(ValueError, 'evidence moved'):
            self.run_action('reply')
        self.assertEqual(self.forge.posts, 0)

    def test_replaced_reply_with_identical_text_cannot_authorize_resolution(self):
        self.run_action('reply')
        self.forge.rows[-1]['id'] = 'other'
        with self.assertRaisesRegex(ValueError, 'replaced'):
            self.run_action('resolve')
        self.assertEqual(self.forge.resolutions, 0)

    def test_pr_closes_between_pull_and_thread_read(self):
        page = self.forge.page
        def closed(*args):
            result = page(*args)
            result['pullRequest']['state'] = 'CLOSED'
            return result
        with patch.object(self.forge, 'page', side_effect=closed):
            with self.assertRaisesRegex(ValueError, 'open PR'):
                self.run_action('resolve')
        self.assertEqual(self.forge.posts, 0)

    def test_bounded_reader_can_still_verify_the_reply_before_sending(self):
        self.forge.rows[0]['body'] = 'é' * (1_048_576 // 2)
        cli.write(self.plan, {'discussion': {'path': 'labels.mjs', 'comments': self.forge.rows}})
        self.digest = cli.digest(self.plan)
        with self.assertRaisesRegex(ValueError, 'readback limit'):
            self.run_action('reply')
        self.assertEqual(self.forge.posts, 0)
