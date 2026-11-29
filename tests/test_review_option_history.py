import base64
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock

from workbench import pr_watch, review_option_history as history


def example(value, heading='First'):
    return f'# {heading}\n```yaml copy\nservice:\n  options: >-\n    --timeout {value}\n```\n'


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.base, self.review, self.head = ('a' * 40, 'b' * 40, 'c' * 40)
        self.body = 'The other flag is unchanged, but `--timeout` was also changed from `5s` to `1s`.'
        self.pages = Mock()
        self.pages.page.side_effect = lambda *args: self.page()
        self.sources = {rev: example(value) + example(value, 'Second') for rev, value in
                        [(self.base, '5s'), (self.review, '1s'), (self.head, '5s')]}
        self.blobs = {}
        self.pages._call.side_effect = self.remote

    def remote(self, api, method, get, url):
        self.assertEqual((api, method, get), ('api', '--method', 'GET'))
        prefix = 'repos/owner/project/contents/guide.md?ref='
        if url.startswith(prefix):
            data = self.sources[url[len(prefix):]].encode()
            oid = hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()
            self.blobs[oid] = data
            return {'path': 'guide.md', 'type': 'file', 'sha': oid, 'size': len(data)}
        prefix = 'repos/owner/project/git/blobs/'
        self.assertTrue(url.startswith(prefix))
        oid = url[len(prefix):]
        data = self.blobs[oid]
        return {'sha': oid, 'encoding': 'base64', 'size': len(data), 'content': base64.b64encode(data).decode()}

    def page(self, **changes):
        root = {'id': 'ROOT', 'body': self.body, 'originalCommit': {'oid': self.review},
                'commit': {'oid': self.head}, 'replyTo': None}
        return {'id': 'THREAD', 'path': 'guide.md', 'originalLine': 5, 'line': None, 'isResolved': True,
                'diffSide': 'RIGHT', 'startDiffSide': None, 'startLine': None, 'originalStartLine': None,
                'isOutdated': True, 'pullRequest': {'url': 'https://github.com/owner/project/pull/8', 'number': 8,
                'headRefOid': self.head, 'baseRefOid': self.base, 'state': 'MERGED', 'isDraft': False},
                'comments': {'nodes': [root], 'totalCount': 1, 'pageInfo': {'hasNextPage': False}}, **changes}

    def read(self, **kwargs):
        args = dict(repo='owner/project', number=8, thread='THREAD', comment='ROOT', path='guide.md',
                    option='--timeout', old='5s', new='1s', base=self.base, head=self.head, reader=self.pages)
        return history.read(**{**args, **kwargs})

    def test_tracks_distinct_sections_through_three_pinned_blobs(self):
        result = self.read()
        self.assertEqual(result['status'], 'restored-at-head')
        self.assertEqual(result['review_line'], 5)
        self.assertEqual(self.pages.page.call_count, 2)
        for name, value in [('base', '5s'), ('review', '1s'), ('head', '5s')]:
            version = result['revisions'][name]
            self.assertEqual([(r['section'], r['value'], r['line']) for r in version['examples']],
                             [(['First'], value, 5), (['Second'], value, 11)])
            data = self.sources[version['commit']].encode()
            self.assertEqual(version['sha256'], hashlib.sha256(data).hexdigest())

    def test_still_present_even_when_thread_was_resolved(self):
        self.sources[self.head] = self.sources[self.review]
        self.assertEqual(self.read()['status'], 'still-present-at-head')

    def test_no_inference_from_unrelated_comment_thread_or_line(self):
        for body in ('--other was changed from 5s to 1s. Please check --timeout.',
                     '--timeout-extra changed from 5s to 1s', '--timeout was changed from 5s to 1s.extra'):
            self.body = body
            self.assertEqual(self.read()['status'], 'inconclusive')
        self.assertEqual(self.read(comment='WRONG')['status'], 'inconclusive')
        self.assertEqual(self.read(path='other.md')['status'], 'inconclusive')
        self.pages._call.assert_not_called()
        self.body = '--timeout changed from 5s to 1s'
        self.pages.page.side_effect = lambda *a: self.page(originalLine=4)
        self.assertIn('review line', self.read()['reason'])

    def test_unsupported_diff_side_and_range_anchors_are_inconclusive(self):
        for change in ({'diffSide': 'LEFT'}, {'diffSide': None}, {'startLine': 3}, {'originalStartLine': 3},
                       {'startDiffSide': 'LEFT'}):
            with self.subTest(change=change):
                self.pages.page.side_effect = lambda *a: self.page(**change)
                self.assertIn('right side', self.read()['reason'])
        self.pages._call.assert_not_called()

    def test_both_initial_and_final_discussion_require_the_pinned_head(self):
        current = self.page()
        drift = {**current, 'pullRequest': {**current['pullRequest'], 'headRefOid': 'd' * 40}}
        for pages in ([drift], [current, drift]):
            self.pages.page.side_effect = pages
            with self.assertRaises(pr_watch.SnapshotChanged):
                self.read()

    def test_prose_missing_moved_conflicting_or_repeated_examples_are_inconclusive(self):
        for head in ('Prose: `--timeout 5s`', example('5s'),
                     example('5s') + example('5s', 'Moved'),
                     example('5s') + example('1s', 'Second'),
                     example('5s') + example('5s'), self.sources[self.head].replace('service:', 'different:'),
                     self.sources[self.head].replace('    --timeout 5s', '    # --timeout 5s'),
                     self.sources[self.head].replace('service:', 'description: |')):
            with self.subTest(head=head):
                self.sources[self.head] = head
                self.assertEqual(self.read()['status'], 'inconclusive')

    def test_local_object_read_ignores_worktree_and_preserves_raw_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'guide.md'
            def git(*args):
                return subprocess.run(['git', '-C', directory, '-c', 'user.name=Tests',
                                       '-c', 'user.email=tests@example.invalid', '-c', 'commit.gpgsign=false',
                                       *args], check=True, capture_output=True).stdout.decode().strip()
            git('init', '-q')
            raw = example('5s').replace('\n', '\r\n').encode()
            path.write_bytes(raw)
            git('-c', 'core.autocrlf=false', 'add', 'guide.md')
            git('commit', '-qm', 'example')
            rev = git('rev-parse', 'HEAD')
            path.write_text('different')
            _, observed = history._blob('owner/project', rev, 'guide.md', directory, None)
            self.assertEqual(observed, raw)
            with self.assertRaises(ValueError):
                history._blob('owner/project', rev, 'missing.md', directory, None)

    def test_malformed_or_falsely_labelled_blob_is_inconclusive(self):
        def corrupt(*args):
            response = self.remote(*args)
            if 'content' in response:
                response['content'] = base64.b64encode(b'x' * response['size']).decode()
            return response
        self.pages._call.side_effect = corrupt
        self.assertIn('does not match', self.read()['reason'])
