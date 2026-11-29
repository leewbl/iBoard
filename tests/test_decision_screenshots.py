import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
import zlib

from workbench import cli, decisions, decision_review, visual_pixels


def screenshot(pixels):
    return (visual_pixels._SIGNATURE
            + visual_pixels._chunk(b'IHDR', struct.pack('>IIBBBBB', 2, 1, 8, 2, 0, 0, 0))
            + visual_pixels._chunk(b'tEXt', b'Comment\0private-fixture-metadata')
            + visual_pixels._chunk(b'IDAT', zlib.compress(b'\0' + pixels))
            + visual_pixels._chunk(b'IEND', b''))


class DecisionScreenshotsTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.task = self.root / 'task.json'
        cli.write(self.task, {'schema': cli.SCHEMA, 'id': 'sample', 'repo': str(self.root)})
        self.run = decisions.begin(self.task)
        decisions.retain_stage(self.task, self.run, 'verify', cli.now(), {
            'provider': 'zhipu', 'model': 'fixture', 'exit_code': 0, 'stdout': 'Captured the result screen.'})
        self.proofs = [self.root / 'first.png', self.root / 'second.PNG']
        for path, pixels in zip(self.proofs, [bytes(6), b'\xff\xff\xff\0\0\0']):
            path.write_bytes(screenshot(pixels))
            decisions.record(self.task, self.run, 'verify', 'The screen contained two colors.',
                             'Inspected the result screen.', decisions.artifact(self.task, path), 'Confirmed.')

    def review(self, fn, selected=()):
        return decision_review.review(self.task, self.run, 'gpt-fixture', reviewer=fn, inspect_images=selected)

    @staticmethod
    def response():
        return {'decisions': [{'row': n, 'verdict': 'supported', 'reason': 'Recorded the result.',
                               'transcript_quote': 'Captured the result screen.', 'citations': ['T1', f'E{n}']} for n in (3, 4)], 'gaps': []}

    def test_hash_only_rows_cannot_be_reported_supported(self):
        with self.assertRaises(decisions.DecisionError):
            self.review(lambda *a: self.response())
        self.assertFalse(list(self.root.glob('decision-review-*.json')))

    def test_submit_frozen_pixels_in_selected_order_and_render_flags(self):
        retained = []
        def inspect(prompt, model, timeout, *, images):
            retained.extend(map(Path, images))
            self.assertEqual(len(retained), 2)
            data = json.loads(prompt.split('\n\n', 1)[-1])
            for target, info, row in zip(retained, data['attachments'], (4, 3)):
                self.assertNotIn(target, self.proofs)
                self.assertNotIn(b'private-fixture-metadata', target.read_bytes())
                self.assertEqual(info['source_sha256'], cli.digest(self.proofs[row - 3]))
                self.assertEqual(info['submitted_sha256'], cli.digest(target))
                self.assertEqual((info['width'], info['height'], info['row'], info['uniform']), (2, 1, row, row == 3))
            answer = self.response()
            answer['decisions'][0].update(image='I2', observation='Only black pixels.', verdict='contradicted')
            answer['decisions'][1].update(image='I1', observation='Both black and white are present.')
            return answer
        result = self.review(inspect, (4, 3))
        self.assertTrue(all(not p.exists() for p in retained))
        self.assertTrue(result['attention'])
        self.assertEqual([item['row'] for item in result['attachments']], [4, 3])
        saved = cli.read(result['report'])
        self.assertEqual(saved['attachments'], result['attachments'])
        text = decision_review.attention_markdown(result)
        self.assertIn('reviewed by gpt-fixture', text)
        self.assertIn('Row 3', text)
        self.assertIn('Only black pixels.', text)
        self.assertNotIn('Row 4', text)

    def test_unsubmitted_images_are_qualified_in_handoff(self):
        def inspect(*args):
            report = self.response()
            for row in report['decisions']:
                row.update(verdict='uncertain', reason='I inspected the screen and saw a badge.')
            return report
        result = self.review(inspect)
        text = decision_review.attention_markdown(result)
        self.assertIn('Inspection limited', text)
        self.assertNotIn('saw a badge', text)

    def test_rejects_stale_input_and_swapped_visual_citation(self):
        for change in ('stale', 'swap', 'no transcript'):
            with self.subTest(change=change):
                saved = self.proofs[0].read_bytes()
                def inspect(prompt, model, timeout, *, images):
                    result = self.response()
                    for row, item in enumerate(result['decisions'], 1):
                        item.update(image=f'I{row}', observation='Compared the two pixels.')
                    if change == 'stale':
                        self.proofs[0].write_bytes(self.proofs[1].read_bytes())
                        self.assertNotEqual(Path(images[0]).read_bytes(), Path(images[1]).read_bytes())
                    elif change == 'swap':
                        result['decisions'][0]['image'] = 'I2'
                    else:
                        result['decisions'][0]['citations'] = ['E3']
                    return result
                try:
                    with self.assertRaises(decisions.DecisionError):
                        self.review(inspect, (3, 4))
                finally:
                    self.proofs[0].write_bytes(saved)
                self.assertFalse(list(self.root.glob('decision-review-*.json')))

    def test_gamma_survives_and_unsupported_profiles_stop_before_transmission(self):
        raw = self.proofs[0].read_bytes()
        gamma = visual_pixels._chunk(b'gAMA', struct.pack('>I', 45455))
        for name, chunk in [('gamma', gamma), ('profile', visual_pixels._chunk(b'iCCP', b'RGB\0\0payload'))]:
            path = self.root / (name + '.png')
            path.write_bytes(raw[:33] + chunk + raw[33:])
            decisions.record(self.task, self.run, 'verify', 'Check the color.', 'Match pixel interpretation.',
                             decisions.artifact(self.task, path), 'Captured.')
        rows = decisions.audit(self.task, run=self.run)['rows']
        from workbench import decision_images
        attachment, = decision_images.capture(self.root, rows, [5])
        self.assertIn(gamma, attachment[1])
        self.assertNotIn(b'private-fixture-metadata', attachment[1])
        with self.assertRaisesRegex(decisions.DecisionError, 'sRGB export'):
            self.review(lambda *a, **kw: self.fail('profile sent'), [6])

    def test_invalid_selections_stop_before_provider(self):
        def unexpected(*args, **kwargs):
            self.fail('provider was called for an invalid selection')
        for selection in ((3, 3), (2,), (97,), (3, 4, 5, 6, 7)):
            with self.subTest(selection=selection), self.assertRaises(decisions.DecisionError):
                self.review(unexpected, selection)
        self.proofs[0].write_bytes(b'invalid')
        with self.assertRaises(decisions.DecisionError):
            self.review(unexpected, (3,))
