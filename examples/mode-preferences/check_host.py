"""Verify a synthetic preference proposal in a disposable Claude Code project and personal directory."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from workbench import automate_me, cli


def check(proposal, sha256):
    if cli.digest(proposal) != sha256:
        raise ValueError('supply the retained proposal digest')
    source = cli.read(proposal)
    good, = source['patterns']
    stale, = [row for row in source['assessments'] if row['verdict'] == 'withhold']
    init = {'type': 'control_request', 'request_id': 'mode-check', 'request': {'subtype': 'initialize'}}
    results = []
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        choices = root/'choices.json'
        approval = {'mode': 'river-mode', 'selected': [stale['id']], 'direct': [], 'remove': []}
        choices.write_text(json.dumps(approval))
        try:
            automate_me.draft(proposal, sha256, choices, root/'withdrawn')
        except ValueError as error:
            if 'was withheld' not in str(error) or (root/'withdrawn').exists():
                raise
            rejection = str(error)
        else:
            raise AssertionError('a withdrawn convention reached the draft')
        approval['selected'] = [good['id']]
        choices.write_text(json.dumps(approval))
        for scope in ('project', 'personal'):
            for nested in (False, True):
                case = root / (scope + ('-category' if nested else '-direct'))
                project = case/'repo'
                project.mkdir(parents=True)
                cli.git(project, 'init', '-q')
                config = case/'config'
                config.mkdir()
                directory = (project/'.claude' if scope == 'project' else config)/'skills'
                draft = automate_me.draft(proposal, sha256, choices, directory/'river' if nested else directory)
                path = Path(draft['path'])
                body = path.read_text()
                assert good['rule'] in body and 'REVIEW:' not in body
                command = ['claude', '--print', '--verbose', '--input-format', 'stream-json',
                           '--output-format', 'stream-json', '--no-session-persistence',
                           '--setting-sources', 'user,project']
                proc = subprocess.run(command, input=json.dumps(init)+'\n', text=True, check=True, timeout=25,
                                      capture_output=True, cwd=project, env={'PATH':os.environ['PATH'], 'HOME':str(case),
                                      'CLAUDE_CONFIG_DIR':str(config), 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC':'1'})
                events = [json.loads(line) for line in proc.stdout.splitlines()]
                reply, = [event['response'] for event in events if event.get('type') == 'control_response'
                          and event['response'].get('request_id') == init['request_id']]
                assert reply['subtype'] == 'success'
                listed = any(cmd['name'] == 'river-mode' for cmd in reply['response']['commands'])
                results.append({'scope': scope, 'layout': str(path.relative_to(directory)), 'listed': listed,
                                'draft_sha256': draft['sha256']})
    return {'host': subprocess.check_output(['claude','--version'], text=True).strip(),
            'scope': 'Temporary projects and personal config only. One initialize request per layout; no inference requested.',
            'proposal_sha256': sha256, 'withheld_selection': rejection, 'approved_rule': good['rule'],
            'skill_text': body, 'placements': results}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('proposal', type=Path)
    parser.add_argument('sha256')
    args = parser.parse_args()
    print(json.dumps(check(args.proposal, args.sha256), ensure_ascii=False, indent=2))
