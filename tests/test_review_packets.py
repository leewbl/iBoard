import json
from pathlib import Path
import tempfile
from unittest import TestCase

from workbench import cli, review_packets as packets


class EvidencePacketsTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.criteria = [{'id': 'clock', 'text': 'Time is rounded down', 'revision': 1}]
        self.source = self.root / 'original.json'
        self.original = '{"observed":"计时器显示59秒"}\r\n'
        self.source.write_bytes(self.original.encode())
        self.reports = {'R5': {'path': str(self.source), 'sha256': cli.digest(self.source)}}
        self.raw = self.root / 'final-review-model.json'
        self.sections = [('ISSUE', 'line one\r\n' + '甲' * 24_000 + '最后'), ('EMPTY', ''), ('R5', self.original)]

    def freeze(self):
        return packets.prepare(self.root, base='a' * 40, head='b' * 40, criteria=self.criteria,
                               sections=self.sections, reports=self.reports)

    def raw_reply(self, reply):
        self.raw.write_text(json.dumps({'exit_code': 0, 'timed_out': False,
                                        'stdout': 'Original findings.\n```json\n' + json.dumps(reply) + '\n```'}))

    def observe(self, directory, manifest, index, *, quote=None):
        part = manifest['parts'][index]
        text = (directory / part['path']).read_bytes().decode()
        reply = {'status': 'ready', 'part': index, 'part_sha256': part['sha256'],
                 'observations': [{'criteria': ['clock'], 'quote': text[:20] if quote is None else quote,
                                   'reason': 'Observed text in the reviewed section.'}]}
        self.raw_reply(reply)
        return packets.record_part(directory, manifest, index, reply, self.raw)

    def completed(self):
        directory, manifest = self.freeze()
        for part in manifest['parts']:
            self.observe(directory, manifest, part['index'])
        return directory, manifest, packets.finish(directory, manifest)

    def verify(self, ref):
        return packets.verify(ref, self.root, 'a' * 40, 'b' * 40, self.criteria, self.reports)

    def test_roundtrip_preserves_unicode_crlf_empty_sections_and_raw_observations(self):
        directory, manifest, ref = self.completed()
        for name, original in self.sections:
            body = b''.join((directory / p['path']).read_bytes() for p in manifest['parts'] if p['section'] == name)
            self.assertEqual(body, original.encode())
        self.assertGreater(len(manifest['parts']), 2)
        self.assertEqual(len(self.verify(ref)), len(manifest['parts']))
        for other in ({'head': 'c' * 40}, {'criteria': [{**self.criteria[0], 'revision': 2}]},
                      {'reports': {'R1': self.reports['R5']}}):
            binding = dict(base='a' * 40, head='b' * 40, criteria=self.criteria, reports=self.reports)
            with self.subTest(other=other), self.assertRaises(packets.PacketError):
                packets.verify(ref, self.root, **{**binding, **other})

    def test_absent_report_and_unreviewed_or_replaced_parts_are_rejected(self):
        directory, manifest = self.freeze()
        self.observe(directory, manifest, 0)
        with self.assertRaisesRegex(packets.PacketError, 'missing'):
            packets.finish(directory, manifest)
        for part in manifest['parts'][1:]:
            self.observe(directory, manifest, part['index'])
        ref = packets.finish(directory, manifest)
        raw = directory / 'raw-0000.json'
        raw.write_bytes(raw.read_bytes() + b' ')
        with self.assertRaisesRegex(packets.PacketError, 'changed'):
            self.verify(ref)
        raw.write_bytes(raw.read_bytes()[:-1])
        source_bytes = self.source.read_bytes()
        self.source.unlink()
        with self.assertRaisesRegex(packets.PacketError, 'original packet report R5'):
            self.verify(ref)
        self.source.write_bytes(source_bytes)
        p0 = directory / 'part-0000.txt'
        p0.unlink()
        p0.symlink_to(directory / 'part-0001.txt')
        with self.assertRaisesRegex(packets.PacketError, 'redirected'):
            self.verify(ref)

    def test_unrelated_quote_spliced_report_and_untrusted_model_receipt_stop_review(self):
        directory, manifest = self.freeze()
        with self.assertRaisesRegex(packets.PacketError, 'exact quote'):
            self.observe(directory, manifest, 0, quote='unobserved behavior')
        with self.assertRaisesRegex(packets.PacketError, 'create a new'):
            self.observe(directory, manifest, 0)
        self.sections[-1] = ('R5', 'copied from some other report')
        with self.assertRaisesRegex(packets.PacketError, 'R5 differs'):
            self.freeze()
        self.sections[-1] = ('R5', self.original)
        directory, manifest = self.freeze()
        reply = {'status': 'blocked', 'reason': 'missing original observation'}
        self.raw_reply(reply)
        with self.assertRaisesRegex(packets.PacketError, 'blocked: missing'):
            packets.record_part(directory, manifest, 0, reply, self.raw)
        with self.assertRaisesRegex(packets.PacketError, 'differs from the original'):
            packets.record_part(directory, manifest, 1, {**reply, 'reason': 'edited'}, self.raw)
        other = self.raw.with_name('implementation-model.json')
        self.raw.rename(other)
        with self.assertRaisesRegex(packets.PacketError, 'misplaced'):
            packets.record_part(directory, manifest, 1, reply, other)

    def test_coverage_and_original_synthesis_must_support_the_same_claim(self):
        directory, manifest, ref = self.completed()
        index = next(p['index'] for p in manifest['parts'] if p['section'] == 'R5')
        claims = [{'id': 'clock', 'verdict': 'PASS', 'evidence': ['R5']}]
        coverage = {'clock': [index]}
        arguments = [ref, self.root, 'a' * 40, 'b' * 40, self.criteria, self.reports, claims]
        packets.verify_coverage(*arguments, coverage)
        for bad in ({}, {'clock': [index, index]}, {'clock': [False]}, {'clock': [0]}):
            with self.subTest(bad=bad), self.assertRaises(packets.PacketError):
                packets.verify_coverage(*arguments, bad)
        reply = {'status': 'ready', 'verdict': 'PASS', 'packet_sha256': ref['sha256'],
                 'assessments': claims, 'packet_evidence': coverage}
        self.raw_reply(reply)
        final = packets.retain_synthesis(ref, self.root, self.raw, reply)
        packets.verify_synthesis(final, ref, self.root, claims, coverage)
        for bad_claims, bad_coverage in ((claims, {}), ([], coverage)):
            with self.assertRaisesRegex(packets.PacketError, 'original packet verdict'):
                packets.verify_synthesis(final, ref, self.root, bad_claims, bad_coverage)
        with self.assertRaisesRegex(packets.PacketError, 'changed'):
            packets.verify_synthesis(final, {**ref, 'sha256': '0' * 64}, self.root, claims, coverage)

    def test_indexed_passages_preserve_json_escaping_and_bound_combined_prompt_size(self):
        # A model may render these as ordinary quotes or newlines when asked to copy JSON verbatim.
        text = json.dumps({'line': 'quoted "line"\nnext line', 'state': '零'}, ensure_ascii=False)
        self.sections = [('CRITERIA_HISTORY', text), ('R5', self.original)]
        directory, manifest = self.freeze()
        part = manifest['parts'][0]
        reason = 'The historical criterion retains its original escaped value.'
        reply = {'status': 'ready', 'part': 0, 'part_sha256': part['sha256'],
                 'observations': [{'criteria': ['clock'], 'passage': 0, 'reason': reason}]}
        self.raw_reply(reply)
        expected = [{'criteria': ['clock'], 'quote': text, 'reason': reason}]
        self.assertEqual(packets.record_part(directory, manifest, 0, reply, self.raw), expected)
        self.assertEqual((directory / 'raw-0000.json').read_bytes(), self.raw.read_bytes())
        self.assertNotIn('quote', reply['observations'][0])
        self.observe(directory, manifest, 1)
        self.assertEqual(self.verify(packets.finish(directory, manifest))[0], expected)
        dense_lines = ('x\n' * 12_000)
        long_lines = ('a' * 262 + '\n') * 91 + '\n' * 67
        for chunk in (dense_lines, long_lines, '证' * 24_000):
            parts = packets.indexed_passages(chunk)
            self.assertLessEqual(len(parts), 92)
            self.assertTrue(all(0 < len(item) <= 350 and item in chunk for item in parts))
        self.assertEqual(packets.indexed_passages('  \n\t'), [])

    def test_unrecognized_or_ambiguous_passage_indices_are_rejected(self):
        for citation in ({'passage': -1}, {'passage': True}, {'passage': '0'},
                         {'passage': 99_999}, {'quote': 'line', 'passage': 0}, {}):
            with self.subTest(citation=citation):
                directory, manifest = self.freeze()
                first = manifest['parts'][0]
                reply = {'status': 'ready', 'part': 0, 'part_sha256': first['sha256'],
                         'observations': [{'criteria': ['clock'], 'reason': 'reviewed original issue', **citation}]}
                self.raw_reply(reply)
                with self.assertRaises(packets.PacketError):
                    packets.record_part(directory, manifest, 0, reply, self.raw)
