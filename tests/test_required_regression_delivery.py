"""Required test-first mode must survive delivery guards and a change of baseline."""
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

from test_task_replay import ReplayFixture
from workbench import cli, delivery, publish, tdd
from workbench.workflow import run_check


class RequiredRegressionReplayTests(ReplayFixture):
    spec = {'path': 'tests/state.regression.test.mjs', 'red': 'WRONG_STATE', 'green': 'CORRECT_STATE',
            'source': "import assert from 'node:assert/strict';\n"
                      "import {readFileSync} from 'node:fs';\n"
                      "assert.equal(readFileSync('code', 'utf8').trim(), 'fixed', 'WRONG_STATE');\n"
                      "console.log('CORRECT_STATE');\n"}

    def prepare_review(self):
        self.image = 'sha256:' + 'a' * 64
        for path in (self.task, self.task.with_name('input-stage.json')):
            data = cli.read(path)
            data['require_regression'] = True
            if 'run_settings' in data:
                data['run_settings']['image'] = self.image
            else:
                data['regression_settings'] = {'image': self.image, 'source_mode': 'workspace', 'memory_mb': 2048,
                                               'candidate_image': None, 'build_source_image': False}
            cli.write(path, data)

    def model(self, workspace, prompt, timeout, *, read_only):
        answer = super().model(workspace, prompt, timeout, read_only=read_only)
        result = json.loads(answer['stdout'])
        if 'reproduction' in result:
            result['tdd'] = self.spec
        if 'assessments' in result:
            result['assessments'][0]['evidence'].extend(tdd.REPORTS)
        answer['stdout'] = json.dumps(result)
        return answer

    def check(self, **kwargs):
        kind, actor = kwargs['kind'], kwargs['actor']
        if kind not in tdd.KINDS:
            return super().check(**kwargs)

        def runner(workspace, image, command, timeout, **options):
            self.assertEqual(options['regression_source'], self.spec['source'].encode())
            workspace = Path(workspace)
            head = cli.sha(workspace, 'HEAD')
            self.calls.append((kind, actor, head))
            red = (workspace / 'code').read_text().strip() != 'fixed'
            return {'command': command, 'workspace': str(workspace), 'image': image, 'memory_mb': options.get('memory_mb', 2048),
                    'container_created': True, 'cleanup_confirmed': True, 'workspace_read_only': True,
                    'create_stdout': hashlib.sha256(f'{head}-{kind}-{actor}'.encode()).hexdigest(),
                    'create_stdout_truncated': False, 'regression_sha256': tdd.digest(self.spec),
                    'stdout': '' if red else 'CORRECT_STATE', 'stderr': 'AssertionError: WRONG_STATE' if red else '',
                    'exit_code': 1 if red else 0}
        return run_check(**kwargs, runner=runner)

    def test_changed_intake_environment_cannot_reuse_previous_acceptance(self):
        data = cli.read(self.task)
        head = self.source_state['candidate_commit']
        review = delivery._independent_verification(data, head)
        record = json.loads(Path(review['path']).read_bytes())
        self.assertEqual(record['regression_settings'], data['regression_settings'])
        reports = record['reports']
        red = [reports[label]['path'] for label in ('TDD_RED_OWNER', 'TDD_RED')]
        stage_path = self.task.with_name('input-stage.json')
        stage = cli.read(stage_path)
        for change in ({'image': 'sha256:' + 'b' * 64}, {'source_mode': 'image'}, {'memory_mb': 4096}):
            with self.subTest(change=change):
                settings = {**data['regression_settings'], **change}
                cli.write(stage_path, {**stage, 'run_settings': {**stage['run_settings'], **change}})
                with self.assertRaisesRegex(publish.PublishError, 'frozen intake'):
                    publish._local_remote_guard(self.task, data, head, Mock(), 'example/fork', refactor_review=review)

                amended = {**data, 'regression_settings': settings}
                with self.assertRaisesRegex(delivery.DeliveryError, 'frozen environment'):
                    delivery.validate_regression_baseline(amended, red, review['actor'])
                with self.assertRaisesRegex(delivery.DeliveryError, 'frozen environment'):
                    delivery.validate_regression(amended, head, reports, record['assessments'], review['actor'])
                with self.assertRaisesRegex(delivery.DeliveryError, 'independent PASS'):
                    delivery._independent_verification(amended, head)
        cli.write(stage_path, stage)
        self.assertEqual(delivery._independent_verification(data, head), review)

    def test_passing_candidate_runs_at_a_different_memory_limit_cannot_authorize_writes(self):
        data = cli.read(self.task)
        head = self.source_state['candidate_commit']
        approved = delivery._independent_verification(data, head)
        review_path = Path(approved['path'])
        review = json.loads(review_path.read_bytes())
        reports = review['reports']
        for label in ('TDD_GREEN_OWNER', 'TDD_GREEN'):
            ref = reports[label]
            path = Path(ref['path'])
            report = cli.read(path)
            report['memory_mb'] = data['regression_settings']['memory_mb'] + 128
            cli.write(path, report)
            ref['sha256'] = cli.digest(path)
            next(row for row in data['evidence'] if row['path'] == ref['path'])['sha256'] = ref['sha256']
        review_path.write_text(json.dumps(review))
        approved['sha256'] = cli.digest(review_path)
        cli.write(self.task, data)
        red = [reports[label]['path'] for label in ('TDD_RED_OWNER', 'TDD_RED')]
        delivery.validate_regression_baseline(data, red, approved['actor'])
        with self.assertRaisesRegex(delivery.DeliveryError, 'frozen environment'):
            delivery.validate_regression(data, head, reports, review['assessments'], approved['actor'])
        with self.assertRaisesRegex(publish.PublishError, 'independent PASS'):
            publish._local_remote_guard(self.task, data, head, Mock(), 'example/fork', refactor_review=approved)

    def test_new_main_repeats_four_runs_and_rejects_downgrade_or_reuse_before_publication(self):
        result = self.verify()
        self.assertEqual(result['status'], 'verified', result)
        task = Path(result['task'])
        data = cli.read(task)
        self.assertIs(data['require_regression'], True)
        state = cli.read(task.with_name('autopilot.json'))
        self.assertIs(state['require_regression'], True)
        self.assertEqual(state['regression_settings'], cli.read(self.task)['regression_settings'])
        self.assertEqual(data['regression_settings'], state['regression_settings'])
        self.assertEqual(data['regression_test'], self.spec)
        head = cli.sha(data['repo'], 'HEAD')
        observed = [(call[0], call[2]) for call in self.calls if isinstance(call, tuple) and call[0] in tdd.KINDS]
        self.assertEqual(observed,
                         [('tdd-red', self.base)] * 2 + [('tdd-green', head)] * 2)
        review = delivery._independent_verification(data, head)
        reports = json.loads(Path(review['path']).read_bytes())['reports']
        fresh = {cli.read(Path(reports[label]['path']))['create_stdout'] for label in
                 ('TDD_RED_OWNER', 'TDD_RED', 'TDD_GREEN_OWNER', 'TDD_GREEN')}
        self.assertEqual(len(fresh), 4)
        weakened = data.copy()
        del weakened['regression_test']
        self.assertIn('required focused regression test is missing', cli.evidence_gate(weakened, head)[1])
        with self.assertRaisesRegex(delivery.DeliveryError, 'required focused regression'):
            delivery._independent_verification(weakened, head)
        del weakened['require_regression']
        cli.write(task, weakened)
        with self.assertRaisesRegex(publish.PublishError, 'approved new bug intake'):
            publish._local_remote_guard(task, data, head, Mock(), 'example/fork', refactor_review=review)

        red = [reports[label]['path'] for label in ('TDD_RED_OWNER', 'TDD_RED')]
        copy = cli.read(Path(red[1]))
        copy['create_stdout'] = cli.read(Path(red[0]))['create_stdout']
        cli.write(Path(red[1]), copy)
        next(item for item in data['evidence'] if item['path'] == red[1])['sha256'] = cli.digest(red[1])
        with self.assertRaisesRegex(delivery.DeliveryError, 'fresh Docker container'):
            delivery.validate_regression_baseline(data, red, review['actor'])
