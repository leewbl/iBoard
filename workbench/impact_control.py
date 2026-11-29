"""Check that a downstream functional probe notices a change at the cited source line."""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re
import time

from runner.sandbox import run_sandbox
from workbench import cli, interrogate
from workbench.automate_me import _digest, _keep, _require


# Replace one plain data literal; the surrounding expression and all observer code stay fixed.
_LITERAL = re.compile(r"""(?P<quoted>(?P<quote>['"])[A-Za-z0-9 .:/_-]{1,96}(?P=quote))|(?<![\w.])(?:(?P<bool>true|false|True|False)|(?P<number>[0-9]{1,12}))(?![\w.])""")
_OUTPUT = re.compile(r'\b(?:print|printf|puts|echo|assert|expect|console\s*\.\s*\w+|stdout\s*\.\s*write)\b')


def _literal_replacement(before, after):
    for old in _LITERAL.finditer(before):
        new = _LITERAL.match(after, old.start())
        if (new and before[:old.start()] == after[:new.start()] and before[old.end():] == after[new.end():]
                and old.lastgroup == new.lastgroup and old['quote'] == new['quote'] and old[0] != new[0]):
            return True
    return False


@dataclass(frozen=True)
class Control:
    fact: str
    source: str
    line: int
    rule: dict
    upstream: bool = False

    @property
    def key(self):
        return self.fact + '-upstream' if self.upstream else self.fact


def _controls(analysis, selected):
    facts = {row['id']: row for row in analysis['facts']}
    fields = {'before', 'after', 'marker'}
    result = []
    for ident, rule in selected.items():
        fact = facts[ident]
        _require(isinstance(rule, dict) and set(rule) - {'upstream'} == fields,
                 'a sensitivity control needs the before and after source lines and its expected marker')
        result.append(Control(ident, fact['source'], fact['line'], {key: rule[key] for key in sorted(fields)}))
        if 'upstream' in rule:
            other = rule['upstream']
            _require(isinstance(other, dict) and set(other) == fields | {'source', 'line'}
                     and isinstance(other['source'], str) and other['source'] in analysis['sources']
                     and type(other['line']) is int, 'select a captured upstream source and its changed line')
            source = analysis['sources'][other['source']]
            _require((source['path'], other['line']) != (analysis['sources'][fact['source']]['path'], fact['line']),
                     'upstream control must use a different source line from the cited fact')
            result.append(Control(ident, other['source'], other['line'],
                                  {key: other[key] for key in sorted(fields)}, upstream=True))
    return result


def normalize(analysis, checks, config, controls):
    _require(isinstance(controls, dict) and set(controls) <= set(checks),
             'each sensitivity control must name a fact with a mapped probe')
    if not controls:
        return {}
    _require('native_runtime' not in config, 'native runtime controls require a separate source manifest')
    probes = {row['id']: row for row in config['probes']}
    entries = {interrogate._entry(row['command'], config['source_mode']) for row in probes.values()}
    for control in _controls(analysis, controls):
        before, after, marker = (control.rule[key] for key in ('before', 'after', 'marker'))
        _require(all(isinstance(line, str) and 0 < len(line) <= 2000 and len(line.splitlines()) == 1
                     and not line.endswith(('\r', '\n')) for line in (before, after)),
                 'a sensitivity control must change exactly one bounded source line')
        probe = probes[checks[control.fact]]
        source = analysis['sources'][control.source]
        _require(source['path'] not in entries and 'example' not in probe and probe['exit_code'] == 0,
                 'select a product file distinct from the observer and a successful product operation')
        _require(source['start'] <= control.line <= source['end'], 'control line outside its captured source range')
        numbered = source['text'].splitlines()[control.line - source['start']]
        _require(numbered == f"{control.line}: {before}", 'control must change the exact cited line')
        _require(isinstance(marker, str) and 1 <= len(marker) <= 250 and marker.isprintable()
                 and marker == marker.strip() and marker != probe['marker'], 'choose a distinct control output line')
        _require(_literal_replacement(before, after) and not _OUTPUT.search(before)
                 and all(token not in line for token in (probe['marker'], marker) for line in (before, after)),
                 'change a product data literal without changing an assertion or printing a marker')
    return controls


def _changed_line(repo, analysis, source, line):
    if not source['changed']:
        return False
    diff = interrogate._git(repo, 'diff', '--no-ext-diff', '--no-textconv', '--no-renames', '--no-color',
                            '--unified=0', '--inter-hunk-context=0', analysis['baseline'], analysis['candidate'],
                            '--', source['path'])
    for match in re.finditer(rb'^@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,([0-9]+))? @@', diff, re.MULTILINE):
        start, count = int(match[1]), int(match[2] or b'1')
        if start <= line < start + count:
            return True
    return False


def _mutation(repo, analysis, control):
    source = analysis['sources'][control.source]
    rule = control.rule
    in_diff = _changed_line(repo, analysis, source, control.line)
    _require(not control.upstream or in_diff, 'the upstream control must alter a candidate line added or edited by the change')
    path = source['path']
    revision = analysis['candidate']
    entry = interrogate._git(repo, 'ls-tree', '-z', '--full-tree', revision, '--', path)
    _require(entry.startswith((b'100644 blob ', b'100755 blob ')), 'control source must be a tracked regular file')
    blob = entry.split(b'\t', 1)[0].split()[2].decode()
    _require(int(interrogate._git(repo, 'cat-file', '-s', blob)) <= 512_000, 'control source exceeds the inspection limit')
    original = interrogate._git(repo, 'cat-file', 'blob', blob)
    _require(_digest(original) == source['blob_sha256'], 'control source differs from the cited candidate blob')
    lines = original.decode('utf-8').splitlines(keepends=True)
    index = control.line - 1
    line = lines[index]
    _require(line.rstrip('\r\n') == rule['before'], 'control source line changed')
    lines[index] = rule['after'] + line[len(rule['before']):]
    modified = ''.join(lines).encode()
    binding = {'fact': control.fact, 'upstream': control.upstream, 'changed_line': in_diff,
               'path': path, 'line': control.line, 'rule': rule,
               'original_sha256': source['blob_sha256'], 'modified_sha256': _digest(modified)}
    return binding, modified


def check_positive(directory, execution, analysis, scope):
    root = directory / 'interrogate'
    _require(execution['path'] == str(root / 'result.json'), 'control requires the paired candidate run from this report')
    retained = interrogate._load(root, {'path': 'result.json', 'sha256': execution['sha256']}, 'result.json', 800000)
    _require(retained['status'] == 'clear' and retained['candidate'] == analysis['candidate']
             and retained['baseline'] == analysis['baseline'] and retained['config'] == scope['interrogate']
             and interrogate.IMAGE.fullmatch(retained['image']), 'control needs a matching successful paired run')
    containers = set()
    outputs = {}
    for probe in scope['interrogate']['probes']:
        ident = probe['id']
        outputs[ident] = []
        for side in interrogate.SIDES:
            name = f'{ident}-{side}.json'
            observation = retained['probes'][ident][side]
            row = interrogate._load(root, observation['evidence'], name, 16000000)
            raw = row['execution']
            _require(isinstance(raw, dict) and 'impact_overlay' not in raw,
                     'positive observations must run the untouched candidate')
            outcome = interrogate._outcome(raw, probe, scope['interrogate'], retained['image'],
                                           root / f'probe-{side}', containers)
            _require(observation['outcome'] == outcome == 'matched', 'positive control observations changed')
            outputs[ident].append(raw['stdout'].splitlines())
    return retained['image'], outputs, containers


def _binding(repo, analysis, scope, execution, control, image):
    probe = next(row for row in scope['interrogate']['probes'] if row['id'] == scope['checks'][control.fact])
    mutation, modified = _mutation(repo, analysis, control)
    return ({'schema': cli.SCHEMA, 'candidate': analysis['candidate'], 'baseline': analysis['baseline'],
             'paired_sha256': execution['sha256'], 'probe': probe['id'], 'mutation': mutation, 'image': image},
            probe, modified)


def _sensitive(raw, probe, config, image, workspace, seen, marker, positive, overlay):
    if not isinstance(raw, dict) or raw.get('impact_overlay') != overlay or (overlay is None and 'impact_overlay' in raw):
        return False
    matched = interrogate._outcome(raw, {**probe, 'marker': marker}, config, image, workspace, seen)
    return (matched == 'matched' and probe['marker'] not in raw['stdout'].splitlines()
            and all(marker not in lines for lines in positive))


def run(repo, analysis, scope, execution, directory, *, sandbox=run_sandbox, seconds_limit=None):
    """Retain both hits and misses. Never run the target command on the host."""
    if not scope.get('controls'):
        return {}
    directory = Path(directory).resolve()
    config = scope['interrogate']
    image, outputs, seen = check_positive(directory, execution, analysis, scope)
    deadline = time.monotonic() + (config['seconds'] if seconds_limit is None else min(config['seconds'], seconds_limit))

    def remaining():
        left = int(deadline - time.monotonic())
        _require(left >= 1, 'impact control time limit reached')
        return left

    receipts = {}
    for control in _controls(analysis, scope['controls']):
        ident = control.key
        output = directory / f'{ident}-control.json'
        try:
            binding, probe, modified = _binding(repo, analysis, scope, execution, control, image)
        except interrogate.ERRORS as error:
            _keep(output, {'fact': ident, 'paired_sha256': execution['sha256'], 'setup_error': str(error)[:900]})
            receipts[ident] = interrogate._ref(output)
            continue
        path = binding['mutation']['path']
        workspace = directory / f'{ident}-workspace'
        raw, reason, cleanup = {}, None, False
        created = False
        try:
            _require(not workspace.exists() and not workspace.is_symlink(), 'choose a fresh impact control workspace')
            interrogate._git(repo, 'worktree', 'add', '--detach', str(workspace), analysis['candidate'],
                             timeout=min(remaining(), 45))
            created = True
            _require(interrogate._clean(workspace, analysis['candidate'], remaining),
                     'impact control workspace did not start on the clean candidate')
            target = workspace / path
            _require(not target.is_symlink() and target.resolve() == target
                     and cli.digest(target) == binding['mutation']['original_sha256'],
                     'checked-out control source differs from the candidate')
            extra = {}
            overlay = None
            if config['source_mode'] == 'image':
                extra['impact_overlay'] = (path, modified)
                overlay = {'path': path, 'sha256': _digest(modified)}
            else:
                target.write_bytes(modified)
            raw = sandbox(workspace, image, probe['command'], remaining(), memory_mb=config['memory_mb'],
                          workspace_read_only=True, source_root=interrogate._image_source(config), **extra)
            if not extra:
                _require(cli.digest(target) == binding['mutation']['modified_sha256'], 'control source changed during run')
                interrogate._git(workspace, 'restore', '--source=HEAD', '--', path, timeout=15)
            _require(interrogate._clean(workspace, analysis['candidate'], remaining), 'control checkout changed during run')
            if not _sensitive(raw, probe, config, image, workspace, seen, control.rule['marker'], outputs[probe['id']], overlay):
                reason = 'the same probe did not cleanly switch to the expected control observation'
        except interrogate.ERRORS as error:
            reason = str(error)[:900]
        finally:
            if created:
                try:
                    interrogate._git(repo, 'worktree', 'remove', '--force', str(workspace), timeout=30)
                    cleanup = not workspace.exists()
                except interrogate.ERRORS:
                    reason = 'could not remove disposable impact control worktree'
        record = {**binding, 'execution': raw, 'cleanup': cleanup, 'reason': reason}
        _keep(output, record)
        receipts[ident] = interrogate._ref(output)
    return receipts


def verify(repo, analysis, scope, execution, directory, receipts):
    """Replay raw receipts and return cross-boundary proofs and observed primary-site effects."""
    controls = _controls(analysis, scope.get('controls', {}))
    _require(isinstance(receipts, dict) and set(receipts) == {control.key for control in controls},
             'impact control evidence is incomplete')
    if not controls:
        return set(), set()
    directory = Path(directory).resolve()
    config = scope['interrogate']
    image, outputs, seen = check_positive(directory, execution, analysis, scope)
    sensitive = set()
    records = {key: interrogate._load(directory, ref, f'{key}-control.json', 16_000_000)
               for key, ref in receipts.items()}
    # A reused container cannot identify which of the two changed snapshots produced an observation.
    identities = Counter()
    for record in records.values():
        raw = record.get('execution')
        container = raw.get('create_stdout') if isinstance(raw, dict) else None
        if isinstance(container, str):
            identities[container.strip()] += 1
    seen.update(ident for ident, count in identities.items() if count > 1)
    local_effects = set()
    for control in controls:
        ident = control.key
        record = records[ident]
        if 'setup_error' in record:
            _require(record.get('fact') == ident and record.get('paired_sha256') == execution['sha256']
                     and isinstance(record['setup_error'], str), 'impact control setup failure is misbound')
            continue
        binding, probe, modified = _binding(repo, analysis, scope, execution, control, image)
        _require(all(record.get(key) == value for key, value in binding.items()), 'impact control binding changed')
        overlay = ({'path': binding['mutation']['path'], 'sha256': _digest(modified)}
                   if config['source_mode'] == 'image' else None)
        workspace = directory / f'{ident}-workspace'
        matched = _sensitive(record['execution'], probe, config, image, workspace, seen,
                             control.rule['marker'], outputs[probe['id']], overlay)
        if matched and record['cleanup'] is True and record['reason'] is None and not workspace.exists():
            sensitive.add(ident)
            if not control.upstream:
                local_effects.add(control.fact)
    paired = {control.fact for control in controls if control.upstream}
    proven_pairs = {fact for fact in paired if fact in sensitive and fact + '-upstream' in sensitive}
    return proven_pairs, local_effects
