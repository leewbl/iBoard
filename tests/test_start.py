import json
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from workbench import autopilot, cli, start, delivery, publish, workflow


class StartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.issue = self.root / 'issue.txt'
        self.issue.write_text('Explicit failure and acceptance details.\n')
        self.kwargs = dict(task_id='case', repo=self.root, issue_file=self.issue, source='user report',
                           kind='bug', surface='non-ui', iterations=2, seconds=120, image='local-image',
                           tasks_root=self.root / 'tasks', workspaces_root=self.root / 'workspaces')
        self.called = []

    def tearDown(self):
        self.tmp.cleanup()

    def prepare(self, **kwargs):
        self.called.append(('prepare', kwargs))
        task = self.root / 'tasks' / 'case' / 'task.json'
        task.parent.mkdir(parents=True)
        cli.write(task, {'schema': cli.SCHEMA, 'status': 'running', 'started_at': cli.now(),
                         'limits': {'seconds': 120, 'iterations': 2}, 'iterations': 0, 'events': []})
        return {'task': str(task), 'workspace': str(self.root / 'workspace'), 'base_commit': 'abc'}

    def drive(self, task, request, image, **kwargs):
        self.called.append(('run', request.read_text(), image, kwargs))
        return {'phase': 'delivery'}

    def test_invalid_memory_is_rejected_before_task_preparation(self):
        for memory in (True, False, 127, 8193, 7168.0, '7168', None):
            with self.subTest(memory=memory):
                with self.assertRaises(start.StartError):
                    start.start(**self.kwargs, memory_mb=memory, prepare=self.prepare, run=self.drive)
                self.assertEqual(self.called, [])

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess(
        [], 0, json.dumps([{'Id': 'sha256:' + 'a' * 64}]).encode()))
    def test_required_regression_is_recorded_and_a_downgraded_intake_cannot_resume(self, process, which):
        start.start(**self.kwargs, require_regression=True, prepare_only=True, prepare=self.prepare)
        task = self.root / 'tasks/case/task.json'
        intake = task.with_name('input-stage.json')
        data = cli.read(task)
        self.assertIs(data['require_regression'], True)
        self.assertIs(cli.read(intake)['require_regression'], True)
        self.assertEqual(cli.read(intake)['run_settings']['image'], 'sha256:' + 'a' * 64)
        self.assertEqual(data['regression_policy'], 'criterion-v1')
        self.assertEqual(cli.read(intake)['regression_policy'], 'criterion-v1')
        for value in [None, 'unknown']:
            changed = {**data, 'regression_policy': value}
            if value is None:
                del changed['regression_policy']
            cli.write(task, changed)
            with self.assertRaisesRegex(start.StartError, 'criterion policy'):
                start.resume_task(task, run=self.drive)
        del data['require_regression']
        cli.write(task, data)
        with self.assertRaisesRegex(start.StartError, 'regression'):
            start.resume_task(task, run=self.drive)
        self.assertEqual([call[0] for call in self.called], ['prepare'])

    def test_required_regression_only_accepts_a_boolean_for_a_new_bug(self):
        for overrides in ({'require_regression': 1}, {'kind': 'feature'}, {'verification_target': {}}):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(start.StartError, 'regression'):
                start.start(**{**self.kwargs, 'require_regression': True, **overrides},
                            prepare=self.prepare, run=self.drive)
        self.assertFalse(self.called)

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    def test_required_regression_pins_both_explicit_image_references(self, which):
        images = ['sha256:' + char * 64 for char in ('a', 'b')]
        inspections = [subprocess.CompletedProcess([], 0, json.dumps([{'Id': image}]).encode()) for image in images]
        with patch.object(start.subprocess, 'run', side_effect=inspections):
            start.start(**self.kwargs, require_regression=True, prepare_only=True, source_mode='image',
                        candidate_image='local-candidate', prepare=self.prepare)
        settings = cli.read(self.root / 'tasks/case/input-stage.json')['run_settings']
        self.assertEqual([settings['image'], settings['candidate_image']], images)
        task = self.root / 'tasks/case/task.json'
        data = cli.read(task)
        self.assertEqual(data['regression_settings'], {key: value for key, value in settings.items() if key != 'pr_repo'})
        data['kind'] = 'bug'
        cli.write(task, data)
        stage = cli.read(task.with_name('input-stage.json'))
        for change in ({'memory_mb': 8192}, {'candidate_image': images[0]}, {'image': images[1]},
                       {'build_source_image': True, 'candidate_image': None}, {'build_source_image': 0}):
            with self.subTest(change=change):
                stage['run_settings'] = {**settings, **change}
                cli.write(task.with_name('input-stage.json'), stage)
                with self.assertRaisesRegex(start.StartError, 'regression settings'):
                    start.resume_task(task, run=self.drive)
                self.assertEqual(cli.read(task)['status'], 'paused')
        self.assertFalse(any(call[0] == 'run' for call in self.called))

    def test_refactor_only_prepares_the_frozen_base_and_records_its_binding(self):
        from workbench import refactor, refactor_delivery
        base, image = 'b' * 40, 'sha256:' + 'c' * 64
        contract = {'path': str(self.root / 'contract.json'), 'sha256': 'd' * 64}
        plan = {'baseline': base, 'image': image, 'memory_mb': 2048}

        def prepare(**kwargs):
            self.assertEqual(kwargs['base_commit'], base)
            info = self.prepare(**kwargs)
            task = Path(info['task'])
            data = cli.read(task)
            data.update(kind='refactor', base_commit=base, criteria=[], criterion_changes=[])
            cli.write(task, data)
            return info

        options = {**self.kwargs, 'kind': 'refactor', 'source_mode': 'image', 'build_source_image': True}
        with self.assertRaisesRegex(start.StartError, 'needs its frozen contract'):
            start.start(**options, prepare=prepare, run=self.drive)
        self.assertEqual(self.called, [])
        with patch.object(refactor_delivery, 'bind', return_value=contract), \
                patch.object(refactor_delivery, 'contract', return_value=plan), \
                patch.object(refactor, 'load_frozen', return_value=(plan, {}, {}, set())), \
                patch.object(start.shutil, 'which', return_value='/usr/bin/tool'), \
                patch.object(start.subprocess, 'run', return_value=subprocess.CompletedProcess(
                    [], 0, json.dumps([{'Id': image}]).encode())):
            start.start(**options, prepare=prepare, run=self.drive, refactor_contract=contract['path'],
                        refactor_contract_sha256=contract['sha256'])
        task = self.root / 'tasks/case/task.json'
        self.assertEqual(cli.read(task)['refactor_contract'], contract)
        self.assertEqual(cli.read(task.parent / 'input-stage.json')['refactor_contract'], contract)
        self.assertEqual(cli.read(task)['criteria'][0]['id'], cli.REFACTOR_CRITERION)
        self.assertEqual(self.called[-1][2], image)

    @patch('workbench.feature_arena.resolve', return_value={'status': 'blocked'})
    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess([], 0))
    def test_feature_comparison_blocks_before_creating_a_task_and_uses_its_budget(self, process, which, resolve):
        options = {**self.kwargs, 'kind': 'feature'}
        with self.assertRaisesRegex(start.StartError, 'Arena comparison blocked'):
            start.start(**options, feature_manifest='manifest.json', feature_sha256='f' * 64,
                        feature_arena_out=self.root / 'comparison', prepare=self.prepare, run=self.drive)
        self.assertEqual(self.called, [])
        args, kwargs = resolve.call_args
        self.assertEqual(args, ('manifest.json', 'f' * 64, options['repo'], self.issue, self.root / 'comparison'))
        self.assertGreater(kwargs['seconds_limit'], 0)
        self.assertLessEqual(kwargs['seconds_limit'], options['seconds'])

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess([], 0))
    def test_explicit_seven_gib_is_retained_for_resume(self, process, which):
        def fail(*args, **kwargs):
            raise autopilot.AutopilotError('temporary failure')
        with self.assertRaises(start.StartError):
            start.start(**self.kwargs, memory_mb=7168, prepare=self.prepare, run=fail)
        task = self.root / 'tasks/case/task.json'
        self.assertEqual(cli.read(task.parent / 'input-stage.json')['run_settings']['memory_mb'], 7168)
        self.assertEqual(cli.read(task)['impact_review'], 'runtime-v1')
        start.resume_task(task, run=self.drive)
        self.assertEqual(self.called[-1][3]['memory_mb'], 7168)

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess([], 0))
    def test_snapshots_request_and_runs_on_prepared_task(self, process, which):
        result = start.start(**self.kwargs, pr_repo='alice/fork', required_ci_workflows=['CI', 'Security Review'],
                             prepare=self.prepare, run=self.drive)
        self.assertEqual(result['phase'], 'delivery')
        self.assertEqual(self.called[0][1]['source'], 'user report')
        self.assertEqual(self.called[0][1]['required_ci_workflows'], ['CI', 'Security Review'])
        self.assertEqual(self.called[1][1], self.issue.read_text())
        self.assertEqual(self.called[1][3]['pr_repo'], 'alice/fork')
        self.assertEqual((self.root / 'tasks/case/issue.txt').stat().st_mode & 0o777, 0o600)

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess([], 0))
    def test_failure_preserves_task_path(self, process, which):
        def fail(*args, **kwargs):
            raise autopilot.AutopilotError('verification failed')
        with self.assertRaisesRegex(start.StartError, 'task retained at .*task.json'):
            start.start(**self.kwargs, prepare=self.prepare, run=fail)
        self.assertTrue((self.root / 'tasks/case/issue.txt').exists())

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess([], 0))
    def test_plain_task_resumes_with_saved_execution_settings(self, process, which):
        def fail(*args, **kwargs):
            raise autopilot.AutopilotError('temporary failure')
        with self.assertRaises(start.StartError):
            start.start(**self.kwargs, pr_repo='alice/fork', required_ci_workflows=['CI'],
                        memory_mb=3072, prepare=self.prepare, run=fail)
        task = self.root / 'tasks/case/task.json'
        result = start.resume_task(task, run=self.drive)
        self.assertEqual(result['phase'], 'delivery')
        self.assertEqual(self.called[-1][2], 'local-image')
        self.assertEqual(self.called[-1][3]['pr_repo'], 'alice/fork')
        self.assertEqual(self.called[-1][3]['memory_mb'], 3072)

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess([], 0))
    def test_plain_task_resume_rejects_changed_input(self, process, which):
        def fail(*args, **kwargs):
            raise autopilot.AutopilotError('temporary failure')
        with self.assertRaises(start.StartError):
            start.start(**self.kwargs, prepare=self.prepare, run=fail)
        task = self.root / 'tasks/case/task.json'
        (task.parent / 'issue.txt').write_text('altered request')
        with self.assertRaisesRegex(start.StartError, 'prepared task input changed'):
            start.resume_task(task, run=self.drive)
        self.assertEqual(cli.read(task)['status'], 'paused')

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess([], 0))
    def test_supplied_log_is_snapshotted_and_included_as_untrusted_data(self, process, which):
        log = self.root / 'failure.log'
        log.write_text('request failed: 503\n')
        start.start(**self.kwargs, log_files=[log], prepare=self.prepare, run=self.drive)
        self.assertIn('request failed: 503', self.called[1][1])
        self.assertIn('UNTRUSTED DATA', self.called[1][1])
        inputs = self.root / 'tasks/case/inputs'
        self.assertEqual((inputs / 'log-1.txt').read_bytes(), log.read_bytes())
        item = json.loads((inputs / 'manifest.json').read_text())['logs'][0]
        self.assertEqual(item['sha256'], hashlib.sha256(log.read_bytes()).hexdigest())
        self.assertEqual((inputs / 'log-1.txt').stat().st_mode & 0o777, 0o600)

    def test_invalid_log_is_rejected_before_workspace_creation(self):
        log = self.root / 'binary.log'
        log.write_bytes(b'\xff')
        with self.assertRaisesRegex(start.StartError, 'UTF-8'):
            start.start(**self.kwargs, log_files=[log], prepare=self.prepare, run=self.drive)
        self.assertEqual(self.called, [])

    def test_delivery_requires_workflows_before_preparing_workspace(self):
        with self.assertRaisesRegex(start.StartError, 'required_ci_workflows'):
            start.start(**self.kwargs, pr_repo='alice/fork', prepare=self.prepare, run=self.drive)
        self.assertEqual(self.called, [])

    def test_cli_collects_repeated_required_workflow_names(self):
        args = ['--id', 'case', '--repo', str(self.root), '--issue-file', str(self.issue),
                '--source', 'test', '--kind', 'bug', '--surface', 'non-ui', '--iterations', '1',
                '--seconds', '120', '--image', 'local-image', '--pr-repo', 'alice/fork',
                '--required-ci-workflow', 'CI', '--required-ci-workflow', 'Security Review']
        with patch.object(start, 'start', return_value={'phase': 'complete'}) as run:
            start.main(args)
        self.assertEqual(run.call_args.kwargs['required_ci_workflows'], ['CI', 'Security Review'])

    def test_cli_collects_explicit_skip_policy_and_reason(self):
        args = ['--id', 'case', '--repo', str(self.root), '--issue-file', str(self.issue),
                '--source', 'test', '--kind', 'bug', '--surface', 'non-ui', '--iterations', '1',
                '--seconds', '120', '--image', 'local-image', '--pr-repo', 'alice/fork',
                '--required-ci-workflow', 'CI', '--ci-skip-policy', 'openclaw-selected-v1',
                '--ci-skip-reason', 'prove unselected lanes']
        with patch.object(start, 'start', return_value={'phase': 'complete'}) as run:
            start.main(args)
        self.assertEqual(run.call_args.kwargs['ci_skip_policy'], 'openclaw-selected-v1')
        self.assertEqual(run.call_args.kwargs['ci_skip_reason'], 'prove unselected lanes')

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    def test_input_retrieval_consumes_task_budget(self, which):
        initial = datetime(2026, 1, 1, tzinfo=timezone.utc)
        class Clock:
            count = 0
            @classmethod
            def now(cls, tz):
                cls.count += 1
                return initial if cls.count <= 2 else initial + timedelta(seconds=3)
        options = {**self.kwargs, 'issue_file': None, 'issue_url': 'https://github.com/alice/repo/issues/1',
                   'source': None, 'seconds': 2}
        with patch('workbench.start.datetime', Clock):
            with self.assertRaisesRegex(start.StartError, 'time limit'):
                start.start(**options, fetch=lambda url, timeout: 'issue', prepare=self.prepare, run=self.drive)
        self.assertEqual(self.called, [])

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess([], 0))
    def test_screenshot_is_snapshotted_and_described_as_untrusted(self, process, which):
        screenshot = self.root / 'error.png'
        data = b'\x89PNG\r\n\x1a\nexample'
        screenshot.write_bytes(data)
        seen = []
        def describe(content, timeout):
            seen.append(content)
            return 'Visible error: connection refused'
        start.start(**self.kwargs, screenshot_files=[screenshot], prepare=self.prepare, run=self.drive, vision=describe)
        self.assertEqual(seen, [data])
        self.assertIn('connection refused', self.called[1][1])
        self.assertIn('NOT VERIFICATION EVIDENCE', self.called[1][1])
        inputs = self.root / 'tasks/case/inputs'
        self.assertEqual((inputs / 'screenshot-1.png').read_bytes(), data)
        manifest = json.loads((inputs / 'manifest.json').read_text())
        self.assertEqual(manifest['screenshots'][0]['sha256'], hashlib.sha256(data).hexdigest())

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess([], 0))
    def test_resume_after_vision_failure_reuses_prior_description(self, process, which):
        first = self.root / 'first.png'; first.write_bytes(b'\x89PNG\r\n\x1a\nfirst')
        second = self.root / 'second.png'; second.write_bytes(b'\x89PNG\r\n\x1a\nsecond')
        calls = []
        def failing(content, timeout):
            calls.append(content)
            if len(calls) == 2:
                raise RuntimeError('vision unavailable')
            return 'first observation'
        with self.assertRaisesRegex(start.StartError, 'vision unavailable'):
            start.start(**self.kwargs, screenshot_files=[first, second], prepare=self.prepare,
                        run=self.drive, vision=failing)
        task = self.root / 'tasks/case/task.json'
        self.assertEqual(cli.read(task)['status'], 'paused')
        self.assertEqual(cli.read(task.parent / 'input-stage.json')['descriptions'], ['first observation'])
        retry = []
        result = start.resume_input(task, run=self.drive,
                                    vision=lambda data, timeout: retry.append(data) or 'second observation')
        self.assertEqual(result['phase'], 'delivery')
        self.assertEqual(retry, [second.read_bytes()])
        self.assertIn('first observation', self.called[-1][1])
        self.assertIn('second observation', self.called[-1][1])

    @patch('workbench.start.shutil.which', return_value='/usr/bin/tool')
    @patch('workbench.start.subprocess.run', return_value=subprocess.CompletedProcess([], 0))
    def test_resume_rejects_altered_screenshot(self, process, which):
        screenshot = self.root / 'image.png'; screenshot.write_bytes(b'\x89PNG\r\n\x1a\noriginal')
        def fail(*args):
            raise RuntimeError('vision unavailable')
        with self.assertRaises(start.StartError):
            start.start(**self.kwargs, screenshot_files=[screenshot], prepare=self.prepare, run=self.drive, vision=fail)
        task = self.root / 'tasks/case/task.json'
        (task.parent / 'inputs/screenshot-1.png').write_bytes(b'changed')
        with self.assertRaisesRegex(start.StartError, 'snapshot changed'):
            start.resume_input(task, run=self.drive, vision=lambda *args: 'description')
        self.assertEqual(cli.read(task)['status'], 'paused')

    def test_legacy_resume_missing_stage_preserves_paused_task(self):
        task = self.root / 'tasks' / 'case' / 'task.json'
        task.parent.mkdir(parents=True)
        original = {'schema': cli.SCHEMA, 'status': 'paused', 'started_at': cli.now(),
                    'limits': {'seconds': 120, 'iterations': 2}, 'iterations': 0, 'events': []}
        cli.write(task, original)
        with self.assertRaisesRegex(start.StartError, 'input-stage.json is missing or unsafe'):
            start.resume_task(task, run=self.drive)
        self.assertEqual(cli.read(task), original)
        self.assertFalse(self.called)

    def test_resume_does_not_override_expired_budget(self):
        task = self.root / 'expired.json'
        cli.write(task, {'schema': cli.SCHEMA, 'status': 'paused', 'started_at': '2000-01-01T00:00:00+00:00',
                         'limits': {'seconds': 60, 'iterations': 1}, 'iterations': 0, 'events': []})
        with self.assertRaisesRegex(start.StartError, 'budget exceeded'):
            start.resume_input(task, run=self.drive, vision=lambda *args: 'description')
        self.assertEqual(cli.read(task)['status'], 'paused')

    def test_resume_does_not_pause_running_task(self):
        task = self.root / 'running.json'
        cli.write(task, {'schema': cli.SCHEMA, 'status': 'running', 'events': []})
        with self.assertRaisesRegex(start.StartError, 'only paused tasks'):
            start.resume_task(task, run=self.drive)
        self.assertEqual(cli.read(task)['status'], 'running')
        self.assertFalse(self.called)

    def test_concurrent_process_cannot_resume_or_run_same_task(self):
        task = self.root / 'locked.json'
        cli.write(task, {'schema': cli.SCHEMA, 'status': 'paused', 'events': []})
        code = ('import sys; from workbench.task_lock import task_lock; '
                'lock = task_lock(sys.argv[1]); lock.__enter__(); '
                'print("locked", flush=True); sys.stdin.readline(); lock.__exit__(None, None, None)')
        process = subprocess.Popen([sys.executable, '-c', code, str(task)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(process.stdout.readline().strip(), 'locked')
            with self.assertRaisesRegex(start.StartError, 'already being operated on'):
                start.resume_task(task, run=self.drive)
            with self.assertRaisesRegex(OSError, 'already being operated on'):
                autopilot.run(task, self.issue, 'image')
            with self.assertRaisesRegex(OSError, 'already being operated on'):
                publish.publish(task, 'alice/project')
            with self.assertRaisesRegex(OSError, 'already being operated on'):
                delivery.guarded_merge(task, 'alice/project', 1)
            with self.assertRaisesRegex(OSError, 'already being operated on'):
                workflow.run_check(task=task, kind='test-result', image='image', command=['true'],
                                   timeout=1, expect_exit=0, marker='', actor='test', description='test')
            result = subprocess.run([sys.executable, str(Path(cli.__file__)), 'pause', '--task', str(task),
                                     '--reason', 'test'], capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 2)
            self.assertIn('already being operated on', result.stderr)
            self.assertEqual(cli.read(task)['status'], 'paused')
            self.assertFalse(self.called)
        finally:
            process.communicate('\n', timeout=5)
        self.assertEqual(process.returncode, 0)

    def test_invalid_input_is_rejected_before_creating_workspace(self):
        self.kwargs['surface'] = 'unknown'
        with self.assertRaisesRegex(start.StartError, 'surface'):
            start.start(**self.kwargs, prepare=self.prepare, run=self.drive)
        self.assertEqual(self.called, [])

    @patch('workbench.start.subprocess.run')
    def test_github_issue_fetch_is_explicit_and_rejects_pull_requests(self, process):
        process.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(
            {'number': 4, 'title': 'Issue', 'body': 'Description'}), stderr='')
        result = start.read_issue_url('https://github.com/alice/project/issues/4')
        self.assertIn('Description', result)
        process.return_value.stdout = json.dumps({'number': 4, 'pull_request': {}, 'title': 'PR'})
        with self.assertRaisesRegex(start.StartError, 'does not identify an issue'):
            start.read_issue_url('https://github.com/alice/project/issues/4')
        with self.assertRaises(start.StartError):
            start.read_issue_url('https://github.com.evil.test/alice/project/issues/4')
