"""Render the decision record for a verified Arena synthesis as plain text."""


def _line(value):
    # A model's reason occupies one line and cannot inject terminal control sequences.
    return ' '.join(''.join(ch if ch.isprintable() else ' ' for ch in value).split())


def render(state, cross_vendor):
    """Render the validated synthesis state, before or after its patch is exported."""
    cards = state['scorecards']
    if len(cards) != 2 or cross_vendor not in cards:
        raise ValueError('synthesis note requires both recorded scorecards')
    lines = [
        'Arena synthesis',
        '',
        f"Selected base  {state['base_candidate']}",
        f"Reason  {_line(state['base_reason'])}",
        '',
        'Blind votes',
    ]
    for vendor, card in cards.items():
        vote = card['answer']['recommendation']
        role = 'Cross-reviewer' if vendor == cross_vendor else 'Primary reviewer'
        lines.append(f'{role} ({_line(vendor)})  {_line(vote)}')
    convergence = ('All compared patches are identical.' if state['converged']
                   else 'At least two compared patches differ.')
    lines.extend(('', convergence))
    if state['dropouts']:
        for item in state['dropouts']:
            lines.append(f"Candidate dropped  {_line(item['id'])} — {_line(item['error'])}")
    else:
        lines.append('No candidate dropped out.')

    lines.extend(('', 'Changes from the selected base'))
    for graft in state['grafts']:
        lines.append(f"Retained from {_line(graft['from'])} — {_line(graft['what'])}")
    if not state['grafts']:
        lines.append('No grafts.')
    for rejected in state['rejected']:
        lines.append(f"Rejected from {_line(rejected['from'])} — {_line(rejected['why'])}")
    if not state['rejected']:
        lines.append('No rejected alternatives.')

    lines.extend(('', f"Final commit  {state['head']}",
                  f"Independent verdict  {_line(state['independent_review']['verdict'])}", '',
                  'Evidence files', 'blind-scorecards.json', 'baseline/sandbox.json',
                  'synthesis/sandbox.json', 'independent/sandbox.json',
                  'synthesis/graft-review.json', 'synthesis/independent-review.json'))
    return '\n'.join(lines) + '\n'
