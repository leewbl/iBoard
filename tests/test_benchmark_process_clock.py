import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from runner.sandbox import SandboxError, container_process_elapsed_ms, run_sandbox


class BenchmarkProcessClockTests(unittest.TestCase):
    container_id = 'ad' * 32
    start = '2026-02-02T03:04:05.998999999Z'
    finish = '2026-02-02T03:04:06.000000001Z'

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.workspace = Path(scratch.name)
        self.calls = []
        self.created_id = self.container_id
        self.state = {'Status': 'exited', 'ExitCode': 0, 'OOMKilled': False,
                      'StartedAt': self.start, 'FinishedAt': self.finish}

    def invoke(self, argv, **options):
        self.calls.append(argv)
        if argv[1:3] == ['context', 'inspect']:
            return subprocess.CompletedProcess(argv, 0, stdout='unix:///var/run/docker.sock')
        if argv[1:3] == ['image', 'inspect']:
            return subprocess.CompletedProcess(argv, 0, stdout='null')
        if argv[1] == 'create':
            options['stdout'].write((self.created_id + '\n').encode())
        elif argv[1] == 'start':
            options['stdout'].write(b'{"process_timing": {"elapsed_ms": 0.01}}\n')
        elif argv[1:3] == ['container', 'inspect']:
            self.assertEqual(argv[3:], ['--format', '{{json .State}}', self.created_id])
            options['stdout'].write(json.dumps(self.state).encode())
        elif argv[1] != 'rm':
            self.fail(f'unexpected command {argv}')
        return subprocess.CompletedProcess(argv, 0)

    def run_measurement(self, enabled=True):
        return run_sandbox(self.workspace, 'example:local', ['printf', 'result'], 10,
                           invoke=self.invoke, find_executable=lambda _: 'docker', measure_process=enabled)

    def test_reads_the_created_containers_clock_before_removal(self):
        report = self.run_measurement()
        self.assertEqual(report['process_timing'], {
            'source': 'docker-container-state', 'container_id': self.container_id,
            'started_at': self.start, 'finished_at': self.finish, 'elapsed_ms': 1.000002})
        self.assertEqual([argv[1] for argv in self.calls[-3:]], ['start', 'container', 'rm'])
        self.assertTrue(report['cleanup_confirmed'])

    def test_the_clock_is_opt_in(self):
        self.assertNotIn('process_timing', self.run_measurement(enabled=False))
        self.assertFalse(any(argv[1:3] == ['container', 'inspect'] for argv in self.calls))

    def test_inspection_must_belong_to_the_created_container(self):
        self.created_id = 'unusable identifier'
        report = self.run_measurement()
        self.assertNotIn('process_timing', report)
        self.assertIn('identify the container', report['error'])
        self.assertTrue(report['cleanup_confirmed'])

    def test_incomplete_or_conflicting_status_cannot_supply_a_clock(self):
        good = self.state.copy()
        for patch in ({'Status': 'running'}, {'ExitCode': 1}, {'ExitCode': False}, {'OOMKilled': True},
                      {'StartedAt': None}, {'FinishedAt': self.start}):
            with self.subTest(patch=patch):
                self.state = dict(good, **patch)
                report = self.run_measurement()
                self.assertNotIn('process_timing', report)
                self.assertIn('error', report)
                self.assertTrue(report['cleanup_confirmed'])

    def test_rejects_inverted_unset_and_invalid_timestamps(self):
        invalid = ((self.finish, self.start), (self.finish, self.finish),
                   ('0001-01-01T00:00:00Z', self.finish), ('2026-02-30T00:00:00Z', self.finish),
                   ('2026-02-02T03:04:05.9989999999Z', self.finish), ('2026-02-02', self.finish))
        for start, finish in invalid:
            with self.subTest(start=start, finish=finish), self.assertRaises(SandboxError):
                container_process_elapsed_ms(start, finish)
        self.assertEqual(container_process_elapsed_ms('2026-02-02T03:04:05+00:00', self.finish),
                         1000.000001)
