"""Publication must use the same partitioned review and its underlying evidence."""
from pathlib import Path
import hashlib
import json
from unittest import TestCase
from unittest.mock import Mock

import test_delivery as fixtures
from workbench import cli, delivery, publish, review_packets


class PacketDeliveryTests(TestCase):
    def setUp(self):
        self.f = fixtures.DeliveryTests()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.data = cli.read(self.f.task)
        self.item = delivery._independent_verification(self.data, self.f.head)
        self.event = {'type': 'partitioned-review', 'head': self.f.head,
                      'criteria_sha256': cli.criteria_digest(self.data),
                      'review': self.item['path'], 'review_packets': {'path': 'missing', 'sha256': 'f' * 64}}

    def test_missing_packet_receipt_cannot_fall_back_to_an_earlier_single_review(self):
        self.data['events'].append(self.event)
        with self.assertRaisesRegex(delivery.DeliveryError, 'independent PASS'):
            delivery._independent_verification(self.data, self.f.head)

    def test_stripping_event_after_admission_blocks_pr_write(self):
        expected = {**self.data, 'events': self.data['events'] + [self.event]}
        with self.assertRaisesRegex(publish.PublishError, 'partitioned review'):
            publish._local_remote_guard(self.f.task, expected, self.f.head, Mock(), 'alice/project',
                                        refactor_review=self.item)

    def test_unregistered_packet_fields_cannot_be_ignored_even_with_valid_runtime_reports(self):
        path = Path(self.item['path'])
        record = json.loads(path.read_bytes())
        record['packet_evidence'] = {'c1': [0]}
        path.write_text(json.dumps(record))
        self.item['sha256'] = cli.digest(path)
        with self.assertRaisesRegex(delivery.DeliveryError, 'independent PASS'):
            delivery._independent_verification(self.data, self.f.head)

    def complete_packets(self):
        f, data = self.f, self.data
        directory = f.task.parent
        path = Path(self.item['path'])
        report = json.loads(path.read_bytes())
        patch = delivery.candidate_diff(f.workspace, data['base_commit'], f.head)
        refs = report['reports']
        refs['DIFF'] = {'kind': 'git-diff', 'base': data['base_commit'], 'head': f.head,
                        'sha256': hashlib.sha256(patch).hexdigest()}
        sections = [('DIFF', patch.decode()), ('R1', Path(refs['R1']['path']).read_bytes().decode())]
        parts, manifest = review_packets.prepare(directory, base=data['base_commit'], head=f.head,
                                                 criteria=data['criteria'], sections=sections, reports=refs)

        def raw(reply):
            receipt = directory / 'final-review-model.json'
            receipt.write_text(json.dumps({'stdout': json.dumps(reply), 'exit_code': 0, 'timed_out': False}))
            return receipt

        for part in manifest['parts']:
            text = (parts / part['path']).read_text()
            quote = 'PASS' if part['section'] == 'R1' else '+fixed'
            self.assertIn(quote, text)
            reply = {'status': 'ready', 'part': part['index'], 'part_sha256': part['sha256'],
                     'observations': [{'criteria': ['c1'], 'reason': 'The fixture records its corrected behavior.',
                                       'quote': quote}]}
            review_packets.record_part(parts, manifest, part['index'], reply, raw(reply))
        packet = review_packets.finish(parts, manifest)
        mapping = {'c1': [part['index'] for part in manifest['parts'] if part['section'] == 'R1']}
        final = {'status': 'ready', 'verdict': 'PASS', 'assessments': report['assessments'],
                 'packet_evidence': mapping, 'packet_sha256': packet['sha256']}
        synthesis = review_packets.retain_synthesis(packet, directory, raw(final), final)
        report.update(review_packets=packet, packet_synthesis=synthesis, packet_evidence=mapping)
        path.write_text(json.dumps(report))
        self.item['sha256'] = cli.digest(path)
        self.data['events'].append({**self.event, 'review_packets': packet})
        cli.write(f.task, data)
        return parts

    def test_write_rechecks_raw_notes_after_a_valid_verdict(self):
        parts = self.complete_packets()
        accepted = delivery._independent_verification(self.data, self.f.head)
        self.assertEqual(accepted, self.item)
        (parts / 'raw-0000.json').unlink()
        with self.assertRaisesRegex(publish.PublishError, 'independent PASS'):
            publish._local_remote_guard(self.f.task, self.data, self.f.head, Mock(), 'alice/project',
                                        refactor_review=accepted)

    def test_only_partitioned_review_can_admit_a_larger_diff(self):
        repo = self.f.workspace
        base = self.f.head
        for size, allowed in [(35_000, True), (delivery.PARTITIONED_REVIEW_DIFF_BYTES + 1, False)]:
            with self.subTest(size=size):
                (repo / 'lookup-table.txt').write_text('a' * size)
                cli.git(repo, 'add', 'lookup-table.txt')
                cli.git(repo, 'commit', '-qm', 'Update catalog')
                head = cli.sha(repo, 'HEAD')
                with self.assertRaisesRegex(delivery.DeliveryError, 'too large'):
                    delivery.candidate_diff(repo, base, head)
                if allowed:
                    self.assertIn(b'a' * size, delivery.candidate_diff(repo, base, head, partitioned=True))
                else:
                    with self.assertRaisesRegex(delivery.DeliveryError, 'too large'):
                        delivery.candidate_diff(repo, base, head, partitioned=True)
