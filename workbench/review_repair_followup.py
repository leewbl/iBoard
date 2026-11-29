"""Confirm a published review repair, then optionally reply to its original GitHub thread."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from workbench import cli, delivery, pr_watch, review_discussion, review_repair, run_control, start
from workbench.task_lock import task_lock


class FollowupError(ValueError):
    pass


class Forge(review_discussion.DiscussionReader):
    def identity(self):
        return self._call('api', '--method', 'GET', 'user')['login']

    def send_reply(self, repo, number, comment_number, body):
        self._call('api', '--method', 'POST', f'repos/{repo}/pulls/{number}/comments/{comment_number}/replies',
                   '-f', 'body=' + body)

    def resolve(self, thread):
        query = ('mutation($thread:ID!) { resolveReviewThread(input:{threadId:$thread}) '
                 '{ thread { id isResolved } } }')
        value = self._call('api', 'graphql', '--method', 'POST', '-f', 'query=' + query, '-f', 'thread=' + thread)
        if value.get('errors') or value.get('data', {}).get('resolveReviewThread', {}).get('thread') != {
                'id': thread, 'isResolved': True}:
            raise FollowupError('GitHub did not confirm the resolution mutation')


def _message(result, plan_sha):
    candidate = result['candidate']
    # Publish only identifiers and evidence digests. Private reports and local filesystem paths stay local.
    lines = [f"Verified repair at `{candidate}`.", '', 'Focused regression evidence (SHA-256):']
    for label in ('TDD_RED_OWNER', 'TDD_RED', 'TDD_GREEN_OWNER', 'TDD_GREEN'):
        run = result['runs'][label]
        digest = run['sha256']
        if not re.fullmatch('[0-9a-f]{64}', digest):
            raise FollowupError('invalid focused regression digest')
        lines.append(f'- {label}: `{digest}`')
    return '\n'.join([*lines, '', f'<!-- iboard-review-repair {plan_sha} {candidate} -->'])


def _observed(reader, original, result, body, actor):
    repo, pr, head, base = (result[x] for x in ('repo', 'pr', 'candidate', 'base'))
    pull = reader.pull(repo, pr)
    if (pull.get('state') != 'OPEN' or pull.get('headRefOid') != head or pull.get('baseRefOid') != base
            or pull.get('number') != pr or pull.get('url', '').lower() != f'https://github.com/{repo}/pull/{pr}'.lower()):
        raise FollowupError('the open PR must already point at the verified candidate and original target base')
    current = review_discussion.read(repo, pr, result['thread'], expected_head=head, expected_base=base,
                                     timeout=60, reader=review_repair._OpenPull(reader))
    old_rows, rows = original['comments'], current['comments']
    stable = ('id', 'url', 'body', 'createdAt', 'updatedAt', 'author', 'replyTo')
    if (current['path'] != original['path'] or len(rows) not in (len(old_rows), len(old_rows) + 1)
            or any(any(a.get(k) != b.get(k) for k in stable) for a, b in zip(old_rows, rows))):
        raise FollowupError('the original review discussion changed')
    root = old_rows[0]
    endpoint = re.fullmatch(re.escape(f'https://github.com/{repo}/pull/{pr}') + r'#discussion_r([1-9][0-9]*)',
                            root['url'], re.IGNORECASE)
    if not endpoint or root['id'] != result['comment'] or root.get('replyTo') is not None:
        raise FollowupError('cannot identify the original root review comment')
    reply = rows[-1] if len(rows) > len(old_rows) else None
    if reply is not None and (reply.get('body') != body or reply.get('replyTo') != {'id': root['id']}
                              or (reply.get('author') or {}).get('login', '').casefold() != actor.casefold()):
        raise FollowupError('a different reply is now present; re-evaluate the discussion')
    if current['status'] == 'resolved' and reply is None:
        raise FollowupError('the discussion was independently resolved')
    return {'number': int(endpoint[1]), 'reply_id': reply['id'] if reply else None,
            'resolved': current['status'] == 'resolved'}


def follow(plan, expected_sha256, task, candidate, actor, *, action='preview', reader=None):
    from workbench import review_repair_reply
    if action not in ('preview', 'reply', 'resolve') or not pr_watch.SHA.fullmatch(candidate):
        raise FollowupError('select an exact published candidate and supported follow-up action')
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9-]{0,38}(?:\[bot\])?', actor):
        raise FollowupError('select the expected GitHub login')
    path = Path(task).expanduser().resolve(strict=True)
    reader = reader or Forge()
    with task_lock(path):
        result = review_repair_reply.verified_reply(plan, expected_sha256, path)
        if result['candidate'] != candidate:
            raise FollowupError('the selected candidate differs from the independently verified task')
        # Read the same frozen bytes whose digest was approved for the native repair.
        raw = Path(plan).read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise FollowupError('the approved repair plan changed')
        original = json.loads(raw)['discussion']
        if reader.identity().casefold() != actor.casefold():
            raise FollowupError('the authenticated GitHub account differs from the selected author')
        body = _message(result, expected_sha256)
        target = {'repo': result['repo'], 'pr': result['pr'], 'thread': result['thread'], 'candidate': candidate,
                  'plan_sha256': expected_sha256, 'body_sha256': hashlib.sha256(body.encode()).hexdigest(),
                  'actor': actor.casefold()}
        journal = path.parent / 'review-repair-followup.json'
        record = {}
        if journal.is_symlink():
            raise FollowupError('follow-up journal is unsafe')
        if journal.exists():
            # The first pilot wrote this layout without a schema field.
            record = json.loads(journal.read_bytes())
            if (not isinstance(record, dict) or record.get('schema', cli.SCHEMA) != cli.SCHEMA
                    or record.get('target') != target or record.get('phase') not in
                    ('submitting', 'replied', 'resolving', 'resolved')):
                raise FollowupError('existing follow-up journal does not match this task')
        def admit_write():
            run_control.admit(path, FollowupError)
            if review_repair_reply.verified_reply(plan, expected_sha256, path) != result:
                raise FollowupError('local repair evidence changed before publication')

        def observe():
            return _observed(reader, original, result, body, actor)
        current = observe()
        if (record.get('phase') in ('replied', 'resolving', 'resolved')
                and (not record.get('reply_id') or record['reply_id'] != current['reply_id'])):
            raise FollowupError('the recorded reply is missing or has been replaced')
        if (not current['reply_id']
                and (len(original['comments']) >= 500
                     or sum(len(row['body'].encode()) for row in original['comments']) + len(body.encode()) > 1_048_576)):
            raise FollowupError('adding a reply would exceed the discussion readback limit')
        if action == 'preview':
            return {**target, **current, 'status': 'published-candidate-confirmed', 'body': body}
        if not current['reply_id']:
            if record:
                raise FollowupError('reply submission was attempted; reconcile its result before another write')
            admit_write()
            cli.write(journal, {'schema': cli.SCHEMA, 'target': target, 'phase': 'submitting'})
            reader.send_reply(target['repo'], target['pr'], current['number'], body)
            current = observe()
            if not current['reply_id']:
                raise FollowupError('submitted reply not yet visible on the verified thread')
        if action == 'resolve' and not current['resolved']:
            if record.get('phase') in ('resolving', 'resolved'):
                raise FollowupError('resolution previously attempted; inspect the current thread before another write')
            admit_write()
            cli.write(journal, {'schema': cli.SCHEMA, 'target': target, 'phase': 'resolving', 'reply_id': current['reply_id']})
            reply_id = current['reply_id']
            reader.resolve(target['thread'])
            current = observe()
            if not current['resolved'] or current['reply_id'] != reply_id:
                raise FollowupError('thread resolution not yet visible')
        phase = 'resolved' if current['resolved'] else 'replied'
        # A readback of a reply must not clear an outstanding resolve attempt.
        if record.get('phase') not in ('resolving', 'resolved') or current['resolved']:
            cli.write(journal, {'schema': cli.SCHEMA, 'target': target, 'phase': phase, 'reply_id': current['reply_id']})
        return {**target, **current, 'status': phase}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('preview', 'reply', 'resolve'))
    for name in ('plan', 'expected-sha256', 'task', 'candidate', 'actor'):
        parser.add_argument('--' + name, required=True)
    try:
        print(json.dumps(follow(**vars(parser.parse_args(argv))), indent=2))
    except (KeyError, ValueError, OSError, RuntimeError, cli.WorkbenchError, delivery.DeliveryError, pr_watch.WatchError, start.StartError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
