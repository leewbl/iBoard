"""A local reply needs the original discussion, its task, and fresh, independent proof."""
from contextlib import redirect_stdout
from copy import deepcopy
from functools import partial
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import test_required_regression_delivery as regression_fixture
from workbench import autopilot, cli, pr_watch, review_repair, review_repair_reply


class ReplyTests(unittest.TestCase):
    criterion = {'id': 'fixed', 'text': 'The original command displays FIXED.'}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.checkout = self.root / 'checkout'
        self.checkout.mkdir()
        cli.git(self.checkout, 'init', '-q', '-b', 'main')
        for key, value in [('user.name', 'Fixture'), ('user.email', 'fixture@example.invalid'),
                           ('commit.gpgsign', 'false')]:
            cli.git(self.checkout, 'config', key, value)
        (self.checkout / 'check.js').write_text('// fixture command\n')
        cli.git(self.checkout, 'add', '.')
        cli.git(self.checkout, 'commit', '-qm', 'Base')
        self.base = cli.sha(self.checkout, 'HEAD')
        (self.checkout / 'code').write_text('broken\n')
        cli.git(self.checkout, 'add', '.')
        cli.git(self.checkout, 'commit', '-qm', 'Version with the observed display fault')
        self.head = cli.sha(self.checkout, 'HEAD')

        url = 'https://github.com/example/fork/pull/12'
        pull = {'number': 12, 'url': url, 'state': 'OPEN', 'isDraft': False,
                'headRefOid': self.head, 'baseRefOid': self.base}
        comment = {'id': 'COMMENT', 'body': 'The original command displays BROKEN.', 'author': {'login': 'reporter'},
                   'url': url + '#discussion_r71', 'outdated': False, 'commit': {'oid': self.head},
                   'originalCommit': {'oid': self.head}, 'replyTo': None,
                   'createdAt': '2024-01-01T00:00:00Z', 'updatedAt': '2024-01-01T00:00:00Z'}
        self.page = {'id': 'THREAD', 'isResolved': False, 'isOutdated': False, 'path': 'code', 'line': 1,
                     'originalLine': 1, 'diffSide': 'RIGHT', 'startDiffSide': None, 'startLine': None,
                     'originalStartLine': None, 'pullRequest': pull, 'comments': {'nodes': [comment], 'totalCount': 1,
                     'pageInfo': {'endCursor': None, 'hasNextPage': False}}}
        self.reader = Mock(spec=['set_deadline', 'page'])
        self.reader.page.side_effect = lambda *_: deepcopy(self.page)
        self.plan, self.task = self.launch('repair')
        self.output = self.root / 'reply.json'

    def launch(self, task_id):
        contract = {'kind': 'ordinary-functional', 'issue': 'The original command displays BROKEN.',
                    'criterion': self.criterion}
        contract_path = self.root / (task_id + '-contract.json')
        contract_path.write_text(json.dumps(contract))
        plan = review_repair.freeze(repo='example/fork', pr=12, thread='THREAD', comment='COMMENT',
                                    base=self.base, head=self.head, task_id=task_id, contract=contract_path,
                                    output=self.root / (task_id + '-plan.json'), reader=self.reader)
        fixture = regression_fixture.RequiredRegressionFixture()
        fixture.spec = {**fixture.spec, 'criterion': 'fixed'}
        fixture.calls = []

        def model(*args, **kwargs):
            result = fixture.model(*args, **kwargs)
            if fixture.calls[-1] == 'baseline-review':
                result['stdout'] = json.dumps({**json.loads(result['stdout']), 'regression_criterion': 'fixed'})
            return result

        run = subprocess.run
        def inspect(args, **options):
            if args[:3] == ['docker', 'image', 'inspect']:
                image = [{'Id': 'sha256:' + 'a' * 64}]
                return subprocess.CompletedProcess(args, 0, json.dumps(image).encode(), b'')
            return run(args, **options)
        with patch('workbench.start.shutil.which', return_value='/fixture'), \
                patch('workbench.start.subprocess.run', side_effect=inspect), redirect_stdout(io.StringIO()):
            review_repair.launch(plan=plan['plan'], expected_sha256=plan['sha256'], checkout=self.checkout,
                                 tasks_root=self.root / 'tasks', workspaces_root=self.root / 'worktrees',
                                 iterations=2, seconds=180, image='fixture', reader=self.reader,
                                 run=partial(autopilot.run, model=model, check=fixture.check))
        return plan, self.root / 'tasks' / task_id / 'task.json'

    def draft(self, **kwargs):
        return review_repair_reply.draft(self.plan['plan'], self.plan['sha256'], kwargs.get('task', self.task),
                                         self.output, reader=self.reader)

    def test_local_draft_cites_each_role_and_pass_criterion(self):
        result = self.draft()
        self.assertEqual(result['sha256'], cli.digest(self.output))
        record = cli.read(self.output)
        self.assertEqual((record['pr'], record['thread'], record['comment']), (12, 'THREAD', 'COMMENT'))
        self.assertEqual(record['inputs']['plan'], self.plan['sha256'])
        self.assertEqual(record['inputs']['task'], cli.digest(self.task))
        self.assertEqual(record['candidate'], cli.sha(cli.read(self.task)['repo'], 'HEAD'))
        self.assertIn('Push to this PR is pending.', record['body'])
        self.assertNotIn('merged', record['body'])
        self.assertEqual(record['criteria'][0]['text'], self.criterion['text'])
        for label, run in record['runs'].items():
            red = label.startswith('TDD_RED')
            self.assertEqual(run['commit'], self.head if red else record['candidate'])
            self.assertEqual(run['exit_code'], 1 if red else 0)
            self.assertIn(run['sha256'], record['body'])
        for label in ('TDD_RED', 'TDD_GREEN'):
            self.assertEqual(record['criteria'][0]['proof'][label], record['runs'][label]['sha256'])
        with self.assertRaisesRegex(ValueError, 'new draft'):
            self.draft()
        self.assertEqual(cli.digest(self.output), result['sha256'])

    def test_distinct_verified_task_on_same_head_cannot_supply_the_reply(self):
        _, other = self.launch('other')
        self.assertEqual(cli.read(other)['base_commit'], self.head)
        with self.assertRaises((ValueError, cli.WorkbenchError)):
            self.draft(task=other)
        self.assertFalse(self.output.exists())

    def test_resolution_comment_edit_and_head_movement_block_draft(self):
        original = deepcopy(self.page)
        for field in ('resolved', 'body', 'head', 'thread'):
            with self.subTest(field=field):
                self.page = deepcopy(original)
                if field == 'resolved':
                    self.page['isResolved'] = True
                elif field == 'body':
                    self.page['comments']['nodes'][0]['body'] += ' More context.'
                elif field == 'head':
                    self.page['pullRequest']['headRefOid'] = 'f' * 40
                else:
                    self.page['id'] = 'OTHER_THREAD'
                with self.assertRaises((ValueError, cli.WorkbenchError, pr_watch.WatchError)):
                    self.draft()
                self.assertFalse(self.output.exists())

    def test_log_mutation_during_live_observation_revokes_the_draft(self):
        evidence = next(row for row in cli.read(self.task)['evidence'] if row['kind'] == 'tdd-green')

        def mutate(*_):
            Path(evidence['path']).write_text('{}')
            return deepcopy(self.page)
        self.reader.page.side_effect = mutate
        with self.assertRaisesRegex(ValueError, 'evidence gate'):
            self.draft()
        self.assertFalse(self.output.exists())

    def test_unrelated_git_history_and_wrong_plan_digest_are_refused(self):
        with self.assertRaisesRegex(ValueError, 'digest'):
            review_repair_reply.verified_reply(self.plan['plan'], '0' * 64, self.task)
        data = cli.read(self.task)
        workspace = data['repo']
        candidate_tree = cli.git(workspace, 'rev-parse', 'HEAD^{tree}')
        unrelated = cli.git(workspace, 'commit-tree', candidate_tree, '-m', 'Same files, different history')
        cli.git(workspace, 'reset', '--soft', unrelated)
        state_path = self.task.with_name('autopilot.json')
        state = cli.read(state_path)
        cli.write(state_path, {**state, 'candidate_commit': unrelated})
        with self.assertRaisesRegex(cli.WorkbenchError, 'merge-base'):
            self.draft()
        self.assertFalse(self.output.exists())

    def test_weakened_criterion_or_unverified_state_blocks_before_forge_read(self):
        reads = self.reader.page.call_count
        state_path = self.task.with_name('autopilot.json')
        state = cli.read(state_path)
        cli.write(state_path, {**state, 'phase': 'verify'})
        with self.assertRaises(ValueError):
            self.draft()
        cli.write(state_path, state)
        data = cli.read(self.task)
        data['criteria'][0]['text'] = 'The process starts.'
        cli.write(self.task, data)
        with self.assertRaises((ValueError, cli.WorkbenchError)):
            self.draft()
        self.assertEqual(self.reader.page.call_count, reads)
        self.assertFalse(self.output.exists())
