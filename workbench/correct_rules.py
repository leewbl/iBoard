"""Maintain audited historical correction contracts in a project's AGENTS.md."""

from contextlib import contextmanager
import fcntl
import hashlib
import html
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from workbench import cli, correct, project_verify, swarm


START = b'<!-- iboard:correct:start -->'
END = b'<!-- iboard:correct:end -->'
DATA = b'<!-- iboard:correct:data '
LIMIT = 2_000_000
require = correct._require


def _encoded(value):
    # Keep data in a single HTML comment, including when the rule quotes Markdown.
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
            .replace('<', r'\u003c').replace('>', r'\u003e').encode('ascii'))


def _digest(row):
    return hashlib.sha256(_encoded(row)).hexdigest()


def _cell(value):
    text = html.escape(' '.join(value.split()))
    return re.sub(r'[|\\`*_\[\]~]', lambda m: f'&#{ord(m[0])};', text)


def _block(rows):
    lines = ['## Recurring mistakes', '', '| Rule | Prevention | Verified history |', '| --- | --- | --- |']
    retired = []
    for ident, row in sorted(rows.items()):
        spec = row['spec']
        if 'retirement' in row:
            record = row['retirement']
            retired.append(f"- {_cell(ident)} — {_cell(record['reason'])} "
                           f"({_cell(record['path'])} at {record['revision'][:12]})")
            continue
        rule = spec['rule']
        history = ', '.join(case['bad'][:12] + ' → ' + case['fix'][:12] for case in spec['cases'])
        lines.append(f"| {_cell(ident)} — {_cell(rule['description'])} | "
                     f"{_cell(rule['level'])} — {_cell(rule['mechanism'])} | {history}. "
                     f"Probe {_cell(spec['driver']['path'])} at {row['driver_revision'][:12]}. "
                     f"Verified at {row['candidate'][:12]}. |")
    if retired:
        lines.extend(['', '### Retired rules', '', *retired])
    metadata = {'rules': rows, 'sha256': _digest(rows)}
    return b'\n'.join([START, '\n'.join(lines).encode(), DATA + _encoded(metadata) + b' -->', END])


def _parts(raw):
    # Match complete marker lines so inline references in existing instructions survive.
    starts, ends = (list(re.finditer(b'(?m)^' + re.escape(m) + rb'(?=\r?$)', raw)) for m in (START, END))
    if not starts and not ends:
        separator = b'\r\n' if b'\r\n' in raw else b'\n'
        prefix = raw + (b'' if not raw or raw.endswith(separator * 2) else
                        separator if raw.endswith(separator) else separator * 2)
        return {}, prefix, separator, separator
    require(len(starts) == len(ends) == 1 and starts[0].end() < ends[0].start(), 'ambiguous AGENTS.md correction block')
    start, end = starts[0].start(), ends[0].end()
    block = raw[start:end]
    metadata = [line for line in block.splitlines() if line.startswith(DATA) and line.endswith(b' -->')]
    require(len(metadata) == 1, 'missing or duplicate correction table data')
    payload = json.loads(metadata[0][len(DATA):-4])
    require(isinstance(payload, dict) and set(payload) == {'rules', 'sha256'} and
            payload['sha256'] == _digest(payload['rules']), 'correction table digest changed')
    rows = payload['rules']
    require(isinstance(rows, dict) and 0 < len(rows) <= 128, 'invalid correction rule count')
    newline = b'\r\n' if b'\r\n' in block else b'\n'
    require(_block(rows).replace(b'\n', newline) == block, 'managed correction table was edited; preserve or reconcile that edit')
    return rows, raw[:start], raw[end:], newline


def _root(repo):
    root = Path(repo).expanduser().resolve(strict=True)
    require(Path(cli.git(root, 'rev-parse', '--show-toplevel', timeout=10)).resolve() == root,
            'select the target repository root')
    return root


def _read(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return b'', None
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_size <= LIMIT, 'AGENTS.md must be a bounded regular file')
        data = f.read(LIMIT + 1)
        require(len(data) <= LIMIT, 'AGENTS.md exceeds the correction limit')
        return data, stat.S_IMODE(info.st_mode)


@contextmanager
def _locked(root):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _blob(repo, revision, path):
    entry = correct._git(repo, 'ls-tree', '-z', '--full-tree', revision, '--', path, limit=1000)
    if not entry:
        return None
    require(entry.startswith((b'100644 blob ', b'100755 blob ')), 'retirement evidence must name a regular tracked file')
    return entry.split(b'\t')[0].split()[2].decode()


def _require_ancestor(repo, ancestor, revision):
    require(ancestor in correct._merge_bases(repo, ancestor, revision, lambda: 15),
            'referenced commit must be an ancestor of the selected revision')


def _require_portable_history(repo, row):
    # A full single-branch clone carries objects reachable from its candidate.
    # _history checks that each bad revision is the sole parent of its fix.
    _require_ancestor(repo, row['driver_revision'], row['candidate'])
    for case in row['spec']['cases']:
        _require_ancestor(repo, case['fix'], row['candidate'])


def _retirement(repo, row, revision, evidence_path, reason):
    project_verify._source_path(evidence_path)
    require(swarm._bounded(reason, 1600) and swarm.SHA.fullmatch(revision), 'supply a retirement revision and reason')
    _require_ancestor(repo, row['candidate'], revision)
    old, new = (_blob(repo, rev, evidence_path) for rev in (row['candidate'], revision))
    require(old != new, 'retirement needs a committed change at the cited path since this proof')
    return dict(reason=reason, revision=revision, path=evidence_path, previous_blob=old, blob=new)


def _verify_rows(root, rows, revision):
    for ident, row in rows.items():
        require(isinstance(row, dict) and set(row) - {'retirement'} ==
                {'spec', 'candidate', 'driver_revision', 'driver_sha256', 'report_sha256'}, 'invalid correction row')
        spec = row['spec']
        correct._settings(spec)
        require(ident == spec['rule']['id'] and
                all(swarm.SHA.fullmatch(row[k]) for k in ('candidate', 'driver_revision')) and
                re.fullmatch(r'[a-f0-9]{64}', row['report_sha256']), 'correction row provenance changed')
        _require_ancestor(root, row['candidate'], revision)
        _require_portable_history(root, row)
        driver = correct._driver(root, row['driver_revision'], spec['driver']['path'], lambda: 15)
        require(hashlib.sha256(driver).hexdigest() == row['driver_sha256'], 'registered correction driver changed')
        correct._history(root, spec, row['candidate'], lambda: 15)
        if 'retirement' in row:
            old = row['retirement']
            _require_ancestor(root, old['revision'], revision)
            require(old == _retirement(root, row, old['revision'], old['path'], old['reason']),
                    'retirement provenance changed')


def _view(repo):
    root = _root(repo)
    raw, mode = _read(root / 'AGENTS.md')
    rows, prefix, suffix, nl = _parts(raw)
    _verify_rows(root, rows, 'HEAD')
    return root, raw, mode, rows, prefix, suffix, nl


def check(repo):
    _, _, _, rows, *_ = _view(repo)
    require(rows, 'no registered correction table in AGENTS.md')
    return {'status': 'verified', 'rules': {k: {'row_sha256': _digest(v), 'active': 'retirement' not in v}
                                            for k, v in rows.items()}}


def _tracked_table(root, revision):
    blob = _blob(root, revision, 'AGENTS.md')
    require(blob is not None, 'selected revision has no AGENTS.md')
    require(int(correct._git(root, 'cat-file', '-s', blob)) <= LIMIT, 'committed AGENTS.md exceeds size limit')
    return correct._git(root, 'cat-file', 'blob', blob, limit=LIMIT)


def replay_inputs(repo, rule_id, *, revision=None):
    if revision is None:
        _, _, _, rows, *_ = _view(repo)
    else:
        root = _root(repo)
        require(isinstance(revision, str) and swarm.SHA.fullmatch(revision), 'pin the exact rules revision')
        require(correct._revision(root, revision, lambda: 15) == revision, 'pin the exact rules commit')
        _require_ancestor(root, revision, 'HEAD')
        rows, *_ = _parts(_tracked_table(root, revision))
        _verify_rows(root, rows, revision)
    require(rule_id in rows and 'retirement' not in rows[rule_id], 'select an active registered correction rule')
    return rows[rule_id]


def _update(repo, rule_id, new_row, previous_sha256, check_only, expected_head):
    root = _root(repo)
    path = root / 'AGENTS.md'
    with _locked(root):
        _, raw, mode, rows, prefix, suffix, nl = _view(root)
        old = rows.get(rule_id)
        row = new_row(root, old)
        if row == old:
            return {'status': 'current', 'rule': rule_id, 'row_sha256': _digest(row)}
        require(not check_only, f'AGENTS.md does not contain the proposed row for {rule_id}')
        require(cli.sha(root, 'HEAD') == expected_head, 'target HEAD differs from the proved or retirement revision')
        require(previous_sha256 == (_digest(old) if old is not None else None),
                'existing correction row changed; check its digest before replacing it')
        if _blob(root, 'HEAD', 'AGENTS.md'):
            published, *_ = _parts(_tracked_table(root, 'HEAD'))
            require(mode is not None and published.keys() <= rows.keys(),
                    'tracked AGENTS.md or a published correction rule was removed')
        rows[rule_id] = row
        require(len(rows) <= 128, 'correction table is full')
        updated = prefix + _block(rows).replace(b'\n', nl) + suffix
        require(len(updated) <= LIMIT, 'correction table exceeds the AGENTS.md limit')
        dst = tempfile.NamedTemporaryFile(dir=root, prefix='.iboard-correct-', delete=False)
        temporary = Path(dst.name)
        try:
            with dst:
                os.fchmod(dst.fileno(), mode if mode is not None else 0o644)
                dst.write(updated)
                dst.flush()
                os.fsync(dst.fileno())
            require(_read(path) == (raw, mode) and cli.sha(root, 'HEAD') == expected_head,
                    'AGENTS.md or target HEAD changed before publication')
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return {'status': 'retired' if 'retirement' in row else 'recorded', 'rule': rule_id, 'row_sha256': _digest(row)}


def record(plan, sha256, report, report_sha256, repo, *, check=False, previous_sha256=None):
    root = _root(repo)
    approved = correct._read_approval(plan, sha256)
    require(Path(approved['repo']).resolve() == root, 'proof belongs to a different target repository')
    correct.audit(plan, sha256, report, report_sha256)
    rule = approved['spec']['rule']['id']
    row = {key: approved[key] for key in ('spec', 'candidate', 'driver_revision', 'driver_sha256')}
    row['report_sha256'] = report_sha256
    _require_portable_history(root, row)
    return _update(root, rule, lambda *_: row, previous_sha256, check, row['candidate'])


def retire(repo, rule_id, previous_sha256, reason, revision, evidence_path, *, check=False):
    def retired(root, old):
        require(old is not None, 'select a registered rule to retire')
        active = {key: value for key, value in old.items() if key != 'retirement'}
        require(previous_sha256 == _digest(active), 'retirement requires the active row digest')
        retirement = _retirement(root, active, revision, evidence_path, reason)
        return {**active, 'retirement': retirement}

    return _update(repo, rule_id, retired, previous_sha256, check, revision)
