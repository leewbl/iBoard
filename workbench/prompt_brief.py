"""Turn explicit user wording into an inspectable, read-only task brief."""

import argparse
import json

from workbench.automate_me import _read
from workbench.prompt_profiles import PSTACK_COMMIT


SOURCE = 'skills/poteto-help/references/prompting.md'
COMPARISONS = ('equals', 'contains', 'excludes', 'at-most', 'at-least')
QUESTIONS = {
    'goal': 'What problem or result should the work address?',
    'checks': 'Which observable result and expectation distinguish success from failure?',
    'proof': 'Which output, stored value, recording or measurement should the agent return?',
    'constraints': 'Which actions has the user allowed or restricted?',
}


def _source(label, path):
    text = _read(path, 32_768).decode('utf-8')
    if not text.strip() or any(not c.isprintable() and c not in '\r\n\t' for c in text):
        raise ValueError('choose a nonempty, readable UTF-8 request')
    return {'label': label, 'text': text}


def _quote(phrase, sources, *, whole_line=False):
    if not phrase.strip() or not phrase.isprintable():
        raise ValueError('use a nonempty, single-line quotation')
    locations = [f"{source['label']}:{n}"
                 for source in sources for n, line in enumerate(source['text'].splitlines(), 1)
                 if (phrase.strip() == line.strip() if whole_line else phrase in line)]
    if not locations:
        raise ValueError(f'constraint must quote an entire source line: {phrase!r}' if whole_line else
                         f'phrase missing from the selected user messages: {phrase!r}')
    return {'text': phrase, 'lines': locations}


def prepare(args):
    sources = [_source('request', args.request)]
    sources.extend(_source(f'follow-up-{n}', path) for n, path in enumerate(args.follow_up, 1))
    brief = {'source': SOURCE, 'pstack_commit': PSTACK_COMMIT,
             'scope': 'follow-up' if args.follow_up else 'new-task', 'effect': 'read-only brief',
             'messages': sources}
    for field in ('goal', 'proof', 'context', 'constraints'):
        brief[field] = [_quote(phrase, sources, whole_line=(field == 'constraints')) for phrase in getattr(args, field)]
    if not brief['goal']:
        # A short original message can stand as its own goal without guessing which clauses matter.
        lines = [line for line in sources[0]['text'].splitlines() if line.strip()]
        if len(lines) == 1:
            brief['goal'] = [_quote(lines[0], sources)]
    brief['checks'] = []
    for observable, comparison, expectation in args.check:
        if comparison not in COMPARISONS or observable.strip() == expectation.strip():
            raise ValueError('name distinct observation and expectation phrases and choose a supported comparison')
        brief['checks'].append({'observe': _quote(observable, sources), 'comparison': comparison,
                                'expect': _quote(expectation, sources)})
    brief['open_questions'] = {field: question for field, question in QUESTIONS.items() if not brief[field]}
    return brief


def _display(item):
    return f"{item['text']} [{', '.join(item['lines'])}]"


def render(brief):
    lines = [f"Task brief ({brief['scope']})", 'Preparing this brief grants no execution or publication authority.']
    for key, label in [('goal', 'Goal'), ('checks', 'Proposed done checks'), ('proof', 'Requested evidence'),
                       ('context', 'Known context'), ('constraints', 'Quoted constraints and authority')]:
        lines.extend(('', label))
        if not brief[key]:
            lines.append('  Unspecified.')
        for row in brief[key]:
            value = (f"{_display(row['observe'])} {row['comparison']} {_display(row['expect'])}"
                     if key == 'checks' else _display(row))
            lines.append('  ' + value)
    if brief['open_questions']:
        lines.extend(('', 'Open questions', *('  ' + q for q in brief['open_questions'].values())))
    lines.extend(('', 'Original wording and explicit follow-ups'))
    for msg in brief['messages']:
        lines.extend(f"  {msg['label']}:{n}  {line}" for n, line in enumerate(msg['text'].splitlines(), 1))
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', required=True, help='UTF-8 original user message; starts a new brief')
    parser.add_argument('--follow-up', action='append', default=[], help='append an explicit update, in order')
    for option, dest in [('goal', 'goal'), ('proof', 'proof'), ('context', 'context'), ('constraint', 'constraints')]:
        parser.add_argument('--' + option, dest=dest, action='append', default=[], metavar='QUOTE',
                            help='exact words from a selected message; repeat as needed')
    parser.add_argument('--check', action='append', default=[], nargs=3, metavar=('OBSERVE', 'COMPARISON', 'EXPECTED'),
                        help='quote the observable and expected result; choose ' + ', '.join(COMPARISONS))
    parser.add_argument('--format', choices=('text', 'json'), default='text')
    args = parser.parse_args(argv)
    try:
        brief = prepare(args)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(render(brief) if args.format == 'text' else json.dumps(brief, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
