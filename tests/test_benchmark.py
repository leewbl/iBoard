import json
from pathlib import Path
import tempfile
import unittest

from workbench import benchmark, cli


DIGEST = 'a' * 64
BASE_IMAGE = 'sha256:' + 'b' * 64
NEW_IMAGE = 'sha256:' + 'c' * 64


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        cli.git(self.repo, 'init', '-q')
        cli.git(self.repo, 'config', 'user.name', 'Fixture')
        cli.git(self.repo, 'config', 'user.email', 'fixture@example.invalid')
        app = self.repo / 'app.js'
        app.write_text('runWork(); // old schedule\n')
        cli.git(self.repo, 'add', '.')
        cli.git(self.repo, 'commit', '-qm', 'baseline')
        self.base = cli.sha(self.repo, 'HEAD')
        app.write_text('runWork(); // new schedule\n')
        cli.git(self.repo, 'commit', '-qam', 'candidate')
        self.candidate = cli.sha(self.repo, 'HEAD')
        self.helpers = self.root / 'helpers'
        self.helpers.mkdir()
        for name in ('measure.mjs', 'profile.mjs', 'whole.mjs'):
            (self.helpers / name).write_text(f'// {name}\n')
        self.spec = {'claim': 'Compare checked elapsed time.', 'scope': 'end-to-end',
                     'configuration': 'Fixed fixture, release configuration.',
                     'production_tuning': 'Both use the same release command and limits.',
                     'minimum_delta_pct': 5, 'rounds': 5,
                     'workload': {'helper': 'measure.mjs', 'input': 'A fixed input.',
                                  'completed': 10, 'digest': DIGEST, 'max_ops_per_second': 1000,
                                  'plausibility': 'Fixture cap from host configuration.'},
                     'profile': 'profile.mjs'}
        self.calls = []
        self.override = {}
        self.base_times = [100, 102, 99, 100, 101]
        self.candidate_times = [60, 63, 61, 62, 64]

    def attest(self, repo, image, timeout, *, commit):
        self.assertEqual((repo, commit), (self.repo, self.base))
        return BASE_IMAGE

    def derive(self, repo, base, head, image, timeout):
        self.assertEqual((repo, base, head, image), (self.repo, self.base, self.candidate, BASE_IMAGE))
        return NEW_IMAGE

    def sandbox(self, path, image, command, timeout, **options):
        name = Path(command[-1]).name
        self.assertTrue(options['workspace_read_only'])
        self.assertEqual(options['source_root'], '/app')
        self.assertEqual([file.name for file in Path(path).iterdir()], [name])
        counter = self.calls.count((image, name))
        self.calls.append((image, name))
        values = self.base_times if image == BASE_IMAGE else self.candidate_times
        record = {'kind': 'iboard-benchmark', 'unit': 'ms', 'elapsed_ms': values[counter % len(values)],
                  'completed': 10, 'errors': 0, 'digest': DIGEST}
        if name == 'profile.mjs':
            record.update(kind='iboard-benchmark-profile', limiter='Fixture scheduler wait',
                          hotspot={'path': 'app.js', 'contains': 'runWork()'},
                          observations=[{'metric': 'scheduler wait', 'value': 20, 'unit': 'ms'}])
        record.update(self.override)
        return {'image': image, 'command': command, 'stdout': json.dumps(record) + '\n', 'exit_code': 0,
                'elapsed_seconds': .2, 'container_created': True, 'cleanup_confirmed': True,
                'workspace_read_only': True}

    def invoke(self, name, **overrides):
        manifest = self.root / 'contract.json'
        manifest.write_text(json.dumps(self.spec))
        arguments = dict(repo=self.repo, base=self.base, revision=self.candidate, image='runtime:local',
                         helpers=self.helpers, manifest=manifest, out=self.root / name,
                         sandbox=self.sandbox, attester=self.attest, derive=self.derive)
        return benchmark.run(**(arguments | overrides))

    def test_alternating_runs_report_median_and_range_and_exclude_profiling(self):
        result = self.invoke('compare')
        self.assertEqual(result['outcome'], 'faster')
        self.assertEqual(self.calls[:10], [(BASE_IMAGE, 'measure.mjs'), (NEW_IMAGE, 'measure.mjs')] * 5)
        self.assertEqual(self.calls[-2:], [(BASE_IMAGE, 'profile.mjs'), (NEW_IMAGE, 'profile.mjs')])
        self.assertEqual(result['comparisons']['workload']['baseline'], {'median_ms': 100, 'range_ms': [99, 102]})
        self.assertEqual(result['comparisons']['workload']['candidate'], {'median_ms': 62, 'range_ms': [60, 64]})
        self.assertEqual(result['profiles']['candidate']['source']['line'], 1)
        for sample in result['samples']:
            self.assertEqual(cli.digest(self.root / 'compare' / sample['report']), sample['sha256'])

    def declare_decision(self):
        self.spec['decision'] = {
            'action': 'Adopt the candidate if it reduces median elapsed time by the material threshold.',
            'noise_floor_pct': 5, 'noise_basis': 'Expected upper bound from idle-host repeatability trials.'}

    def test_explanation_requires_a_predeclared_decision_and_noise_floor(self):
        with self.assertRaisesRegex(ValueError, 'decision'):
            self.invoke('undeclared', explain_number=True)
        self.assertFalse(self.calls)
        self.declare_decision()
        self.spec['decision']['noise_floor_pct'] = True
        with self.assertRaisesRegex(ValueError, 'noise floor'):
            self.invoke('invalid', explain_number=True)
        self.assertFalse(self.calls)

    def test_disjoint_ranges_with_an_outlier_cannot_authorize_a_decision(self):
        self.declare_decision()
        self.base_times = [100, 100, 100, 101, 145]
        self.candidate_times = [90, 90, 90, 90, 91]
        report = self.invoke('noisy', explain_number=True)
        self.assertEqual(report['outcome'], 'inconclusive')
        result = report['comparisons']['workload']
        self.assertEqual(result['spread_pct'], 45)
        self.assertEqual(result['delta_pct'], 10)
        self.assertEqual(result['observed'], 'inconclusive')
        self.assertIn('spread', ' '.join(report['issues']))
        self.assertEqual(len(report['samples']), 10)
        self.assertEqual(report['decision'], self.spec['decision'])

    def test_default_comparison_checks_variation_in_both_directions(self):
        for direction, baseline, candidate in (
            ('faster', [100, 100, 100, 101, 145], [90, 90, 90, 90, 91]),
            ('slower', [90, 90, 90, 90, 91], [100, 100, 100, 101, 145]),
        ):
            with self.subTest(direction=direction):
                self.base_times, self.candidate_times = baseline, candidate
                report = self.invoke(direction)
                self.assertEqual(report['outcome'], 'no-measurable-difference')
                comparison = report['comparisons']['workload']
                self.assertGreater(comparison['spread_pct'], abs(comparison['delta_pct']))

    def test_predeclared_noise_floor_and_observed_spread_are_separate(self):
        self.declare_decision()
        self.spec['decision']['noise_floor_pct'] = 12
        self.base_times = [100] * 5
        self.candidate_times = [90] * 5
        report = self.invoke('below-floor', explain_number=True)
        self.assertEqual(report['outcome'], 'no-measurable-difference')
        self.assertEqual(report['comparisons']['workload']['spread_pct'], 0)
        self.spec['decision']['noise_floor_pct'] = 5
        self.assertEqual(self.invoke('above-floor')['outcome'], 'faster')

    def test_same_commit_control_with_excess_spread_is_inconclusive(self):
        self.declare_decision()
        self.base_times = [90, 100, 101, 110, 99]
        report = self.invoke('noisy-control', revision=self.base)
        self.assertEqual(report['outcome'], 'inconclusive')
        self.assertIn('same-commit', ' '.join(report['issues']))

    def test_same_commit_overlapping_samples_do_not_claim_a_benefit(self):
        result = self.invoke('control', revision=self.base)
        self.assertEqual(result['outcome'], 'no-measurable-difference')
        self.assertEqual(set(result['images'].values()), {BASE_IMAGE})

    def test_unmeasured_limiter_tuning_and_real_user_path_prevent_directional_claim(self):
        del self.spec['profile']
        self.spec.update(scope='component', production_tuning=None)
        result = self.invoke('under-evidenced')
        self.assertEqual(result['outcome'], 'inconclusive')
        self.assertEqual(result['comparisons']['workload']['observed'], 'faster')
        self.assertEqual(len(result['issues']), 3)

    def ballpark(self, name, **overrides):
        return self.invoke(name, **(dict(ballpark=True, revision=self.base, base=None) | overrides))

    def single_contract(self):
        self.spec = {key: self.spec[key] for key in ('claim', 'scope', 'configuration', 'workload')}
        self.spec['claim'] = 'Estimate one checked invocation of the fixture.'
        self.spec['workload']['max_ops_per_second'] = 10000
        self.base_times = [2]

    def process_clock(self, *args, **options):
        self.assertTrue(options['measure_process'])
        report = self.sandbox(*args, **options)
        container = 'd' * 64
        report.update(create_stdout=container + '\n', create_stdout_truncated=False, process_timing={
            'source': 'docker-container-state', 'container_id': container,
            'started_at': '2026-11-30T01:00:00.000000000Z',
            'finished_at': '2026-11-30T01:00:00.080000000Z', 'elapsed_ms': 80.0,
        })
        return report

    def test_requested_ballpark_uses_one_pinned_process_time_and_retains_helper_output(self):
        self.single_contract()
        report = self.ballpark('single', sandbox=self.process_clock)
        self.assertEqual(report['outcome'], 'ballpark', report['issues'])
        self.assertEqual(report['commits'], {'revision': self.base})
        self.assertEqual(self.calls, [(BASE_IMAGE, 'measure.mjs')])
        self.assertNotIn('comparisons', report)
        sample, = report['samples']
        self.assertEqual(sample['measurement']['elapsed_ms'], 80)
        self.assertEqual(sample['measurement']['timing_scope'], 'container-start-to-exit')
        receipt = self.root / 'single' / sample['report']
        self.assertEqual(cli.digest(receipt), sample['sha256'])
        self.assertEqual(json.loads(json.loads(receipt.read_text())['stdout'])['elapsed_ms'], 2)

    def test_ballpark_preserves_failures_and_cannot_fall_back_to_the_helper_timer(self):
        self.single_contract()
        for name, bad_record, runner in (
            ('missing-clock', {}, self.sandbox),
            ('wrong-output', {'digest': 'e' * 64}, self.process_clock),
            ('failed-work', {'errors': 1}, self.process_clock),
            ('skipped-work', {'completed': 0}, self.process_clock),
        ):
            with self.subTest(name=name):
                self.override = bad_record
                result = self.ballpark(name, sandbox=runner)
                self.assertEqual(result['outcome'], 'inconclusive')
                sample, = result['samples']
                self.assertNotIn('measurement', sample)
                self.assertTrue((self.root / name / sample['report']).is_file())

    def test_ballpark_clock_must_belong_to_the_created_container(self):
        self.single_contract()
        def swapped(*args, **options):
            receipt = self.process_clock(*args, **options)
            receipt['process_timing']['container_id'] = 'f' * 64
            return receipt

        report = self.ballpark('swapped', sandbox=swapped)
        self.assertEqual(report['outcome'], 'inconclusive')
        self.assertNotIn('measurement', report['samples'][0])

    def test_single_measurement_cannot_be_used_to_choose_between_versions(self):
        self.single_contract()
        for args in ({'base': self.candidate}, {'explain_number': True}):
            with self.assertRaises(ValueError):
                self.ballpark('invalid', **args)
        for key, value in (('rounds', 1), ('minimum_delta_pct', 5),
                           ('end_to_end', self.spec['workload']), ('decision', {})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.spec[key] = value
                try:
                    self.ballpark('invalid')
                finally:
                    del self.spec[key]
        with self.assertRaises(ValueError):
            self.invoke('invalid-comparison')
        self.assertFalse(self.calls)

    def test_work_errors_digest_and_ceiling_are_checked_before_reporting_time(self):
        for index, fields in enumerate(({'errors': 1}, {'digest': 'b' * 64}, {'completed': 0},
                                        {'elapsed_ms': .005}, {'elapsed_ms': 215})):
            with self.subTest(fields=fields):
                self.override = fields
                result = self.invoke(f'bad-{index}')
                self.assertEqual(result['outcome'], 'inconclusive')
                self.assertFalse(result['comparisons'])
                self.assertTrue((self.root / f'bad-{index}' / result['samples'][0]['report']).exists())
