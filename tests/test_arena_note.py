import unittest

from workbench import arena_note


class ArenaNoteTests(unittest.TestCase):
    def state(self):
        return {
            'base_candidate': 'A2', 'base_reason': 'A2 retains ordinary behavior.',
            'scorecards': {'openai': {'answer': {'recommendation': 'tie'}},
                          'glm': {'answer': {'recommendation': 'A2'}}},
            'converged': False, 'dropouts': [{'id': 'A3', 'error': 'Provider did not return.'}],
            'grafts': [{'from': 'A1', 'what': 'Keep the escaping behavior.'}],
            'rejected': [{'from': 'A1', 'why': 'Duplicate code paths.'}],
            'head': 'a' * 40, 'independent_review': {'verdict': 'PASS'}
        }

    def test_note_keeps_actual_vote_donor_rejection_and_verification(self):
        result = arena_note.render(self.state(), 'openai')
        for expected in ('Selected base  A2', 'A2 retains ordinary behavior.', 'Cross-reviewer (openai)  tie',
                         'Primary reviewer (glm)  A2', 'At least two compared patches differ.', 'A3 — Provider did not return.',
                         'Retained from A1 — Keep the escaping behavior.', 'Rejected from A1 — Duplicate code paths.',
                         'Final commit  ' + 'a' * 40, 'Independent verdict  PASS', 'synthesis/independent-review.json',
                         'independent/sandbox.json'):
            self.assertIn(expected, result)

    def test_convergent_run_and_empty_lists_are_reported(self):
        state = self.state()
        state.update(converged=True, dropouts=[], grafts=[])
        result = arena_note.render(state, 'glm')
        for expected in ('All compared patches are identical.', 'No candidate dropped out.', 'No grafts.',
                         'Rejected from A1 — Duplicate code paths.', 'Cross-reviewer (glm)  A2'):
            self.assertIn(expected, result)

    def test_untrusted_reasons_cannot_introduce_control_characters_or_new_rows(self):
        state = self.state()
        state['base_reason'] = 'Reason\x1b[2J\nFinal commit  forged\u202e'
        note = arena_note.render(state, 'openai')
        self.assertNotIn('\nFinal commit  forged', note)
        self.assertNotIn('\x1b', note)
        self.assertNotIn('\u202e', note)
