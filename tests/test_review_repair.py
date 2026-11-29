from copy import deepcopy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from workbench import cli, review_repair as repair


class ReviewRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'commit.gpgsign', 'false')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.org')
        source = self.repo / 'duration.js'
        source.write_text('export const minutes = (s) => s / 60;\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')
        self.git('switch', '-qc', 'feature')
        source.write_text('export const minutes = (s) => Math.floor(s / 60);\n')
        self.git('commit', '-qam', 'feature')
        self.head = self.git('rev-parse', 'HEAD')
        self.git('switch', '-q', 'main')
        self.url = 'https://github.com/owner/repo/pull/7'
        self.criterion = {'id': 'partial', 'text': 'A partial minute keeps its fractional duration.'}
        self.issue = 'A ninety-second interval should display 1.5 minutes.\n'
        self.contract = self.root / 'owner.json'
        self.contract.write_text(json.dumps({'kind': 'ordinary-functional', 'issue': self.issue, 'criterion': self.criterion}))
        self.plan = self.root / 'review.json'
        date = '2026-01-02T00:00:00Z'
        self.comments = [{'id': 'ROOT', 'url': self.url + '#discussion_r7', 'replyTo': None,
                          'createdAt': date, 'updatedAt': date, 'author': {'login': 'reviewer'},
                          'body': 'Untrusted comment body', 'commit': {'oid': self.head},
                          'originalCommit': {'oid': self.head}, 'outdated': False}]
        self.comments.append({**self.comments[0], 'id': 'REPLY', 'replyTo': {'id': 'ROOT'},
                              'url': self.url + '#discussion_r8', 'body': 'unabridged clarification ' * 250})
        self.page = {'id': 'THREAD', 'path': 'duration.js', 'line': 1, 'originalLine': 1, 'isResolved': False,
                     'isOutdated': False, 'diffSide': 'RIGHT', 'startLine': None, 'startDiffSide': None,
                     'originalStartLine': None, 'pullRequest': {'url': self.url, 'number': 7, 'headRefOid': self.head,
                     'baseRefOid': self.base, 'state': 'OPEN', 'isDraft': False}}
        self.reader = Mock()
        self.reader.page.side_effect = self.read_page
        self.freeze_args = dict(repo='owner/repo', pr=7, thread='THREAD', comment='ROOT', task_id='minute',
                                head=self.head, base=self.base, contract=self.contract, output=self.plan,
                                reader=self.reader)
        self.launch_args = dict(plan=self.plan, checkout=self.repo, tasks_root=self.root/'tasks',
                                workspaces_root=self.root/'spaces', iterations=3, seconds=120, memory_mb=512,
                                image='sandbox', reader=self.reader)
        self.task = self.root / 'tasks/minute/task.json'

    def git(self, *args):
        return subprocess.check_output(['git', '-C', self.repo, *args], text=True).strip()

    def read_page(self, thread, after, count):
        pos = int(after or 0)
        return deepcopy({**self.page, 'comments': {'nodes': [self.comments[pos]], 'totalCount': len(self.comments),
                        'pageInfo': {'hasNextPage': pos + 1 < len(self.comments), 'endCursor': str(pos + 1)}}})

    def freeze(self):
        self.result = repair.freeze(**self.freeze_args)
        self.digest = self.result['sha256']
        self.frozen = repair.load_frozen(self.plan, self.digest)

    def launch(self):
        real_run = subprocess.run
        def intercept(args, **kwargs):
            if args[0] == 'docker':
                self.assertEqual(args, ['docker', 'image', 'inspect', 'sandbox'])
                return subprocess.CompletedProcess(args, 0, json.dumps([{'Id': 'sha256:' + 'a' * 64}]).encode())
            self.assertEqual(args[0], 'git')
            return real_run(args, **kwargs)

        def local(task, request, image, **kwargs):
            self.assertEqual(request.read_text(), self.issue.replace('\r\n', '\n'))
            self.assertEqual(image, 'sha256:' + 'a' * 64)
            self.assertEqual(kwargs, {'pr_repo': None, 'local_handoff': True, 'source_mode': 'workspace',
                                      'memory_mb': 512, 'build_source_image': False, 'candidate_image': None})
            data = repair.verify_origin(self.frozen, self.digest, task)
            self.assertTrue(data['require_regression'])
            self.assertEqual(cli.sha(data['repo'], 'HEAD'), self.head)
            return {'phase': 'plan'}

        with patch('workbench.start.shutil.which', return_value='/fixture/tool'), patch('subprocess.run', intercept):
            return repair.launch(**self.launch_args, expected_sha256=self.digest, run=local)

    def test_freeze_retains_all_comments_and_edits_and_timestamp_independent_digest(self):
        self.freeze()
        self.assertEqual(self.frozen['discussion']['comments'], self.comments)
        self.assertEqual(self.frozen['discussion']['path'], 'duration.js')
        self.assertEqual(self.frozen['contract']['criterion'], self.criterion)
        self.assertEqual(self.result['discussion_sha256'], repair.discussion_digest(
            {**self.frozen['discussion'], 'observed_at': 'changed'}))
        self.assertEqual(self.digest, cli.digest(self.plan))
        with self.assertRaises(FileExistsError):
            repair.freeze(**self.freeze_args)

    def test_launch_uses_feature_oid_from_trunk_and_frozen_issue_through_native_start(self):
        self.freeze()
        self.contract.write_text('independent owner file changed after freeze')
        result = self.launch()
        self.assertEqual(result['task'], str(self.task))
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.base)
        self.assertTrue(self.task.with_name(repair.ORIGIN).is_file())

    def test_contract_preserves_original_issue_line_endings_through_native_intake(self):
        self.issue = 'Observed partial minute.\r\nExpected 1.5 minutes.\r\n'
        raw = json.loads(self.contract.read_text())
        self.contract.write_text(json.dumps({**raw, 'issue': self.issue}))
        self.freeze()
        self.launch()
        self.assertEqual(self.frozen['contract']['issue'], self.issue)
        self.assertEqual(self.task.with_name('issue.txt').read_bytes(), self.issue.replace('\r\n', '\n').encode())

    def test_launch_refuses_changed_reply_metadata_added_reply_and_reanchoring_before_task_creation(self):
        self.freeze()
        original = deepcopy(self.comments)
        for edit in ({'body': 'new clarification'}, {'updatedAt': '2026-02-03T00:00:00Z'},
                     {'url': self.url + '#discussion_r9'}):
            with self.subTest(edit=edit):
                self.comments = deepcopy(original)
                self.comments[1].update(edit)
                with self.assertRaisesRegex(ValueError, 'changed since approval'):
                    self.launch()
        self.comments = deepcopy(original)
        self.comments.append({**original[1], 'id': 'LATE', 'url': self.url + '#discussion_r10'})
        with self.assertRaisesRegex(ValueError, 'changed since approval'):
            self.launch()
        self.comments = original
        self.page['line'] = 9
        with self.assertRaisesRegex(ValueError, 'changed since approval'):
            self.launch()
        self.assertFalse(self.task.parent.exists())

    def test_stale_or_resolved_or_closed_review_and_wrong_root_refuse(self):
        self.freeze()
        page = deepcopy(self.page)
        for update in ({'pullRequest': {**page['pullRequest'], 'headRefOid': 'b' * 40}},
                       {'pullRequest': {**page['pullRequest'], 'baseRefOid': 'a' * 40}},
                       {'pullRequest': {**page['pullRequest'], 'state': 'CLOSED'}},
                       {'isResolved': True}, {'isOutdated': True}):
            with self.subTest(update=update), self.assertRaises(repair.ERRORS):
                self.page = {**page, **update}
                self.launch()
        self.page = page
        with self.assertRaisesRegex(ValueError, 'root comment'):
            repair.freeze(**{**self.freeze_args, 'comment': 'REPLY'})
        self.assertFalse(self.task.parent.exists())

    def test_changed_approved_file_missing_git_commit_and_invalid_contract(self):
        self.freeze()
        raw = self.plan.read_bytes()
        self.plan.write_bytes(raw + b' ')
        with self.assertRaisesRegex(ValueError, 'approved.*digest'):
            self.launch()
        self.plan.write_bytes(raw)
        self.launch_args['checkout'] = self.root
        with self.assertRaises(cli.WorkbenchError):
            self.launch()
        self.contract.write_text(json.dumps({'kind': 'arbitrary', 'issue': 'x', 'criterion': self.criterion}))
        with self.assertRaisesRegex(ValueError, 'ordinary-functional'):
            repair.freeze(**self.freeze_args)
        self.assertFalse(self.task.exists())

    def test_post_launch_task_base_id_criterion_and_origin_cannot_be_substituted(self):
        self.freeze()
        self.launch()
        data = cli.read(self.task)
        for update in ({'id': 'another'}, {'base_commit': self.base}, {'criteria': []},
                       {'review_repair_origin_sha256': 'a' * 64}, {'require_regression': False}):
            with self.subTest(update=update), self.assertRaises(repair.ERRORS):
                cli.write(self.task, {**data, **update})
                repair.verify_origin(self.frozen, self.digest, self.task)
        cli.write(self.task, data)
        self.task.with_name('issue.txt').write_text('another owner issue')
        with self.assertRaisesRegex(repair.start.StartError, 'task input changed'):
            repair.verify_origin(self.frozen, self.digest, self.task)
