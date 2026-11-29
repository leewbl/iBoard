"""Route native Claude Code principle skills into the stages that apply them."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PHASES = {
    'principle-attack-the-premise': ('repair', 'premise-diagnosis'),
    'principle-boundary-discipline': ('implementation',),
    'principle-build-the-lever': ('plan', 'implementation'),
    'principle-encode-lessons-in-structure': ('repair',),
    'principle-exhaust-the-design-space': ('plan',),
    'principle-experience-first': ('plan', 'final-review'),
    'principle-explain-the-number': ('plan', 'final-review'),
    'principle-fix-root-causes': ('baseline-review', 'repair'),
    'principle-foundational-thinking': ('plan',),
    'principle-guard-the-context-window': ('baseline-review', 'repair', 'final-review'),
    'principle-laziness-protocol': ('implementation',),
    'principle-make-operations-idempotent': ('implementation', 'final-review'),
    'principle-migrate-callers-then-delete-legacy-apis': ('implementation', 'final-review'),
    'principle-minimize-reader-load': ('implementation',),
    'principle-model-the-domain': ('plan', 'implementation'),
    'principle-never-block-on-the-human': ('implementation', 'repair'),
    'principle-outcome-oriented-execution': ('plan', 'final-review'),
    'principle-prove-it-works': ('baseline-review', 'final-review'),
    'principle-redesign-from-first-principles': ('plan',),
    'principle-separate-before-serializing-shared-state': ('plan', 'implementation'),
    'principle-sequence-verifiable-units': ('plan',),
    'principle-subtract-before-you-add': ('implementation',),
    'principle-test-behavior-not-implementation': ('baseline-review', 'final-review'),
    'principle-type-system-discipline': ('implementation', 'final-review'),
}


def _skill_body(path):
    header, separator, body = path.read_text(encoding='utf-8').partition('\n---\n')
    if not header.startswith('---\n') or not separator or not body.strip():
        raise ValueError(f'invalid principle skill: {path}')
    return body.strip()


PRINCIPLES = {
    f'skills/{name}/SKILL.md': (phases, _skill_body(ROOT / 'skills' / name / 'SKILL.md'))
    for name, phases in PHASES.items()
}
