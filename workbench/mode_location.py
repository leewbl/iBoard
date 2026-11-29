"""Locate an existing personal mode or suggest a new host skill path."""
import os
from pathlib import Path

from workbench import cli
from workbench.decisions import DecisionError
from workbench.automate_me import MODE, _digest, _frontmatter, _read


def _candidates(root, scope, name):
    if not root.exists():
        return
    if not root.is_dir():
        raise ValueError(f'{scope} skills root is not a directory: {root}')
    inaccessible = []
    def walk_error(error):
        folder = Path(error.filename)
        if folder.name != name:
            raise error
        inaccessible.append({'path': str(folder / 'SKILL.md'), 'scope': scope, 'problem': str(error)})

    for directory, children, files in os.walk(root, onerror=walk_error):
        folder = Path(directory)
        children[:] = sorted(child for child in children if not (folder / child).is_symlink() and child != '.git')
        if 'SKILL.md' not in files:
            continue
        # Nested templates and examples below another installed skill are not host skills.
        children.clear()
        if folder.name != name:
            continue
        path = folder / 'SKILL.md'
        row = {'path': str(path), 'scope': scope}
        if path.is_symlink() or not path.is_file():
            yield {**row, 'problem': 'mode manifest is not a regular local file'}
            continue
        try:
            raw = _read(path, 45_000)
            declared, _, _ = _frontmatter(raw.decode('utf-8'))
            if declared != name:
                raise ValueError('declared skill name differs from the mode folder')
        except (OSError, ValueError, DecisionError) as error:
            yield {**row, 'problem': str(error)}
        else:
            yield {**row, 'sha256': _digest(raw)}
    yield from inaccessible


def locate(repo, handle, *, host='claude', personal_root=None, scope='project', update=False, select=None, fresh=False):
    repo = Path(repo).expanduser().resolve(strict=True)
    if Path(cli.git(repo, 'rev-parse', '--show-toplevel', timeout=10)).resolve() != repo:
        raise ValueError('use the Git workspace root')
    if host not in ('claude', 'cursor') or scope not in ('project', 'personal'):
        raise ValueError('select a supported host and scope')
    handle = handle.strip().removeprefix('@').lower()
    name = f'{handle}-mode'
    if not MODE.fullmatch(name):
        raise ValueError('use a handle of up to 37 letters, digits and hyphens beginning with a letter')
    if sum((bool(update), select is not None, bool(fresh))) > 1:
        raise ValueError('choose one location intent')
    project = repo / f'.{host}' / 'skills'
    if project.resolve() != project:
        raise ValueError('the project skills root traverses a symbolic link')
    config_root = Path.home() / f'.{host}'
    if host == 'claude':
        config_root = Path(os.getenv('CLAUDE_CONFIG_DIR') or config_root)
    personal = Path(personal_root if personal_root is not None else config_root / 'skills').expanduser().resolve()
    roots = {'project': project, 'personal': personal}
    discovered = {}
    for label, root in roots.items():
        for row in _candidates(root, label, name):
            if host == 'claude' and Path(row['path']).parent.parent not in roots.values():
                row['host_discovery_note'] = 'Nested in the skills root; verify or relocate for Claude Code discovery.'
            discovered.setdefault(row['path'], row)
    candidates = list(discovered.values())
    result = {'host': host, 'handle': handle, 'name': name, 'project_root': str(project),
              'personal_root': str(personal), 'candidates': candidates, 'target': None}
    if select is not None:
        selected = Path(select).expanduser().absolute()
        if str(selected) not in discovered:
            raise ValueError('--select must identify an existing discovered mode manifest')
        chosen = discovered[str(selected)]
    elif len(candidates) == 1 and not fresh:
        chosen = candidates[0]
    else:
        chosen = None

    if chosen is not None:
        if 'host_discovery_note' in chosen:
            result['host_discovery_note'] = chosen['host_discovery_note']
        if 'problem' in chosen:
            return {**result, 'status': 'unusable-existing', 'reason': chosen['problem']}
        if select is not None or update:
            return {**result, 'status': 'update-selected', 'target': chosen['path'], 'sha256': chosen['sha256']}
        return {**result, 'status': 'update-available', 'suggested': chosen['path']}
    if candidates and not fresh:
        return {**result, 'status': 'choose-existing'}
    if update:
        return {**result, 'status': 'no-existing'}

    root = roots[scope]
    category = root / handle
    if host == 'cursor' and scope == 'project' and category.is_dir() and not category.is_symlink() and not (category / 'SKILL.md').exists():
        root = category
    target = root / name / 'SKILL.md'
    if target.resolve() != target or os.path.lexists(target) or (target.parent.exists() and not target.parent.is_dir()):
        return {**result, 'status': 'destination-conflict', 'conflict': str(target)}
    return {**result, 'status': 'new', 'target': str(target)}
