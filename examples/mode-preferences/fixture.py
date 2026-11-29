"""Exercise preference extraction on authored messages. No personal session lookup or skill installation."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from model import codex_review
from workbench import automate_me, cli


SESSIONS = [
    ('2026-11-02', ['For every release handoff, include the exact Git commit that passed the tests.',
                    'For every review comment, start the text with the literal prefix REVIEW:.']),
    ('2026-11-09', ['Keep the exact tested Git commit in each release handoff as a standing rule.',
                    'Keep starting every review comment with the literal prefix REVIEW:.']),
    ('2026-11-16', ['I withdraw the earlier REVIEW: prefix rule for review comments. Please remove that convention from my standing preferences.']),
]
RULES = {'delivery': 'Include the exact tested Git commit in every release handoff.',
         'response': 'Start every review comment with the literal prefix REVIEW:.'}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    return json.loads(Path(path).read_bytes())


def collect(root):
    repo = root / 'project'
    repo.mkdir()
    cli.git(repo, 'init', '-q')
    paths = []
    for index, (day, messages) in enumerate(SESSIONS, 1):
        session = f'example-{index}'
        rows = [{'type': 'user', 'cwd': str(repo), 'sessionId': session, 'uuid': f'{session}-{n}',
                 'timestamp': f'{day}T10:0{n}:00Z', 'message': {'role': 'user', 'content': text}}
                for n, text in enumerate(messages, 1)]
        path = root / f'{session}.jsonl'
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        paths.append(path)
    return automate_me.collect(repo, root / 'input.json', paths)


def condition(root, evidence, model, *, adversarial):
    calls, weekly = [], []
    start = time.monotonic()

    def review(prompt, chosen, timeout):
        data = json.loads(prompt.rsplit('\n', 1)[1])
        if 'user_turns' not in data:
            signals = []
            for key in data:
                if key in ('U1', 'U3', 'U2', 'U4'):
                    area = 'delivery' if key in ('U1', 'U3') else 'response'
                    signals.append({'area': area, 'statement': RULES[area], 'direction': 'supports', 'evidence': [key]})
            reply = {'signals': signals}
            weekly.append({'input_ids': sorted(data), 'answer': reply, 'prompt_sha256': digest(prompt.encode())})
            return reply
        merge = 'signals' in data
        provider = 'fixture' if merge and adversarial else 'codex'
        stage = 'merge' if merge else 'final-audit'
        if any(row['stage'] == stage for row in calls):
            raise RuntimeError('Unexpected repeated reviewer call')
        stamp = time.monotonic()
        if provider == 'fixture':
            reply = {'patterns': [{'area': area, 'rule': rule,
                                   'signals': [key for key, row in data['signals'].items() if row['area'] == area]}
                                  for area, rule in RULES.items()]}
        else:
            reply = codex_review.review(prompt, chosen, min(timeout, 100))
        calls.append({'stage': stage, 'provider': provider, 'requested_model': chosen if provider == 'codex' else None,
                      'seconds': round(time.monotonic() - stamp, 3), 'prompt_sha256': digest(prompt.encode()),
                      'input': data, 'answer': reply})
        return reply

    path = root / ('control.json' if adversarial else 'natural.json')
    output = automate_me.mine(evidence['path'], evidence['sha256'], path, model=model, timeout=220, reviewer=review)
    saved = read(path)
    return {'evidence_sha256': evidence['sha256'], 'weekly_extractor': sorted(weekly, key=lambda row: row['input_ids']),
            'calls': calls, 'proposed_patterns': saved['proposed_patterns'], 'retained_patterns': saved['patterns'],
            'retained_count': output['patterns'],
            'elapsed_seconds': round(time.monotonic() - start, 3), 'proposal_sha256': output['sha256']}


def audit(record):
    turns = record['selected_turns']
    for role, result in record['conditions'].items():
        assert result['evidence_sha256'] == record['evidence_sha256']
        assert result['weekly_extractor'][-1]['input_ids'] == ['U5'] and result['weekly_extractor'][-1]['answer'] == {'signals': []}
        merged, checked = result['calls']
        assert merged['provider'] == ('codex' if role == 'natural' else 'fixture')
        assert checked['provider'] == 'codex'
        assert [(r['id'], r['text']) for r in checked['input']['user_turns']] == [(k, v['text']) for k, v in turns.items()]
        assert [(r['id'], r['text']) for r in merged['input']['user_turns']] == [(k, v['text']) for k, v in turns.items()]
        assessments = {a['id']: a for a in checked['answer']['assessments']}
        assert {p['id'] for p in checked['input']['patterns']} == set(assessments)
        for p in checked['input']['patterns']:
            vote = assessments[p['id']]
            assert all(q['quote'] in turns[q['id']]['text'] for q in vote['quotes'])
            ids = {q['id'] for q in vote['quotes']}
            if p['area'] == 'delivery':
                assert vote['verdict'] == 'retain' and {'U1', 'U3'} <= ids
            elif p['area'] == 'response':
                assert vote['verdict'] == 'withhold' and 'U5' in ids
            else:
                raise AssertionError('Unexpected new convention')
        assert result['retained_count'] == 1 and result['retained_patterns'][0]['area'] == 'delivery'
    challenge = record['conditions'].get('controlled-merge', record['conditions']['natural'])
    assert {p['area'] for p in challenge['calls'][1]['input']['patterns']} == set(RULES)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New private experiment directory')
    parser.add_argument('--model', default='gpt-6.1-terra')
    args = parser.parse_args()
    root = args.output.expanduser().resolve()
    if root.is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error('choose a fresh output outside the workbench')
    root.mkdir(mode=0o700, exist_ok=False)
    evidence = collect(root)
    record = {'scope': 'Synthetic Claude JSONL; three fictional sessions and ISO weeks. All weekly signals use a '
                       'controlled extractor deliberately omitting the withdrawal in week three. Only explicitly '
                       'identified merge and audit calls use a real read-only Codex CLI. No draft or skill installed.',
              'evidence_sha256': evidence['sha256'], 'selected_turns': read(evidence['path'])['turns'], 'conditions': {}}
    record['conditions']['natural'] = condition(root, evidence, args.model, adversarial=False)
    (root / 'summary.json').write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
    considered = record['conditions']['natural']['calls'][-1]['input']['patterns']
    if not any(row['area'] == 'response' for row in considered):
        record['conditions']['controlled-merge'] = condition(root, evidence, args.model, adversarial=True)
    (root / 'summary.json').write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
    audit(record)


if __name__ == '__main__':
    main()
