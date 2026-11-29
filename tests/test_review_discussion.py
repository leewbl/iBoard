from copy import deepcopy
import unittest
from unittest.mock import Mock

from workbench import pr_watch, review_discussion


class DiscussionTests(unittest.TestCase):
    def setUp(self):
        self.pull = {'number': 8, 'url': 'https://github.com/owner/project/pull/8', 'state': 'OPEN',
                     'headRefOid': 'a' * 40, 'baseRefOid': 'b' * 40, 'isDraft': False}
        self.thread = {'id': 'THREAD', 'isResolved': False, 'isOutdated': True, 'path': 'doc.md',
                       'line': None, 'originalLine': 4, 'pullRequest': self.pull}
        self.reader = Mock()

    def page(self, index, more, **changes):
        comment = {'id': str(index), 'url': self.pull['url'] + '#discussion_r' + str(index),
                   'author': {'login': 'writer'}, 'body': ('observation' if index == 1 else 'clarification') * 200,
                   'createdAt': '2020-01-01T00:00:00Z', 'updatedAt': '2020-01-01T00:00:00Z',
                   'commit': {'oid': 'a' * 40}, 'originalCommit': {'oid': 'b' * 40},
                   'replyTo': {'id': '1'} if index > 1 else None, 'outdated': True}
        return {**deepcopy(self.thread), **changes, 'comments': {'nodes': [comment], 'totalCount': 2,
                'pageInfo': {'endCursor': str(index), 'hasNextPage': more}}}

    def read(self, **kwargs):
        return review_discussion.read('owner/project', 8, 'THREAD', reader=self.reader, **kwargs)

    def test_complete_paginated_discussion_preserves_root_and_clarification(self):
        self.reader.page.side_effect = [self.page(1, True), self.page(2, False)]
        result = self.read(expected_head='a'*40)
        self.assertEqual([r['id'] for r in result['comments']], ['1', '2'])
        self.assertEqual(result['comments'][1]['replyTo'], {'id': '1'})
        self.assertEqual(result['comments'][1]['body'], 'clarification' * 200)
        self.assertEqual(result['status'], 'unresolved')
        self.assertEqual(result['head'], self.pull['headRefOid'])
        self.assertEqual(result['original_line'], 4)

    def test_moved_or_mismatched_discussion_blocks_the_snapshot(self):
        for change in [{'isResolved': True}, {'id': 'other'},
                       {'pullRequest': {**self.pull, 'headRefOid': 'e'*40}},
                       {'pullRequest': {**self.pull, 'url': 'https://github.com/other/project/pull/8'}}]:
            with self.subTest(change=change):
                self.reader.page.side_effect = [self.page(1, True), self.page(2, False, **change)]
                with self.assertRaises(pr_watch.WatchError):
                    self.read()

    def test_pinned_commit_and_input_bounds_apply_before_printing_a_discussion(self):
        for value in [True, 'main', 123]:
            with self.subTest(value=value), self.assertRaises(pr_watch.WatchError):
                self.read(expected_head=value)
        self.reader.page.assert_not_called()
        self.reader.page.return_value = self.page(1, True)
        with self.assertRaisesRegex(pr_watch.SnapshotChanged, 'pinned PR'):
            self.read(expected_head='c' * 40)

    def test_incomplete_or_duplicated_comments_do_not_return_a_complete_discussion(self):
        for pages in [[self.page(1, False)], [self.page(1, True), self.page(1, False)]]:
            self.reader.page.side_effect = pages
            with self.assertRaises(pr_watch.WatchError):
                self.read()
