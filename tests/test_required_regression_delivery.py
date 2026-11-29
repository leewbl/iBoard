"""Required test-first mode must survive delivery guards and a change of baseline."""
from argparse import Namespace
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

from test_task_replay import ReplayFixture
from workbench import autonomous_run, cli, delivery, publish, task_replay, tdd
from workbench.workflow import run_check


class RequiredRegressionFixture(ReplayFixture):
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


class RequiredRegressionReplayTests(RequiredRegressionFixture):
    def test_bound_receipt_cannot_be_downgraded_to_legacy_contract_for_publication(self):
        data = cli.read(self.task)
        head = self.source_state['candidate_commit']
        accepted = delivery._independent_verification(data, head)
        review = Path(accepted['path'])
        record = json.loads(review.read_bytes())
        record.update(regression_policy='criterion-v1', regression_criterion='fixed')
        cli.write(review, record)
        accepted['sha256'] = cli.digest(review)
        cli.write(self.task, data)
        with self.assertRaisesRegex(publish.PublishError, 'independent PASS'):
            publish._local_remote_guard(self.task, data, head, Mock(), 'example/fork', refactor_review=accepted)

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

class BoundRegressionDeliveryTests(RequiredRegressionFixture):
    spec = {**RequiredRegressionFixture.spec, 'criterion': 'fixed'}

    def prepare_review(self):
        super().prepare_review()
        for path in (self.task, self.task.with_name('input-stage.json')):
            record = cli.read(path)
            record['regression_policy'] = 'criterion-v1'
            if path == self.task:
                cli.criterion_add(Namespace(id='neighbor', text='The neighboring command still passes.',
                                            reason='Preserve adjacent behavior.'), record)
            cli.write(path, record)

    def model(self, workspace, prompt, timeout, *, read_only):
        answer = super().model(workspace, prompt, timeout, read_only=read_only)
        result = json.loads(answer['stdout'])
        if 'actual baseline run' in prompt:
            result['regression_criterion'] = 'fixed'
        if 'assessments' in result:
            result['assessments'].append({'id': 'neighbor', 'verdict': 'PASS', 'reason': 'Neighbor printed PASS.',
                                          'evidence': ['R5']})
        answer['stdout'] = json.dumps(result)
        return answer

    def test_an_unrelated_passing_row_cannot_take_the_regression_evidence(self):
        data = cli.read(self.task)
        head = self.source_state['candidate_commit']
        accepted = delivery._independent_verification(data, head)
        path = Path(accepted['path'])
        record = json.loads(path.read_bytes())
        self.assertEqual(record['regression_criterion'], 'fixed')
        reports = record['reports']
        record['assessments'][0]['evidence'] = ['R4']
        record['assessments'][1]['evidence'].extend(tdd.REPORTS)
        with self.assertRaises(delivery.DeliveryError):
            delivery.validate_regression(data, head, reports, record['assessments'], accepted['actor'])
        cli.write(path, record)
        accepted['sha256'] = cli.digest(path)
        cli.write(self.task, data)
        self.assertTrue(any('independent PASS' in error for error in cli.evidence_gate(data, head)[1]))
        with self.assertRaisesRegex(publish.PublishError, 'independent PASS'):
            publish._local_remote_guard(self.task, data, head, Mock(), 'example/fork', refactor_review=accepted)

    def test_baseline_proof_is_bound_to_the_original_behavior_and_criterion_revision(self):
        data = cli.read(self.task)
        head = self.source_state['candidate_commit']
        accepted = delivery._independent_verification(data, head)
        record = json.loads(Path(accepted['path']).read_bytes())
        reports = record['reports']
        red = [reports[label]['path'] for label in ('TDD_RED_OWNER', 'TDD_RED')]
        for label in ('TDD_RED_OWNER', 'TDD_RED', 'TDD_GREEN_OWNER', 'TDD_GREEN'):
            self.assertEqual(cli.read(Path(reports[label]['path']))['regression_criterion'], data['criteria'][0])
        changed_text = {**data['criteria'][0], 'text': 'Process starts.', 'revision': 2}
        for amended in ({**data, 'criteria': [changed_text, data['criteria'][1]]},
                        {**data, 'regression_test': {**self.spec, 'criterion': 'neighbor'}}):
            with self.assertRaisesRegex(delivery.DeliveryError, 'frozen acceptance criterion'):
                delivery.validate_regression_baseline(amended, red, accepted['actor'])
        ref = record['regression_baseline_review']
        Path(ref['path']).write_text('{}')
        with self.assertRaisesRegex(publish.PublishError, 'independent PASS'):
            publish._local_remote_guard(self.task, data, head, Mock(), 'example/fork', refactor_review=accepted)

    def test_approved_queue_rejects_a_downgraded_intake_or_retargeted_plan(self):
        plan = cli.read(Path(self.member['plan']))
        data, stage = autonomous_run._assert_task(self.task, plan, {})
        retargeted = {**self.source_state['plan'], 'tdd': {**self.spec, 'criterion': 'neighbor'}}
        with self.assertRaisesRegex(task_replay.ReplayError, 'reviewed acceptance contract'):
            task_replay._snapshot(self.task, data, stage, {**self.source_state, 'plan': retargeted}, self.member)
        del data['regression_policy'], stage['regression_policy']
        cli.write(self.task, data)
        cli.write(self.task.with_name('input-stage.json'), stage)
        with self.assertRaisesRegex(autonomous_run.RunError, 'task inputs'):
            autonomous_run._assert_task(self.task, plan, {})

    def test_replay_requires_a_fresh_review_and_runs_for_the_same_selected_criterion(self):
        result = self.verify()
        self.assertEqual(result['status'], 'verified', result)
        replay = Path(result['task'])
        data = cli.read(replay)
        self.assertEqual(data['regression_policy'], 'criterion-v1')
        self.assertEqual(data['regression_test']['criterion'], 'fixed')
        head = cli.sha(data['repo'], 'HEAD')
        record = json.loads(Path(delivery._independent_verification(data, head)['path']).read_bytes())
        self.assertEqual(record['regression_policy'], 'criterion-v1')
        self.assertEqual(record['regression_criterion'], 'fixed')
        self.assertEqual(Path(record['regression_baseline_review']['path']).parent, replay.parent)
        for label in tdd.REPORTS:
            path = Path(record['reports'][label]['path'])
            self.assertEqual(path.parent, replay.parent)
            self.assertEqual(cli.read(path)['regression_criterion']['id'], 'fixed')
