#!/usr/bin/env python3
"""Conservative GitHub PR guard; refuses delivery when evidence or CI is unclear."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

from workbench import cli, run_control, workflow
from workbench.task_lock import locked_task


class DeliveryError(Exception):
    pass


class WaitingForWorkflows(DeliveryError):
    """A stack may poll this exact PR again before attempting a write."""


class GitHubWriteNotStarted(DeliveryError):
    """The local process could not launch and sent no request."""


SINGLE_REVIEW_DIFF_BYTES = 30_000
PARTITIONED_REVIEW_DIFF_BYTES = 384_000


def candidate_diff(repo, base, head, *, partitioned=False):
    try:
        result = subprocess.run(['git', '-C', str(repo), '-c', 'core.quotePath=true', 'diff',
                                 '--no-ext-diff', '--no-textconv', '--no-color', base, head, '--'],
                                capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise DeliveryError('cannot obtain candidate diff') from error
    limit = PARTITIONED_REVIEW_DIFF_BYTES if partitioned else SINGLE_REVIEW_DIFF_BYTES
    if result.returncode or len(result.stdout) > limit:
        raise DeliveryError('candidate diff unavailable or too large for independent review')
    return result.stdout


class GitHub:
    def set_task_deadline(self, data):
        if data['limits']['seconds'] is None:
            self._deadline = None
            return
        elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(data['started_at'])).total_seconds()
        self._deadline = time.monotonic() + max(0, data['limits']['seconds'] - elapsed)

    def _bounded(self, maximum):
        deadline = getattr(self, '_deadline', None)
        if deadline is None:
            return maximum
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DeliveryError('task time limit reached before GitHub operation')
        return min(maximum, remaining)

    def _call(self, *args):
        try:
            process = subprocess.run(['gh', *args], capture_output=True, text=True, timeout=self._bounded(60))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DeliveryError(f'GitHub command unavailable: {exc}') from exc
        if process.returncode:
            raise DeliveryError(f'GitHub request failed: {process.stderr.strip()}')
        try:
            return json.loads(process.stdout)
        except json.JSONDecodeError as exc:
            raise DeliveryError('GitHub returned invalid JSON') from exc

    def job_log(self, repo, job_id):
        try:
            result = subprocess.run(['gh', 'api', f'repos/{repo}/actions/jobs/{job_id}/logs'],
                                    capture_output=True, timeout=self._bounded(60))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DeliveryError('cannot read aggregate job log') from exc
        if result.returncode or len(result.stdout) > 1_000_000:
            raise DeliveryError('aggregate job log is unavailable or too large')
        try:
            return result.stdout.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise DeliveryError('aggregate job log is not UTF-8') from exc

    def login(self):
        return self._call('api', 'user')['login']

    def repository(self, repo):
        return self._call('api', f'repos/{repo}')

    def actions_permissions(self, repo):
        return self._call('api', f'repos/{repo}/actions/permissions')

    def protection(self, repo, branch):
        # 404 and unavailable permission are deliberately both blockers.
        return self._call('api', f'repos/{repo}/branches/{branch}/protection')

    def branch_rules(self, repo, branch):
        return self._call('api', f'repos/{repo}/rules/branches/{branch}')

    def pull(self, repo, number):
        fields = ('number,state,isDraft,isCrossRepository,headRefName,headRefOid,'
                  'baseRefName,baseRefOid,mergeStateStatus,statusCheckRollup')
        return self._call('pr', 'view', str(number), '--repo', repo, '--json', fields)

    def branch(self, repo, branch):
        return self._call('api', f'repos/{repo}/branches/{branch}')['commit']['sha']

    def branch_info(self, repo, branch):
        return self._call('api', f'repos/{repo}/branches/{branch}')

    def fast_forward(self, workspace, repo, base, head):
        _fast_forward_push(workspace, f'https://github.com/{repo}.git', base, head, timeout=self._bounded(120))

    def issue(self, repo, number):
        return self._call('api', f'repos/{repo}/issues/{number}')

    def close_issue(self, repo, number):
        try:
            return self._call('api', '--method', 'PATCH', f'repos/{repo}/issues/{number}',
                              '-f', 'state=closed', '-f', 'state_reason=completed')
        except DeliveryError as error:
            raise DeliveryError('issue close outcome may be unknown; inspect the issue before retrying') from error

    def merge(self, repo, number, sha):
        try:
            process = subprocess.run(['gh', 'pr', 'merge', str(number), '--repo', repo,
                                      '--merge', '--match-head-commit', sha],
                                     capture_output=True, text=True, timeout=self._bounded(60))
        except subprocess.TimeoutExpired as exc:
            raise DeliveryError('merge outcome is unknown after timeout; inspect the PR before retrying') from exc
        except OSError as exc:
            raise GitHubWriteNotStarted(f'merge command could not start: {exc}') from exc
        if process.returncode:
            raise DeliveryError(f'merge refused: {process.stderr.strip()}')


def require_actions_disabled(github, repo):
    """Refuse local-only writes unless this personal fork has Actions disabled.

    A repository administrator can still re-enable Actions after this check;
    GitHub offers no atomic check-and-push operation for this setting.
    """
    try:
        owner = repo.split('/')[0]
        identity = github.login()
        repository = github.repository(repo)
        if (not isinstance(identity, str) or identity.lower() != owner.lower() or
                not isinstance(repository, dict) or repository.get('fork') is not True or
                repository.get('owner', {}).get('login', '').lower() != owner.lower() or
                repository.get('default_branch') != 'main'):
            raise DeliveryError('local-only execution requires the signed-in personal fork')
        permissions = github.actions_permissions(repo)
        if not isinstance(permissions, dict) or permissions.get('enabled') is not False:
            raise DeliveryError('local-only execution requires GitHub Actions disabled on the destination')
    except DeliveryError:
        raise
    except (AttributeError, KeyError, TypeError, ValueError, OSError, RuntimeError) as error:
        raise DeliveryError('cannot verify destination GitHub Actions is disabled') from error


def require_local_write(task_path, expected, head, github, repo, *, verified_benny_pause=False):
    """Revalidate local-only evidence and execution settings immediately before a write."""
    if not expected.get('local_gate'):
        return
    from workbench import local_gate
    def verify():
        latest = cli.read(Path(task_path))
        if latest != expected:
            raise DeliveryError('task identity, policy or evidence changed before local-only write')
        gate = cli.gate
        if verified_benny_pause and latest.get('benny_reproduction') and latest.get('status') == 'paused':
            gate = cli.evidence_gate
        checked_head, errors = gate(latest, head)
        if errors or checked_head != head:
            raise DeliveryError('local evidence or candidate changed before write')
        _independent_verification(latest, head)
        try:
            local_gate.validate(latest, head)
        except local_gate.LocalGateError as error:
            raise DeliveryError(str(error)) from error
    verify()
    require_actions_disabled(github, repo)
    # Network inspection can take time; re-read the task and all report hashes afterward.
    verify()


def require_replay_write(task_path, data, repo, authority, action, *, number=None, previous=None):
    if 'baseline_replay' not in data and authority is None:
        return
    from workbench.task_replay_delivery import ReplayAuthority
    if 'baseline_replay' not in data or not isinstance(authority, ReplayAuthority):
        raise DeliveryError('verification-only task requires an approved queue replay for remote writes')
    authority.check(task_path, repo, action, number, previous)


def _fast_forward_push(workspace, remote, base, head, *, timeout=120):
    """Update only an unchanged base, and only to a descendant commit."""
    if not all(re.fullmatch(r'[0-9a-f]{40}', value) for value in (base, head)) or base == head:
        raise DeliveryError('invalid or unchanged commit for fast-forward delivery')
    deadline = time.monotonic() + timeout
    try:
        ancestry = subprocess.run(['git', '-C', str(workspace), 'merge-base', '--is-ancestor', base, head],
                                  capture_output=True, timeout=min(30, timeout), check=False)
    except subprocess.TimeoutExpired as error:
        raise DeliveryError('ancestry check timed out before Git push') from error
    except OSError as error:
        raise DeliveryError(f'Git ancestry check could not start: {type(error).__name__}') from error
    if ancestry.returncode:
        raise DeliveryError('verified candidate is not a descendant of the baseline')
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise DeliveryError('task time limit reached before Git push')
    try:
        push = subprocess.run(['git', '-C', str(workspace), 'push', '--porcelain',
                               f'--force-with-lease=refs/heads/main:{base}', remote,
                               f'{head}:refs/heads/main'], capture_output=True, text=True,
                              timeout=remaining, check=False)
    except subprocess.TimeoutExpired as error:
        raise DeliveryError('push outcome is unknown after timeout; inspect remote before retrying') from error
    except OSError as error:
        raise DeliveryError(f'Git push could not start: {type(error).__name__}') from error
    if push.returncode:
        raise DeliveryError('fast-forward push failed or outcome is unknown; inspect the remote before retrying')


def own_issue_number(source, repo):
    """Return only an explicit issue URL belonging to the destination repository."""
    if not isinstance(source, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo):
        return None
    parsed = urlsplit(source.strip())
    if parsed.scheme != 'https' or parsed.netloc.lower() != 'github.com' or parsed.query or parsed.fragment:
        return None
    match = re.fullmatch(r'/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/issues/([1-9][0-9]*)/?', parsed.path)
    return int(match.group(2)) if match and match.group(1).lower() == repo.lower() else None


@locked_task('task_path')
def close_verified_issue(task_path, repo, pr_number, github=None, *, replay_authority=None):
    """Close a specified issue only after its exact candidate PR is merged."""
    run_control.admit(task_path, DeliveryError)
    github = github or GitHub()
    data = cli.read(Path(task_path))
    require_refactor_intake(task_path, data)
    if 'verification_target' in data:
        raise DeliveryError('verification-only task does not authorize issue closure')
    require_replay_write(task_path, data, repo, replay_authority, 'close', number=pr_number)
    issue = own_issue_number(data.get('source'), repo) if data.get('kind') == 'bug' else None
    if issue is None:
        return {'closed': False, 'reason': 'task does not name an issue in the destination repository'}
    if data.get('original_source') != data.get('source'):
        raise DeliveryError('original issue source is missing or has changed')
    head, errors = cli.gate(data, 'HEAD')
    if errors:
        raise DeliveryError('issue closure blocked by evidence gate: ' + '; '.join(errors))
    review = _independent_verification(data, head)
    if isinstance(github, GitHub):
        github.set_task_deadline(data)
    owner = repo.split('/')[0]
    repository = github.repository(repo)
    if (github.login().lower() != owner.lower() or not repository.get('fork') or
            repository.get('owner', {}).get('login', '').lower() != owner.lower() or
            repository.get('default_branch') != 'main'):
        raise DeliveryError('issue closure is restricted to the signed-in personal fork')
    pull = github.pull(repo, pr_number)
    if (pull.get('state') != 'MERGED' or pull.get('headRefOid') != head or
            pull.get('baseRefName') != 'main' or pull.get('headRefName') != f"workbench/{data['id']}"):
        raise DeliveryError('the verified candidate PR is not confirmed merged')
    current = github.issue(repo, issue)
    if current.get('number') != issue or current.get('pull_request') is not None:
        raise DeliveryError('source URL does not identify a GitHub issue')
    if current.get('state') == 'closed':
        return {'closed': True, 'issue': issue, 'already_closed': True}
    if current.get('state') != 'open':
        raise DeliveryError('issue state is unknown')
    _, errors = cli.gate(cli.read(Path(task_path)), head)
    if errors:
        raise DeliveryError('issue closure blocked before write: ' + '; '.join(errors))
    require_local_write(task_path, data, head, github, repo)
    run_control.admit(task_path, DeliveryError)
    recheck_refactor_write(task_path, data, head, repo, review)
    require_replay_write(task_path, data, repo, replay_authority, 'close', number=pr_number)
    updated = github.close_issue(repo, issue)
    if updated.get('number') != issue or updated.get('state') != 'closed':
        raise DeliveryError('issue close result was not confirmed; inspect before retrying')
    return {'closed': True, 'issue': issue, 'already_closed': False}


def _valid_run(evidence, actor, kind, commit, repo, *, regression=None, report=None):
    if evidence['actor'] != actor or evidence['kind'] != kind or evidence['commit'] != commit:
        return False
    if report is None:
        try:
            report = json.loads(Path(evidence['path']).read_text())
        except (OSError, ValueError):
            return False
    marker = report.get('expected_marker')
    output = str(report.get('stdout', '')) + '\n' + str(report.get('stderr', ''))
    source_mode = report.get('source_mode')
    if report.get('source_verified_commit') != commit or report.get('workspace') != str(Path(repo).resolve()):
        return False
    if regression is not None:
        from workbench import tdd
        if not tdd.matches(report, regression, kind):
            return False
    if source_mode == 'workspace':
        if regression is None and not workflow._workspace_command(report.get('command')):
            return False
    elif source_mode == 'image':
        image_id = report.get('verified_image_id')
        if not isinstance(image_id, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', image_id) or report.get('image') != image_id:
            return False
    else:
        return False
    return (report.get('actor') == actor and report.get('kind') == kind
            and report.get('commit') == commit and report.get('container_created') is True
            and report.get('cleanup_confirmed') is True and not report.get('timed_out')
            and not workflow.docker_oom(report)
            and not report.get('error') and report.get('exit_code') == report.get('expected_exit')
            and (not marker or marker in output)
            and (kind != 'reproduction' or bool(marker)))


def _regression_pair(data, refs, verifier, kind, commit, seen_paths, containers):
    from workbench import tdd
    actors = (data['implementer'], verifier)
    if actors[0] == actors[1]:
        raise DeliveryError('focused regression requires an independent verifier')
    criterion = tdd.require_criterion(data, data['regression_test'])
    accepted = cli.find_criterion(data, criterion) if criterion else None
    environments = set()
    for actor, ref in zip(actors, refs):
        if not isinstance(ref, dict) or not isinstance(ref.get('path'), str):
            raise DeliveryError('focused regression report is missing')
        path = ref['path']
        if path in seen_paths:
            raise DeliveryError('focused regression requires a separate report for each execution')
        seen_paths.add(path)
        raw = Path(path).read_bytes()
        report = json.loads(raw)
        digest = hashlib.sha256(raw).hexdigest()
        if (not isinstance(report, dict) or report.get('schema') != cli.SCHEMA or digest != ref.get('sha256')
                or not any(item.get('path') == path and item.get('sha256') == digest
                           and not item.get('superseded') and _valid_run(
                               item, actor, kind, commit, data['repo'], regression=data['regression_test'], report=report)
                           for item in data['evidence'])):
            raise DeliveryError('focused regression run is invalid or no longer matches its evidence')
        if report.get('regression_criterion') != accepted:
            raise DeliveryError('focused regression run differs from its frozen acceptance criterion')
        if data.get('require_regression'):
            tdd.verify_environment(data, kind, report.get('source_mode'), report.get('image'),
                                   report.get('memory_mb'), commit)
            container = report.get('create_stdout')
            if (not isinstance(container, str) or not re.fullmatch(r'[0-9a-f]{64}', container.strip())
                    or report.get('create_stdout_truncated') is not False or container.strip() in containers):
                raise DeliveryError('required regression needs a fresh Docker container per execution')
            containers.add(container.strip())
        environments.add((report['source_mode'], report['image']))
    if len(environments) != 1:
        raise DeliveryError('focused regression roles used different execution environments')
    return environments.pop()


def validate_regression_baseline(data, paths, verifier):
    """Require both registered, independently failed test runs before permitting edits."""
    if not isinstance(paths, list) or len(paths) != 2 or not all(isinstance(path, str) for path in paths):
        raise DeliveryError('both failing baseline regression reports are required')
    try:
        refs = [{'path': path, 'sha256': cli.digest(path)} for path in paths]
        _regression_pair(data, refs, verifier, 'tdd-red', data['base_commit'], set(), set())
    except (OSError, KeyError, TypeError, ValueError, cli.WorkbenchError) as error:
        raise DeliveryError(str(error)) from error


def validate_regression(data, head, reports, assessments, verifier):
    """Check the unchanged test and both roles' execution records before delivery."""
    from workbench import tdd
    spec = data.get('regression_test')
    try:
        tdd.verify_test(data['repo'], spec, head)
        tdd.require_native_context(data, spec, 'image', head, 'tdd-green')
        tdd.validate_citations(assessments, tdd.require_criterion(data, spec))
        seen_paths = set()
        containers = set()
        environments = {}
        for label, kind in tdd.REPORTS.items():
            commit = data['base_commit'] if kind == 'tdd-red' else head
            refs = (reports.get(label + '_OWNER'), reports.get(label))
            environments[kind] = _regression_pair(data, refs, verifier, kind, commit, seen_paths, containers)
        red_mode, red_image = environments['tdd-red']
        green_mode, green_image = environments['tdd-green']
        if red_mode != green_mode or (red_mode == 'workspace' and red_image != green_image):
            raise tdd.RegressionError('focused regression roles used different execution environments')
    except (OSError, KeyError, TypeError, ValueError, cli.WorkbenchError) as error:
        raise DeliveryError(str(error)) from error


def _valid_screenshot(evidence, actor, commit, repo):
    report_path = evidence.get('execution_report')
    if not report_path:
        return False
    try:
        if cli.digest(report_path) != evidence.get('execution_report_sha256'):
            return False
        report = json.loads(Path(report_path).read_text(encoding='utf-8'))
        if (report.get('screenshot_path') != evidence.get('path') or
                report.get('screenshot_sha256') != evidence.get('sha256')):
            return False
    except (OSError, ValueError, cli.WorkbenchError):
        return False
    return _valid_run({**evidence, 'path': report_path}, actor, 'screenshot', commit, repo)


def validate_impact_review(data, target, impact, reports, actor):
    """Bind the reviewer's regression claim to source and independent candidate runs."""
    if 'impact_review' not in data:
        return
    if (data['impact_review'] != 'runtime-v1' or actor == data['implementer']
            or not isinstance(impact, dict)):
        raise DeliveryError('independent impact review is required')
    for key in ('surface', 'invariant', 'observed'):
        value = impact.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 1000 or '\0' in value:
            raise DeliveryError(f'impact review needs a bounded {key}')
    path, line = impact.get('path'), impact.get('line')
    if (not isinstance(path, str) or len(path) > 500 or
            any(part in ('', '.', '..') for part in path.split('/')) or
            any(ord(char) < 32 for char in path) or type(line) is not int or line < 1):
        raise DeliveryError('impact review needs a candidate source location')
    try:
        blob = f'{target}:{path}'
        if cli.git(data['repo'], 'cat-file', '-t', blob, timeout=10) != 'blob':
            raise DeliveryError('impact source location is not a committed file')
        if int(cli.git(data['repo'], 'cat-file', '-s', blob, timeout=10)) > 512_000:
            raise DeliveryError('impact source location exceeds the review bound')
        source = subprocess.run(['git', '-C', str(data['repo']), 'cat-file', 'blob', blob],
                                capture_output=True, timeout=10, check=True).stdout
        line_count = source.count(b'\n') + bool(source and not source.endswith(b'\n'))
        if b'\0' in source or line > line_count:
            raise DeliveryError('impact source line is absent from the candidate text')
    except (OSError, ValueError, subprocess.SubprocessError, cli.WorkbenchError) as error:
        raise DeliveryError('impact source location cannot be verified') from error

    refs = impact.get('evidence')
    if (not isinstance(refs, list) or not 1 <= len(refs) <= 3 or
            any(not isinstance(ref, str) or ref not in reports for ref in refs)):
        raise DeliveryError('impact review must cite independent candidate execution reports')
    for ref in refs:
        recorded = reports[ref]
        if not isinstance(recorded, dict) or not isinstance(recorded.get('path'), str):
            raise DeliveryError('impact evidence must be a sandbox execution report')
        try:
            digest = cli.digest(recorded['path'])
        except cli.WorkbenchError as error:
            raise DeliveryError('impact evidence is unreadable') from error
        if digest != recorded.get('sha256'):
            raise DeliveryError('impact evidence bytes changed after review')
        if not any(not e.get('superseded') and e.get('path') == recorded['path']
                   and e.get('sha256') == digest
                   and e.get('kind') in ('resolution', 'test-result')
                   and _valid_run(e, actor, e['kind'], target, data['repo'])
                   for e in data['evidence']):
            raise DeliveryError('impact evidence is stale or not an independent candidate run')


def feature_resolution_labels(data, target, reports, actor):
    paths = set()
    for evidence in data['evidence']:
        if evidence.get('superseded') or not _valid_run(evidence, actor, 'resolution', target, data['repo']):
            continue
        path = evidence['path']
        try:
            if cli.digest(path) == evidence['sha256']:
                paths.add((path, evidence['sha256']))
        except cli.WorkbenchError:
            continue
    return {label for label, report in reports.items() if isinstance(report, dict)
            and isinstance(report.get('path'), str) and isinstance(report.get('sha256'), str)
            and (report['path'], report['sha256']) in paths}


def validate_feature_resolution(ids, assessments, labels):
    missing = [item['id'] for item in assessments if item['id'] in ids
               and not labels.intersection(item['evidence'])]
    if missing:
        raise DeliveryError('feature runtime criteria lack independent resolution citations: ' + ', '.join(missing))


def require_feature_arena_delivery(data, feature, target, destination):
    if not feature or not feature.get('arena'):
        return
    from workbench import feature_context
    selection = feature['arena']
    if selection['candidate'] != target:
        raise DeliveryError('candidate differs from the verified Arena selection')
    try:
        feature_context.verify_arena_request(feature, Path(data['feature_context']['path']).parent / 'issue.txt')
    except (OSError, ValueError, cli.WorkbenchError) as error:
        raise DeliveryError(str(error)) from error
    if destination is not None and selection['source_status'] == 'contested' and not selection['interrogation']:
        raise DeliveryError('contested feature design requires Interrogate evidence before publication')


def validate_phase_citations(assessments, reports, required):
    for name, expected in required.items():
        assessment = next((item for item in assessments if item['id'] == name), None)
        if not assessment or not any(reports.get(label) == expected for label in assessment['evidence']):
            raise DeliveryError(f'phase criterion {name} lacks its approved independent run citation')


def partitioned_review_event(data, head):
    return next((event for event in reversed(data.get('events', []))
                 if event.get('type') == 'partitioned-review' and event.get('head') == head
                 and event.get('criteria_sha256') == cli.criteria_digest(data)), None)


def validate_packet_review(event, data, target, item, report):
    fields = ('review_packets', 'packet_evidence', 'packet_synthesis')
    if event is None:
        if any(field in report for field in fields):
            raise DeliveryError('partitioned review is missing its registered acceptance event')
        return
    if (event.get('review') != item['path'] or not all(field in report for field in fields)
            or event.get('review_packets') != report['review_packets']
            or cli.digest(item['path']) != item['sha256']):
        raise DeliveryError('partitioned review no longer matches its registered acceptance')
    from workbench import review_packets
    directory = Path(item['path']).parent
    packet = report['review_packets']
    review_packets.verify_coverage(packet, directory, data['base_commit'], target, data['criteria'], report['reports'],
                                   report['assessments'], report['packet_evidence'])
    review_packets.verify_synthesis(report['packet_synthesis'], packet, directory,
                                    report['assessments'], report['packet_evidence'])


def _independent_verification(data, target, *, destination=None):
    """Require a structured PASS and independent container reruns, not a name alone."""
    from workbench import bug_cause, feature_context, phase_contract, swarm, tdd, visual_parity
    if 'regression_policy' in data and data.get('require_regression') is not True:
        raise DeliveryError('the focused regression criterion policy requires the original strict intake')
    if data.get('require_regression') and data.get('regression_test') is None:
        raise DeliveryError('required focused regression test is missing')
    is_refactor = data.get('kind') == 'refactor'
    if not is_refactor and ('refactor_contract' in data or 'refactor_result' in data):
        raise DeliveryError('refactoring evidence requires a refactor task')
    if is_refactor and {'id': cli.REFACTOR_CRITERION, 'text': cli.REFACTOR_CRITERION_TEXT,
                        'revision': 1} not in data['criteria']:
        raise DeliveryError('refactoring requires its approved behavior criterion')
    refactor_proof = None
    performance = None
    try:
        feature = feature_context.read(data)
        phase_contract.require_delivery(data, target, destination=destination)
        parity = visual_parity.require(data, target)
        if is_refactor:
            from workbench import refactor_delivery
            refactor_proof = refactor_delivery.require(data, target)
        if 'performance_contract' in data:
            from workbench import perf_issue
            performance = perf_issue.require(data, target)
    except (OSError, ValueError, cli.WorkbenchError) as error:
        raise DeliveryError(str(error)) from error
    require_feature_arena_delivery(data, feature, target, destination)
    partition = partitioned_review_event(data, target)
    desired_ids = {criterion['id'] for criterion in data['criteria']}
    for item in data['evidence']:
        if (item.get('superseded') or item['kind'] != 'independent-review' or item['commit'] != target
                or item['actor'] == data['implementer']
                or item['criteria_digest'] != cli.criteria_digest(data)):
            continue
        try:
            if (feature or parity or refactor_proof or performance) and cli.digest(item['path']) != item['sha256']:
                continue
            report = json.loads(Path(item['path']).read_text())
        except (OSError, ValueError, cli.WorkbenchError):
            continue
        if (report.get('verdict') != 'PASS' or report.get('candidate_commit') != target
                or report.get('baseline_commit') != data['base_commit']
                or set(report.get('criteria', [])) != desired_ids
                or report.get('criterion_digest') != cli.criteria_digest(data)):
            continue
        if report.get('visual_parity_sha256') != (parity['sha256'] if parity else None):
            continue
        if report.get('performance_result_sha256') != (performance['artifact']['sha256'] if performance else None):
            continue
        assessments, reports = report.get('assessments'), report.get('reports')
        if not isinstance(assessments, list) or len(assessments) != len(desired_ids) or not isinstance(reports, dict):
            continue
        available = {}
        for label, record in reports.items():
            if not isinstance(label, str) or not isinstance(record, dict):
                continue
            if label == 'DIFF' and record.get('kind') == 'git-diff':
                if record.get('base') != data['base_commit'] or record.get('head') != target:
                    continue
                try:
                    patch = candidate_diff(data['repo'], data['base_commit'], target, partitioned=partition is not None)
                    digest = hashlib.sha256(patch).hexdigest()
                except DeliveryError:
                    continue
                if digest == record.get('sha256'):
                    available[label] = 'git-diff'
                continue
            path, expected_hash = record.get('path'), record.get('sha256')
            if not isinstance(path, str) or not isinstance(expected_hash, str):
                continue
            try:
                if cli.digest(path) != expected_hash:
                    continue
            except cli.WorkbenchError:
                continue
            if any((e.get('path') == path and e.get('sha256') == expected_hash) or
                   (e.get('execution_report') == path and e.get('execution_report_sha256') == expected_hash)
                   for e in data['evidence']):
                available[label] = path
        seen, cited = set(), set()
        valid_assessments = True
        for assessment in assessments:
            if not isinstance(assessment, dict):
                valid_assessments = False; break
            cid, references, reason = assessment.get('id'), assessment.get('evidence'), assessment.get('reason')
            if (not isinstance(cid, str) or cid not in desired_ids or cid in seen or
                    assessment.get('verdict') != 'PASS' or not isinstance(reason, str) or not reason.strip() or
                    not isinstance(references, list) or not references or
                    any(not isinstance(ref, str) or ref not in available for ref in references)):
                valid_assessments = False; break
            seen.add(cid); cited.update(references)
        if not valid_assessments or seen != desired_ids or not any(ref != 'DIFF' for ref in cited):
            continue
        actor = item['actor']
        if refactor_proof:
            assessment = next((entry for entry in assessments if entry['id'] == cli.REFACTOR_CRITERION), None)
            if (report.get('refactor_report_sha256') != refactor_proof['sha256']
                    or reports.get('REFAC') != refactor_proof
                    or not assessment or 'REFAC' not in assessment['evidence']
                    or not any(not evidence.get('superseded') and evidence.get('kind') == 'runtime-log'
                               and evidence.get('commit') == target and evidence.get('actor') == actor
                               and evidence.get('path') == refactor_proof['path']
                               and evidence.get('sha256') == refactor_proof['sha256']
                               for evidence in data['evidence'])):
                continue
        try:
            if partition is not None and available.get('DIFF') != 'git-diff':
                continue
            validate_packet_review(partition, data, target, item, report)
            validate_impact_review(data, target, report.get('impact'), reports, actor)
            if (data.get('root_cause') is not None or data.get('coverage_swarm') is not None) and cli.digest(item['path']) != item['sha256']:
                continue
            bug_cause.validate(data, target, report.get('causal_verification'), actor)
            swarm.require_task(data, target, report.get('coverage_swarm'))
            if report.get('regression_policy') != data.get('regression_policy'):
                continue
            if data.get('require_regression'):
                settings = data.get('regression_settings')
                if not isinstance(settings, dict) or report.get('regression_settings') != settings:
                    continue
            elif 'regression_settings' in report or 'regression_settings' in data:
                continue
            if data.get('regression_test') is not None:
                criterion = tdd.require_criterion(data, data['regression_test'])
                if (report.get('regression_criterion') != criterion
                        or report.get('regression_sha256') != tdd.digest(data['regression_test'])
                        or cli.digest(item['path']) != item['sha256']):
                    continue
                if criterion:
                    tdd.verify_baseline_review(report.get('regression_baseline_review'), Path(item['path']).parent,
                                               criterion)
                elif 'regression_baseline_review' in report:
                    continue
                validate_regression(data, target, reports, assessments, actor)
            elif any(key in report for key in ('regression_sha256', 'regression_policy', 'regression_criterion')):
                continue
            if data.get('phase_result'):
                result = cli.read(Path(data['phase_result']['path']))['record']
                validate_phase_citations(assessments, reports, {name: result[name] for name in ('unit', 'live')})
        except (DeliveryError, cli.WorkbenchError, KeyError, TypeError, ValueError, OSError):
            continue
        required = [('test-result', target)]
        if data['kind'] == 'bug' or 'verification_target' in data:
            required += [('reproduction', data['base_commit']), ('resolution', target)]
        elif feature:
            required.append(('resolution', target))
        if feature:
            try:
                feature_context.verify_review(data, target, report.get('architecture'))
                labels = feature_resolution_labels(data, target, reports, actor)
                validate_feature_resolution(feature_context.runtime_criteria(feature), assessments, labels)
            except (OSError, ValueError, cli.WorkbenchError, DeliveryError):
                continue
        if all(any(_valid_run(evidence, actor, kind, commit, data['repo']) for evidence in data['evidence'])
               for kind, commit in required):
            if data.get('surface') == 'ui':
                hashes = report.get('screenshot_hashes')
                if not isinstance(hashes, list) or not any(
                    evidence.get('sha256') in hashes and _valid_screenshot(evidence, actor, target, data['repo']) and
                    any(available.get(ref) == evidence.get('execution_report') for ref in cited)
                    for evidence in data['evidence']):
                    continue
            if destination is not None:
                from workbench import verify_openclaw
                try:
                    verify_openclaw.require(data, target, destination, review_item=item)
                except verify_openclaw.GatewayGateError:
                    continue
            return item
    raise DeliveryError('independent PASS and independent sandbox reruns are not proven')


def recheck_refactor_write(task_path, expected, head, destination, review):
    """Keep the same approved contract and independent review before remote mutations."""
    require_refactor_intake(task_path, expected)
    runtime_modes = ('root_cause', 'coverage_swarm', 'require_regression')
    latest = cli.read(Path(task_path))
    partition = partitioned_review_event(expected, head)
    if partitioned_review_event(latest, head) != partition:
        raise DeliveryError('partitioned review changed before GitHub write')
    if partition is not None or any(expected.get(key) for key in runtime_modes):
        require_refactor_intake(task_path, latest)
        if (any(latest.get(key) != expected.get(key) for key in runtime_modes)
                or (expected.get('require_regression') and any(latest.get(key) != expected.get(key)
                    for key in ('regression_policy', 'regression_test', 'regression_settings',
                                'regression_baseline_image', 'regression_candidate_image')))
                or _independent_verification(latest, head, destination=destination) != review):
            raise DeliveryError('independent runtime evidence changed before GitHub write')
    if expected.get('kind') != 'refactor':
        return
    latest = cli.read(Path(task_path))
    if (latest.get('kind') != 'refactor'
            or any(latest.get(key) != expected.get(key) for key in ('refactor_contract', 'refactor_result'))):
        raise DeliveryError('refactoring contract or result changed before GitHub write')
    if _independent_verification(latest, head, destination=destination) != review:
        raise DeliveryError('refactoring independent review changed before GitHub write')


def require_refactor_intake(task_path, data):
    """Keep approved task-level verification modes bound to the recorded intake."""
    path = Path(task_path).parent / 'input-stage.json'
    if path.is_symlink():
        raise DeliveryError('task intake path changed before GitHub operation')
    if not path.exists():
        if data.get('kind') == 'refactor':
            raise DeliveryError('frozen refactoring intake is missing before GitHub operation')
        if data.get('root_cause'):
            raise DeliveryError('frozen causal verification intake is missing before GitHub operation')
        if data.get('coverage_swarm'):
            raise DeliveryError('frozen coverage swarm intake is missing before GitHub operation')
        if any(key in data for key in ('require_regression', 'regression_settings', 'regression_policy')):
            raise DeliveryError('required focused regression intake is missing before GitHub operation')
        return
    try:
        stage = cli.read(path)
    except (AttributeError, OSError, TypeError, cli.WorkbenchError) as error:
        raise DeliveryError('task intake could not be verified before GitHub operation') from error
    from workbench import bug_cause, swarm, tdd
    try:
        tdd.require_intake(data, stage)
        bug_cause.require_intake(data, stage)
        swarm.intake(data, stage)
    except (tdd.RegressionError, bug_cause.CauseError, *swarm.ERRORS) as error:
        raise DeliveryError(str(error)) from error
    if 'refactor_contract' in stage or data.get('kind') == 'refactor':
        if (data.get('kind') != 'refactor' or not stage.get('refactor_contract')
                or data.get('refactor_contract') != stage['refactor_contract']):
            raise DeliveryError('task does not match its frozen refactoring intake')


def recheck_visual_write(task_path, expected, head, destination):
    """Keep a frozen visual binding through the last preflight before a remote mutation."""
    if not expected.get('visual_baseline'):
        return
    latest = cli.read(Path(task_path))
    if (latest.get('visual_baseline') != expected['visual_baseline']
            or latest.get('visual_parity_result') != expected.get('visual_parity_result')):
        raise DeliveryError('visual parity binding changed before GitHub write')
    _independent_verification(latest, head, destination=destination)


def _checks_pass(pull, *, required=True):
    checks = pull.get('statusCheckRollup')
    if not isinstance(checks, list) or (required and not checks):
        # Strict branch protection requires explicit status checks; otherwise no
        # atomic guarantee prevents the base moving between the check and merge.
        return False
    for check in checks:
        if not isinstance(check, dict):
            return False
        if 'status' in check:
            if check.get('status') != 'COMPLETED' or check.get('conclusion') != 'SUCCESS':
                return False
        elif check.get('state') != 'SUCCESS':
            return False
    return True


def _attempt_jobs(github, repo, run_id, attempt):
    """Fetch one complete attempt, refusing truncated, duplicate or failed jobs."""
    total_expected = None
    seen = set()
    complete = []
    for page in range(1, 11):
        response = github._call('api', f'repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100&page={page}')
        if not isinstance(response, dict):
            return None
        jobs, total = response.get('jobs'), response.get('total_count')
        if (type(total) is not int or total < 1 or total > 1000 or not isinstance(jobs, list) or
                (total_expected is not None and total != total_expected) or
                len(jobs) != min(100, max(0, total - (page - 1) * 100))):
            return None
        total_expected = total
        for job in jobs:
            if (not isinstance(job, dict) or type(job.get('id')) is not int or job['id'] < 1 or
                    job['id'] in seen or job.get('run_id') != run_id or
                    ('run_attempt' in job and job['run_attempt'] != attempt) or
                    job.get('status') != 'completed' or job.get('conclusion') not in ('success', 'skipped')):
                return None
            seen.add(job['id'])
            complete.append(job)
        if page * 100 >= total:
            break
    else:
        return None
    return complete if len(seen) == total_expected else None


# This narrowly scoped policy is tied to the audited OpenClaw CI workflow blob.
# Unknown names, workflows or revisions are rejected rather than inferred.
_OPENCLAW_CI_BLOB = 'bdcbb952a17681d9a79d327ce87ee49a8b561b74'
_OPENCLAW_OPTIONAL = {
    # name: (path, frozen blob, event, allowed skipped job names, allowed run names)
    'Auto response': ('.github/workflows/auto-response.yml', '4406609e14b047e9502ba902192f2aee0109bde8', 'pull_request_target', {'auto-response'}, {'Auto response'}),
    'PR context and evidence': ('.github/workflows/real-behavior-proof.yml', '3eef8c3890f9793373519bde27724061c4343b5e', 'pull_request_target', {'PR context and evidence'}, {'PR context and evidence'}),
    'Labeler': ('.github/workflows/labeler.yml', '9ac058b8136d1155c36f75c4ee452d37c4c97b4e', 'pull_request_target', {'backfill-pr-labels', 'label-issues'}, {'Labeler'}),
    'Workflow Sanity': ('.github/workflows/workflow-sanity.yml', 'bc19ea79995a6ef3ea992bae30ce0670341cb83e', 'pull_request', {'generated-doc-baselines'}, {'Workflow Sanity'}),
    'Security Review': ('.github/workflows/security-review.yml', '21ffa44c56b404ab9816dadc15b3760db22f6088', 'pull_request_target', {'reconcile-backlog'}, {'Security Review'}),
    'macOS Periphery Dead Code': ('.github/workflows/macos-periphery.yml', 'fee2012441df00c0d839ef7c155a4d80ccd556fb', 'pull_request', {'Build macOS Periphery reports', 'Build iOS Periphery reports', 'Scan macOS dead code', 'Scan shared kit from macOS', 'Scan iOS dead code', 'Scan shared kit from iOS', 'Intersect shared OpenClawKit dead code'}, {'macOS Periphery Dead Code [report]'}),
    'CodeQL Critical Quality': ('.github/workflows/codeql-critical-quality.yml', 'af34d04f2fa65494c7c1171d1bad112687682f42', 'pull_request', {f'Critical Quality ({category})' for category in ('ui-control-plane', 'web-media-runtime-boundary', 'core-auth-secrets', 'config-boundary', 'gateway-runtime-boundary', 'channel-runtime-boundary', 'network-runtime-boundary', 'agent-runtime-boundary', 'mcp-process-runtime-boundary', 'memory-runtime-boundary', 'session-diagnostics-boundary', 'plugin-sdk-reply-runtime', 'provider-runtime-boundary', 'plugin-boundary', 'plugin-sdk-package-contract')}, {'CodeQL Critical Quality'}),
}
_OPENCLAW_SKIP_LANES = {
    'control-ui-performance': ('control-ui-performance',),
    'native-i18n': ('native-i18n',),
    "needs.preflight.outputs.compatibility_target == 'true' && 'checks-ui' || format('checks-ui ({0}/{1})', matrix.shard, needs.preflight.outputs.ui_test_shard_count)": ('checks-ui',),
    'checks-ui-e2e (${{ matrix.shard }}/${{ matrix.shard_count }})': ('checks-ui-e2e',),
    "matrix.shard_count == 1 && 'checks-ui-e2e-real-gateway' || format('checks-ui-e2e-real-gateway ({0}/{1})', matrix.shard, matrix.shard_count)": ('checks-ui-e2e-real-gateway',),
    'control-ui-i18n': ('control-ui-i18n',),
    'QA Smoke CI (${{ matrix.name }})': ('qa-smoke-ci-profile',),
    'checks-node-compat-node24': ('checks-node-compat',),
    'check-plan': ('check-plan',),
    "needs.preflight.outputs.shared_sdk_declarations == 'true' && 'check-additional-extension-package-boundary' || 'shared-sdk-declarations'": ('check-extension-package-boundary',),
    'check-docs': ('check-docs',), 'skills-python': ('skills-python',),
    "matrix.check_name || 'checks-windows'": ('checks-windows',),
    "matrix.check_name || 'macos-node'": ('macos-node',),
    # Both workflow jobs produce this same skipped matrix display name.
    'macos-swift (${{ matrix.phase }})': ('macos-swift', 'macos-swift-packages'),
    'ios-build (${{ matrix.phase }})': ('ios-build',),
    'ios-release-e2e': ('ios-release-e2e',), 'ios-screenshots': ('ios-screenshot-capture',),
    'ios-screenshot-evidence': ('ios-screenshot-evidence',),
    'android-release-e2e': ('android-release-e2e',),
    "matrix.check_name || 'android'": ('android',),
    'android-screenshots': ('android-screenshots',), 'android-access-native': ('android-access-native',),
    'docker-seed-e2e': ('docker-seed-e2e',), 'published-driver-update': ('published-driver-update',),
    'check-lint-extensions-${{ matrix.stripe }}': ('check-lint-hosted-extension-shard',),
}


def _openclaw_workflow_blob_matches(data, head, path, expected):
    try:
        process = subprocess.run(['git', '-C', str(data['repo']), 'rev-parse',
                                  data['base_commit'] + ':' + path, head + ':' + path],
                                 capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError):
        return False
    return process.returncode == 0 and process.stdout.splitlines() == [expected, expected]


def _openclaw_ci_blob_matches(data, head):
    if not _openclaw_workflow_blob_matches(data, head, '.github/workflows/ci.yml', _OPENCLAW_CI_BLOB):
        return False
    try:
        diff = subprocess.run(['git', '-C', str(data['repo']), 'diff', '--no-ext-diff', '--quiet',
                               data['base_commit'], head, '--', '.github/actions', 'scripts', 'test/vitest'],
                              capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return diff.returncode == 0


def _openclaw_lane_log(log):
    if not isinstance(log, str) or len(log.encode('utf-8')) > 1_000_000:
        return None
    result = {}
    for line in log.splitlines():
        line = re.sub(r'\x1b\[[0-9;]*m', '', line)
        match = re.search(r'(?:^|\s)([a-z][a-z0-9-]*): (success|skipped|failure|cancelled) \(selected=(true|false|missing)\)\s*$', line)
        if not match:
            continue
        name, state, selected = match.groups()
        if name in result:
            return None
        result[name] = (state, selected)
    return result


def _recorded_skip_policy(data):
    events = data.get('events')
    if not isinstance(events, list):
        return False
    records = [event for event in events if isinstance(event, dict) and event.get('type') == 'ci-skip-policy']
    if len(records) != 1:
        return False
    record = records[0]
    if (record.get('policy') != 'openclaw-selected-v1' or record.get('base_commit') != data.get('base_commit') or
            record.get('required_ci_workflows') != data.get('required_ci_workflows') or
            not isinstance(record.get('reason'), str) or not record['reason'].strip() or
            not isinstance(record.get('source'), str) or not record['source'].strip()):
        return False
    if record.get('mode') == 'creation':
        return record['source'] == 'task-creation'
    if record.get('mode') != 'existing' or record.get('criteria_sha256') != cli.criteria_digest(data):
        return False
    try:
        basis = Path(record['basis']).resolve(strict=True)
        return basis.is_file() and basis.stat().st_size > 0 and cli.digest(basis) == record.get('basis_sha256')
    except (OSError, TypeError, KeyError, cli.WorkbenchError):
        return False


def _openclaw_checks_pass(github, repo, number, pull, data, head, required):
    """Prove skips against a fixed OpenClaw gate and exact GitHub runs, or refuse."""
    if ('CI' not in required or data.get('ci_skip_policy') != 'openclaw-selected-v1' or
            not _recorded_skip_policy(data) or
            not _openclaw_ci_blob_matches(data, head)):
        return False
    checks = pull.get('statusCheckRollup')
    if not isinstance(checks, list) or not checks:
        return False
    verified = {}
    checked_skips = set()
    seen_checks = set()
    for check in checks:
        if not isinstance(check, dict):
            return False
        if 'status' not in check:
            if check.get('state') != 'SUCCESS':
                return False
            continue
        if check.get('status') != 'COMPLETED':
            return False
        is_ci_gate = (check.get('conclusion') == 'SUCCESS' and check.get('workflowName') == 'CI' and
                      check.get('name') == 'openclaw/ci-gate')
        if check.get('conclusion') == 'SUCCESS' and not is_ci_gate:
            continue
        if check.get('conclusion') != 'SKIPPED' and not is_ci_gate:
            return False
        name, workflow_name, url = check.get('name'), check.get('workflowName'), check.get('detailsUrl')
        if not isinstance(name, str) or not isinstance(workflow_name, str) or not workflow_name or not isinstance(url, str):
            return False
        # A required non-CI workflow has no audited aggregate proving its skips.
        if workflow_name in required and workflow_name != 'CI':
            return False
        if workflow_name == 'CI':
            workflow_path, event, run_names = '.github/workflows/ci.yml', 'pull_request', {'CI'}
        else:
            optional = _OPENCLAW_OPTIONAL.get(workflow_name)
            if optional is None:
                return False
            workflow_path, blob, event, allowed_jobs, run_names = optional
            if name not in allowed_jobs or not _openclaw_workflow_blob_matches(data, head, workflow_path, blob):
                return False
        pattern = r'https://github\.com/' + re.escape(repo) + r'/actions/runs/([1-9][0-9]*)/job/([1-9][0-9]*)'
        match = re.fullmatch(pattern, url, re.IGNORECASE)
        if not match:
            return False
        run_id, job_id = map(int, match.groups())
        if (run_id, job_id) in seen_checks:
            return False
        seen_checks.add((run_id, job_id))
        if run_id not in verified:
            runs = github._call('run', 'list', '--repo', repo, '--workflow', workflow_name,
                                '--commit', head, '--event', event,
                                '--json', 'databaseId,workflowName,headSha,headBranch,status,conclusion,event',
                                '--limit', '2')
            if (not isinstance(runs, list) or not runs or not isinstance(runs[0], dict) or
                    runs[0].get('databaseId') != run_id or runs[0].get('workflowName') != workflow_name or
                    runs[0].get('headSha') != head or runs[0].get('headBranch') != pull.get('headRefName') or
                    runs[0].get('event') != event or runs[0].get('status') != 'completed' or
                    runs[0].get('conclusion') not in ('success', 'skipped')):
                return False
            details = github._call('api', f'repos/{repo}/actions/runs/{run_id}')
            if (not isinstance(details, dict) or details.get('id') != run_id or
                    type(details.get('run_attempt')) is not int or details['run_attempt'] != 1 or
                    details.get('name') not in run_names or details.get('path') != workflow_path or
                    details.get('head_sha') != head or
                    details.get('head_branch') != pull.get('headRefName') or details.get('event') != event or
                    details.get('status') != 'completed' or details.get('conclusion') != runs[0]['conclusion']):
                return False
            prs = details.get('pull_requests')
            if not isinstance(prs, list) or not any(
                    isinstance(pr, dict) and pr.get('number') == int(number) and
                    isinstance(pr.get('base'), dict) and pr['base'].get('ref') == 'main' and
                    pr['base'].get('sha') == data['base_commit'] and
                    isinstance(pr.get('head'), dict) and pr['head'].get('ref') == pull.get('headRefName') and
                    pr['head'].get('sha') == head for pr in prs):
                return False
            jobs = _attempt_jobs(github, repo, run_id, 1)
            if jobs is None or (details['conclusion'] == 'skipped' and
                                any(job.get('conclusion') != 'skipped' for job in jobs)):
                return False
            lanes = None
            if workflow_name == 'CI':
                gates = [job for job in jobs if job.get('name') == 'openclaw/ci-gate']
                if (details['conclusion'] != 'success' or len(gates) != 1 or
                        gates[0].get('conclusion') != 'success' or
                        not isinstance(gates[0].get('steps'), list) or
                        not any(isinstance(step, dict) and step.get('name') == 'Verify selected CI lanes' and
                                step.get('status') == 'completed' and step.get('conclusion') == 'success'
                                for step in gates[0]['steps'])):
                    return False
                lanes = _openclaw_lane_log(github.job_log(repo, gates[0]['id']))
                if lanes is None:
                    return False
            latest = github._call('api', f'repos/{repo}/actions/runs/{run_id}')
            stable = ('id', 'run_attempt', 'name', 'path', 'head_sha', 'head_branch', 'event', 'status',
                      'conclusion', 'pull_requests')
            if not isinstance(latest, dict) or any(latest.get(key) != details.get(key) for key in stable):
                return False
            verified[run_id] = (workflow_name, jobs, lanes)
        verified_name, jobs, lanes = verified[run_id]
        if verified_name != workflow_name:
            return False
        matching = [job for job in jobs if job.get('id') == job_id]
        if (len(matching) != 1 or matching[0].get('name') != name or
                matching[0].get('conclusion') != ('success' if is_ci_gate else 'skipped')):
            return False
        if not is_ci_gate:
            checked_skips.add((run_id, job_id))
        if workflow_name == 'CI' and not is_ci_gate:
            lane_names = _OPENCLAW_SKIP_LANES.get(name)
            if not lane_names or any(lanes.get(lane) not in (('skipped', 'false'), ('success', 'false'))
                                     for lane in lane_names):
                return False
    # Never infer aggregate coverage from a different workflow's success.
    ci_runs = [(run_id, jobs) for run_id, (name, jobs, _) in verified.items() if name == 'CI']
    if len(ci_runs) != 1:
        return False
    # The rollup must cover every skipped job from every verified workflow.
    # Otherwise a truncated rollup could hide an inapplicable or unknown job.
    return checked_skips == {(run_id, job['id']) for run_id, (_, jobs, _) in verified.items()
                             for job in jobs if job.get('conclusion') == 'skipped'}


def _required_workflows_pass(github, repo, number, pull, data, head, required, *,
                             base_branch='main', report_pending=False):
    """Verify the latest named PR runs directly; other successful checks do not imply CI ran."""
    pending = []
    active = ('queued', 'in_progress', 'waiting', 'requested', 'pending')
    for name in required:
        runs = github._call('run', 'list', '--repo', repo, '--workflow', name,
                            '--commit', head, '--event', 'pull_request',
                            '--json', 'databaseId,workflowName,headSha,headBranch,status,conclusion,event',
                            '--limit', '2')
        if report_pending and runs == []:
            pending.append(name)
            continue
        if not isinstance(runs, list) or not runs or not isinstance(runs[0], dict):
            return False
        run = runs[0]
        run_id = run.get('databaseId')
        unfinished = (report_pending and run.get('status') in active
                      and run.get('conclusion') in (None, ''))
        if (type(run_id) is not int or run_id < 1 or run.get('workflowName') != name or
                run.get('headSha') != head or run.get('headBranch') != pull.get('headRefName') or
                run.get('event') != 'pull_request' or (not unfinished and
                (run.get('status'), run.get('conclusion')) != ('completed', 'success'))):
            return False
        details = github._call('api', f'repos/{repo}/actions/runs/{run_id}')
        if (not isinstance(details, dict) or details.get('id') != run_id or
                type(details.get('run_attempt')) is not int or details['run_attempt'] != 1 or
                details.get('name') != name or details.get('head_sha') != head or
                details.get('head_branch') != pull.get('headRefName') or
                details.get('event') != 'pull_request'):
            return False
        prs = details.get('pull_requests')
        bound = isinstance(prs, list) and any(
                isinstance(pr, dict) and pr.get('number') == int(number) and
                isinstance(pr.get('base'), dict) and pr['base'].get('ref') == base_branch and
                pr['base'].get('sha') == data['base_commit'] and
                isinstance(pr.get('head'), dict) and pr['head'].get('ref') == pull.get('headRefName') and
                pr['head'].get('sha') == head for pr in prs)
        if unfinished and details.get('status') in active and details.get('conclusion') in (None, ''):
            if not bound and prs != []:
                return False
            pending.append(name)
            continue
        if not bound or (details.get('status'), details.get('conclusion')) != ('completed', 'success'):
            return False
        if unfinished:
            # The run finished between listing and inspecting it. Freshly list it
            # before trusting its jobs or authorizing a write.
            pending.append(name)
            continue
        # A successful workflow conclusion can conceal failures (for example,
        # a workflow-specific known-main-red exception). Check every actual job
        # from this exact attempt, with strict pagination and no unknown states.
        attempt = details['run_attempt']
        jobs = _attempt_jobs(github, repo, run_id, attempt)
        if jobs is None or (any(job.get('conclusion') == 'skipped' for job in jobs) and _checks_pass(pull)):
            # A supposedly all-success rollup omitted at least one skipped job;
            # never trust it as complete or bypass the explicit skip proof.
            return False
        latest = github._call('api', f'repos/{repo}/actions/runs/{run_id}')
        stable = ('id', 'run_attempt', 'name', 'head_sha', 'head_branch', 'event', 'status',
                  'conclusion', 'pull_requests')
        if not isinstance(latest, dict) or any(latest.get(key) != details.get(key) for key in stable):
            return False
    if pending:
        raise WaitingForWorkflows('required CI workflow pending: ' + ', '.join(pending))
    return True


@locked_task('task_path')
def guarded_merge(task_path, repo, number, github=None, *, replay_authority=None):
    return _guarded_merge(task_path, repo, number, github, replay_authority=replay_authority)


def _merge_workflows(data, selected):
    stored = data.get('required_ci_workflows')
    if stored and selected and stored != selected:
        raise DeliveryError('stack CI policy cannot replace the task policy')
    try:
        return workflow.validate_required_ci_workflows(
            selected if stored is None else stored, required=not data.get('local_gate'))
    except workflow.WorkflowError as error:
        raise DeliveryError(str(error)) from error


def _guarded_merge(task_path, repo, number, github, *, stack_binding=None, revalidate=None, deadline=None,
                   replay_authority=None):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repo) or int(number) < 1:
        raise DeliveryError('invalid repository or pull request number')
    github = github or GitHub()
    data = cli.read(Path(task_path))
    require_refactor_intake(task_path, data)
    run_control.admit(task_path, DeliveryError)
    if 'benny_reproduction' in data:
        raise DeliveryError('Benny repair tasks do not authorize merging')
    if 'verification_target' in data and stack_binding is None:
        raise DeliveryError('verification-only task does not authorize merging')
    require_replay_write(task_path, data, repo, replay_authority, 'merge', number=number)
    if stack_binding is not None and (not isinstance(stack_binding, dict) or not callable(revalidate)
                                      or not {'head', 'base', 'head_branch'} <= stack_binding.keys()):
        raise DeliveryError('a stack write requires a pinned member and an evidence recheck')
    stored_workflows = data.get('required_ci_workflows')
    selected_workflows = stack_binding.get('ci_workflows') if stack_binding else None
    head_branch = stack_binding['head_branch'] if stack_binding else f"workbench/{data['id']}"
    local_policy = data.get('local_gate')
    required_workflows = _merge_workflows(data, selected_workflows)
    head, issues = cli.gate(data, 'HEAD')
    if issues:
        raise DeliveryError('local evidence gate failed: ' + '; '.join(issues))
    if stack_binding and (stack_binding['head'] != head or stack_binding['base'] != data['base_commit']):
        raise DeliveryError('task does not match the exact stack revision')
    review = _independent_verification(data, head, destination=repo)
    from workbench import verify_openclaw
    try:
        verify_openclaw.require(data, head, repo)
    except verify_openclaw.GatewayGateError as error:
        raise DeliveryError(str(error)) from error
    if local_policy:
        from workbench import local_gate
        try:
            local_gate.validate(data, head)
        except local_gate.LocalGateError as error:
            raise DeliveryError(str(error)) from error
    if isinstance(github, GitHub):
        github.set_task_deadline(data)
        if deadline is not None:
            github._deadline = min(github._deadline, deadline) if github._deadline is not None else deadline
    owner = repo.split('/')[0]
    if github.login().lower() != owner.lower():
        raise DeliveryError('only the signed-in personal account fork may be merged')
    repository = github.repository(repo)
    if not repository.get('fork') or repository.get('owner', {}).get('login', '').lower() != owner.lower():
        raise DeliveryError('destination is not the signed-in user personal fork')
    branch = repository.get('default_branch')
    if branch != 'main':
        raise DeliveryError('destination default branch is not main')
    branch_info = github.branch_info(repo, branch)
    protected = branch_info.get('protected')
    if type(protected) is not bool:
        raise DeliveryError('cannot determine whether the main branch is protected')
    if local_policy:
        if protected:
            raise DeliveryError('local-only delivery refuses a protected branch')
        rules = github.branch_rules(repo, branch)
        if not isinstance(rules, list) or rules:
            raise DeliveryError('local-only delivery requires no active branch rules')
    if protected:
        protection = github.protection(repo, branch)
        required = protection.get('required_status_checks') or {}
        if required.get('strict') is not True or not (required.get('contexts') or required.get('checks')):
            raise DeliveryError('protected branches need strict required GitHub checks')

    def verify_remote():
        if local_policy:
            require_actions_disabled(github, repo)
        pull = github.pull(repo, number)
        if (pull.get('state') != 'OPEN' or pull.get('isDraft') or pull.get('isCrossRepository')
                or pull.get('headRefName') != head_branch
                or pull.get('headRefOid') != head or pull.get('baseRefName') != branch
                or pull.get('baseRefOid') != data['base_commit']
                or github.branch(repo, branch) != data['base_commit']
                or pull.get('mergeStateStatus') not in (('CLEAN', 'UNSTABLE') if local_policy else ('CLEAN',))
                or cli.read(Path(task_path)).get('required_ci_workflows') != stored_workflows
                or cli.read(Path(task_path)).get('ci_skip_policy') != data.get('ci_skip_policy')
                or cli.read(Path(task_path)).get('local_gate') != local_policy):
            raise DeliveryError('PR head, base, CI or merge state changed or is not ready')
        if not local_policy:
            rollup_ready = _checks_pass(pull) or _openclaw_checks_pass(
                github, repo, number, pull, data, head, required_workflows)
            expecting_rollup = stack_binding is not None and pull.get('statusCheckRollup') == []
            if ((not rollup_ready and not expecting_rollup) or
                    not _required_workflows_pass(github, repo, number, pull, data, head, required_workflows,
                                                 report_pending=stack_binding is not None)):
                raise DeliveryError('PR head, base, CI or merge state changed or is not ready')
            if expecting_rollup:
                raise WaitingForWorkflows('GitHub has not attached the PR check rollup')
        if local_policy:
            try:
                local_gate.validate(cli.read(Path(task_path)), head)
            except local_gate.LocalGateError as error:
                raise DeliveryError(str(error)) from error
            if github.branch_rules(repo, branch) != []:
                raise DeliveryError('branch rules changed before local-only delivery')
    verify_remote()
    # Detect changed local files/evidence again immediately before contacting GitHub.
    _, issues = cli.gate(cli.read(Path(task_path)), head)
    if issues:
        raise DeliveryError('evidence changed before merge: ' + '; '.join(issues))
    verify_remote()

    def recheck_task_bindings():
        latest = cli.read(Path(task_path))
        maintenance = 'project_verification_maintenance'
        if latest.get(maintenance) != data.get(maintenance):
            raise DeliveryError('verification maintenance proof changed before merge')
        if maintenance in latest:
            from workbench import project_verify_delivery
            try:
                project_verify_delivery.require(latest, head)
            except cli.WorkbenchError as error:
                raise DeliveryError(str(error)) from error
        if data.get('phase_binding'):
            if latest.get('phase_binding') != data['phase_binding']:
                raise DeliveryError('approved phase changed before merge')
            _independent_verification(latest, head, destination=repo)

    if protected:
        _, issues = cli.gate(cli.read(Path(task_path)), head)
        if issues:
            raise DeliveryError('evidence or budget changed before merge: ' + '; '.join(issues))
        run_control.admit(task_path, DeliveryError)
        if revalidate:
            revalidate()
        recheck_task_bindings()
        recheck_visual_write(task_path, data, head, repo)
        recheck_refactor_write(task_path, data, head, repo, review)
        require_replay_write(task_path, data, repo, replay_authority, 'merge', number=number)
        github.merge(repo, number, head)
    else:
        # Do not use an indirect merge if protection appeared while validating.
        latest = github.branch_info(repo, branch)
        if latest.get('protected') is not False or latest.get('commit', {}).get('sha') != data['base_commit']:
            raise DeliveryError('main branch protection or base changed before delivery')
        if local_policy and github.branch_rules(repo, branch) != []:
            raise DeliveryError('branch rules changed before local-only push')
        _, issues = cli.gate(cli.read(Path(task_path)), head)
        if issues:
            raise DeliveryError('evidence or budget changed before push: ' + '; '.join(issues))
        if local_policy:
            require_local_write(task_path, data, head, github, repo)
        run_control.admit(task_path, DeliveryError)
        if revalidate:
            revalidate()
        recheck_task_bindings()
        recheck_visual_write(task_path, data, head, repo)
        recheck_refactor_write(task_path, data, head, repo, review)
        require_replay_write(task_path, data, repo, replay_authority, 'merge', number=number)
        github.fast_forward(data['repo'], repo, data['base_commit'], head)
    try:
        final = github.pull(repo, number)
        if not protected:
            for _ in range(3):
                if final.get('state') == 'MERGED':
                    break
                if isinstance(github, GitHub):
                    time.sleep(github._bounded(2))
                else:
                    time.sleep(2)
                final = github.pull(repo, number)
    except DeliveryError as error:
        raise DeliveryError('merge may have completed; inspect the PR and main before retrying') from error
    if (final.get('state') != 'MERGED' or final.get('headRefOid') != head
            or final.get('baseRefName') != branch):
        raise DeliveryError('delivery may have changed main, but GitHub has not confirmed the verified PR merge')
    if not protected:
        try:
            current = github.branch(repo, branch)
        except DeliveryError as error:
            raise DeliveryError('merge may have completed; inspect the PR and main before retrying') from error
        if current != head:
            raise DeliveryError('main changed after delivery; inspect the remote before retrying')
    return {'merged': True, 'repo': repo, 'pr': number, 'verified_head': head}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--task', required=True)
    parser.add_argument('--repo', required=True, help='signed-in user personal fork owner/repo')
    parser.add_argument('--pr', required=True, type=int)
    args = parser.parse_args(argv)
    print(json.dumps(guarded_merge(args.task, args.repo, args.pr), indent=2))


if __name__ == '__main__':
    try:
        main()
    except (DeliveryError, cli.WorkbenchError, OSError, ValueError, KeyError) as exc:
        print(f'delivery: {exc}', file=sys.stderr)
        sys.exit(2)
