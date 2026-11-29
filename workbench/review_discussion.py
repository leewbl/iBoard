"""Read the full discussion for one review thread on one selected GitHub PR."""
import time

from workbench import cli, pr_watch


QUERY = '''
query($thread:ID!, $after:String, $count:Int!) {
  node(id:$thread) {
    ... on PullRequestReviewThread {
      id path line originalLine diffSide startDiffSide startLine originalStartLine isOutdated isResolved
      pullRequest { number url state isDraft headRefOid baseRefOid }
      comments(first:$count, after:$after) {
        totalCount pageInfo { hasNextPage endCursor }
        nodes {
          id url createdAt updatedAt body outdated author { login }
          commit { oid } originalCommit { oid } replyTo { id }
        }
      }
    }
  }
}
'''


class DiscussionReader(pr_watch.GitHubReader):
    def page(self, thread, cursor, count):
        args = ['api', 'graphql', '--method', 'POST', '-f', 'query=' + QUERY,
                '-f', 'thread=' + thread, '-F', f'count={count}']
        if cursor is not None:
            args.extend(('-f', 'after=' + cursor))
        response = self._call(*args)
        if not isinstance(response, dict) or response.get('errors') or not isinstance(response.get('data'), dict):
            raise pr_watch.WatchError('GitHub did not return a complete discussion page')
        return response['data'].get('node')


def read(repo, number, thread_id, *, expected_head=None, expected_base=None, timeout=600, reader=None,
         page_size=20, include_anchor=False):
    if (not isinstance(repo, str) or not pr_watch.REPO.fullmatch(repo) or type(number) is not int or number < 1
            or not isinstance(thread_id, str) or not thread_id.strip() or len(thread_id) > 256
            or type(page_size) is not int or not 1 <= page_size <= 50
            or type(timeout) is not int or not 1 <= timeout <= 86400
            or any(sha is not None and (not isinstance(sha, str) or not pr_watch.SHA.fullmatch(sha))
                   for sha in (expected_head, expected_base))):
        raise pr_watch.WatchError('provide a repository, one PR number, a thread ID and valid revision bounds')
    if reader is None:
        reader = DiscussionReader()
    reader.set_deadline(time.monotonic() + timeout)
    url = f'https://github.com/{repo}/pull/{number}'
    cursor, initial = None, None
    cursors, seen = set(), set()
    messages = []
    body_bytes = 0
    while True:
        thread = reader.page(thread_id, cursor, page_size)
        if not isinstance(thread, dict) or thread.get('id') != thread_id:
            raise pr_watch.WatchError('GitHub did not return the selected discussion')
        pull = thread.get('pullRequest')
        if (not isinstance(pull, dict) or pull.get('number') != number
                or str(pull.get('url')).casefold() != url.casefold()
                or any(not pr_watch.SHA.fullmatch(str(pull.get(k))) for k in ('headRefOid', 'baseRefOid'))
                or type(thread.get('isResolved')) is not bool or type(thread.get('isOutdated')) is not bool):
            raise pr_watch.WatchError('discussion does not match the selected PR and revisions')
        head, base = pull['headRefOid'], pull['baseRefOid']
        if (expected_head and expected_head != head) or (expected_base and expected_base != base):
            raise pr_watch.SnapshotChanged('discussion revisions differ from the pinned PR')
        comments = thread.get('comments')
        if not isinstance(comments, dict):
            raise pr_watch.WatchError('review comments unavailable')
        total, rows, page = comments.get('totalCount'), comments.get('nodes'), comments.get('pageInfo')
        if (type(total) is not int or not 1 <= total <= 500 or not isinstance(rows, list) or not rows
                or len(rows) > page_size or not isinstance(page, dict) or type(page.get('hasNextPage')) is not bool):
            raise pr_watch.WatchError('review discussion is incomplete or exceeds 500 comments')
        identity = (pr_watch._identity(pull), thread['isResolved'], thread['isOutdated'],
                    thread.get('path'), thread.get('line'), thread.get('originalLine'), total)
        if include_anchor:
            fields = ('diffSide', 'startDiffSide', 'startLine', 'originalStartLine')
            anchor = {key: thread[key] for key in fields if key in thread}
            identity += (anchor,)
        if initial is not None and identity != initial:
            raise pr_watch.SnapshotChanged('discussion or PR changed during pagination')
        initial = identity
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id']
                    or row['id'] in seen or not isinstance(row.get('body'), str)):
                raise pr_watch.WatchError('invalid or duplicate review comment')
            body_bytes += len(row['body'].encode('utf-8'))
            if body_bytes > 1_048_576:
                raise pr_watch.WatchError('selected discussion exceeds the 1 MiB text limit')
            seen.add(row['id'])
            messages.append(row)
        if not page['hasNextPage']:
            if len(messages) != total:
                raise pr_watch.WatchError('missing comments in the review discussion')
            break
        cursor = page.get('endCursor')
        if not isinstance(cursor, str) or not cursor or cursor in cursors or len(messages) >= total:
            raise pr_watch.WatchError('review comment pagination did not advance')
        cursors.add(cursor)
    return {'schema': cli.SCHEMA, 'mode': 'threads-only', 'status': 'resolved' if thread['isResolved'] else 'unresolved',
            'repo': repo, 'pr': number, 'head': head, 'base': base, 'thread': thread_id,
            'path': thread.get('path'), 'line': thread.get('line'), 'original_line': thread.get('originalLine'),
            'outdated': thread['isOutdated'], 'observed_at': cli.now(), 'comments': messages,
            **({'anchor': anchor} if include_anchor else {})}
