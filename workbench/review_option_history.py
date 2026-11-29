"""Compare one reviewed option in fenced Markdown YAML examples at three immutable revisions."""
import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
from urllib.parse import quote

from workbench import cli, delivery, pr_watch, review_discussion


LIMIT = 512_000
OPTION = r'--[a-z][a-z0-9]*(?:-[a-z0-9]+)*'
VALUE = r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}'
ARG = re.compile(rf'( *)(?P<option>{OPTION})(?: +|=)(?P<value>{VALUE}) *')
FENCE = re.compile(r' {0,3}(`{3,}|~{3,})(.*)')
HEADING = re.compile(r' {0,3}(#{1,6}) +(.+?) *')
SAFE_PATH = re.compile(r'[A-Za-z0-9_./-]+\.md')


def _blob(repo, revision, path, checkout, reader):
    if checkout is None:
        item = reader._call('api', '--method', 'GET',
                            f'repos/{repo}/contents/{quote(path)}?ref={revision}')
        if not isinstance(item, dict) or item.get('type') != 'file' or item.get('path') != path:
            raise ValueError('GitHub did not return the pinned file')
        oid, size = item.get('sha'), item.get('size')
        if not pr_watch.SHA.fullmatch(str(oid)) or type(size) is not int or not 0 <= size <= LIMIT:
            raise ValueError('invalid or oversized GitHub blob')
        blob = reader._call('api', '--method', 'GET', f'repos/{repo}/git/blobs/{oid}')
        if (not isinstance(blob, dict) or blob.get('sha') != oid or blob.get('size') != size
                or blob.get('encoding') != 'base64' or not isinstance(blob.get('content'), str)):
            raise ValueError('GitHub blob metadata differs from the pinned file')
        raw = base64.b64decode(''.join(blob['content'].splitlines()), validate=True)
    else:
        def git(*args):
            return subprocess.run(['git', '--no-replace-objects', '-C', str(checkout), *args],
                                  capture_output=True, timeout=20, check=True).stdout
        if git('cat-file', '-t', revision).strip() != b'commit':
            raise ValueError('the pinned revision must name a commit')
        entry = git('ls-tree', '-z', revision, '--', path).rstrip(b'\0').partition(b'\t')
        if entry[2] != path.encode() or not re.fullmatch(rb'100(?:644|755) blob [a-f0-9]{40}', entry[0]):
            raise ValueError('the pinned path must name a regular file')
        oid = entry[0].decode().split()[2]
        size = int(git('cat-file', '-s', oid))
        if size > LIMIT:
            raise ValueError('oversized local blob')
        raw = git('cat-file', 'blob', oid)
    if len(raw) != size or hashlib.sha1(f'blob {len(raw)}\0'.encode() + raw).hexdigest() != oid:
        raise ValueError('blob content does not match the pinned Git object')
    return oid, raw


def _example(block, headings, info, token, option):
    matches = [(n, line) for n, line in block if token.search(line)]
    if not matches:
        return None
    if len(matches) != 1 or info.split()[:1] not in (['yaml'], ['yml']):
        raise ValueError('option occurs in an unsupported or ambiguous code example')
    line_no, excerpt = matches[0]
    arg = ARG.fullmatch(excerpt)
    if not arg or arg['option'] != option:
        raise ValueError('option must occupy its own literal YAML options line')
    # Only accept a scalar nested beneath plain mapping keys. A look-alike inside
    # a script, comment or another YAML literal cannot anchor an observation.
    indent = len(arg[1])
    parent_line = None
    for n, line in reversed(block[:line_no - block[0][0]]):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        depth = len(line) - len(line.lstrip(' '))
        if depth >= indent:
            continue
        if parent_line is None:
            if not re.fullmatch(r' *options: [>|][-+]? *', line):
                raise ValueError('option must belong to a YAML options block scalar')
            parent_line = n
        elif not re.fullmatch(r' *[A-Za-z0-9_.-]+: *', line):
            raise ValueError('unsupported YAML nesting around the option')
        indent = depth
    if parent_line is None or indent:
        raise ValueError('cannot identify the YAML options mapping')
    # Keep the full code context except for the selected literal and numeric
    # sibling option values, which often change together in an example.
    masked = []
    in_options = False
    for n, line in block:
        if n == parent_line:
            in_options = True
        elif in_options and line.strip() and len(line) - len(line.lstrip(' ')) < len(arg[1]):
            in_options = False
        sibling = ARG.fullmatch(line) if in_options else None
        if sibling and (n == line_no or sibling[1] == arg[1] and sibling['value'][0].isdigit()):
            line = line[:sibling.start('value')] + '<value>' + line[sibling.end('value'):]
        masked.append(line)
    context = hashlib.sha256(('\n'.join([info, *masked])).encode()).hexdigest()
    return {'section': list(headings.values()), 'context_sha256': context, 'line': line_no,
            'excerpt': excerpt.strip(), 'value': arg['value']}


def _examples(source, option):
    token = re.compile(r'(?<![A-Za-z0-9_-])' + re.escape(option) + r'(?![A-Za-z0-9_-])')
    headings, found, seen = {}, [], set()
    marker, info, block = '', '', []
    in_comment = False
    for n, line in enumerate(source.splitlines(), 1):
        fence = FENCE.fullmatch(line)
        if marker:
            if fence and fence[1][0] == marker[0] and len(fence[1]) >= len(marker) and not fence[2].strip():
                row = _example(block, headings, info, token, option)
                if row:
                    identity = tuple(row['section']), row['context_sha256']
                    if identity in seen:
                        raise ValueError('identical option examples share the same section')
                    seen.add(identity)
                    found.append(row)
                marker = ''
            else:
                block.append((n, line))
        elif in_comment or '<!--' in line:
            in_comment = '-->' not in line
        elif fence:
            marker, info, block = fence[1], fence[2].strip(), []
        elif heading := HEADING.fullmatch(line):
            level = len(heading[1])
            headings = {k: v for k, v in headings.items() if k < level}
            headings[level] = heading[2]
    if marker or not found:
        raise ValueError('no complete unambiguous option examples')
    return found


def _review_anchor(discussion, comment_id, path, option, old, new):
    if discussion['path'] != path:
        raise ValueError('thread path differs from the selected Markdown file')
    if discussion.get('anchor') != {'diffSide': 'RIGHT', 'startDiffSide': None,
                                    'startLine': None, 'originalStartLine': None}:
        raise ValueError('review must anchor a single line on the right side of the diff')
    comment = discussion['comments'][0]
    if comment['id'] != comment_id or 'replyTo' not in comment or comment['replyTo'] is not None:
        raise ValueError('select the original review comment in the pinned thread')
    body = comment['body'].replace('`', '')
    transition = (rf'(?<![\w-]){re.escape(option)}\s+(?:was\s+|is\s+|has been\s+)?'
                  rf'(?:also\s+)?changed\s+from\s+{re.escape(old)}\s+to\s+{re.escape(new)}(?![\w-]|\.[\w])')
    if not re.search(transition, body):
        raise ValueError('comment does not explicitly describe the selected option changing from old to new')
    original = comment.get('originalCommit')
    if original is not None:
        commit, line = original, discussion['original_line']
    else:
        commit, line = comment.get('commit'), discussion['line']
    if not isinstance(commit, dict) or not pr_watch.SHA.fullmatch(str(commit.get('oid'))) or type(line) is not int or line < 1:
        raise ValueError('review commit or corresponding line is unavailable')
    return commit['oid'], line


def read(repo, number, thread, comment, base, head, path, option, old, new, *, checkout=None, reader=None):
    if (not pr_watch.SHA.fullmatch(base) or not pr_watch.SHA.fullmatch(head)
            or not SAFE_PATH.fullmatch(path) or any(p in ('', '.', '..') for p in path.split('/'))
            or not re.fullmatch(OPTION, option) or old == new or not all(re.fullmatch(VALUE, v) for v in (old, new))):
        raise ValueError('supply exact commits, a relative Markdown path, and distinct literal option values')
    reader = reader or review_discussion.DiscussionReader()

    def discussion():
        return review_discussion.read(repo, number, thread, expected_base=base, expected_head=head, reader=reader,
                                      include_anchor=True)

    selected = discussion()
    result = {'schema': cli.SCHEMA, 'mode': 'review-option-history', 'status': 'inconclusive',
              'repo': repo, 'pr': number, 'thread': thread, 'comment': comment, 'base': base, 'head': head,
              'path': path, 'option': option, 'old': old, 'new': new, 'revisions': {}}
    try:
        review, line = _review_anchor(selected, comment, path, option, old, new)
        result.update(review=review, review_line=line, diff_side='RIGHT')
        versions = []
        for name, revision in (('base', base), ('review', review), ('head', head)):
            oid, raw = _blob(repo, revision, path, checkout, reader)
            examples = _examples(raw.decode('utf-8'), option)
            result['revisions'][name] = {'commit': revision, 'blob': oid, 'sha256': hashlib.sha256(raw).hexdigest(),
                                         'examples': examples}
            versions.append(examples)
        if not any(row['line'] == line for row in versions[1]):
            raise ValueError('review line does not identify the selected option')
        contexts = [[(r['section'], r['context_sha256']) for r in rows] for rows in versions]
        if contexts[0] != contexts[1] or contexts[1] != contexts[2]:
            raise ValueError('option example contexts differ between revisions')
        values = [{r['value'] for r in rows} for rows in versions]
        if values[:2] != [{old}, {new}] or values[2] not in ({old}, {new}):
            raise ValueError('examples conflict or the requested value transition was not observed')
        if _review_anchor(discussion(), comment, path, option, old, new) != (review, line):
            raise pr_watch.SnapshotChanged('review anchor changed while reading the blobs')
        result['status'] = 'restored-at-head' if values[2] == {old} else 'still-present-at-head'
    except (ValueError, subprocess.SubprocessError, OSError, delivery.DeliveryError) as exc:
        result['reason'] = str(exc)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('repo', 'thread', 'comment', 'base', 'head', 'path', 'option', 'old', 'new'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--pr', dest='number', type=int, required=True)
    parser.add_argument('--checkout', help='Read blobs from this local Git repository')
    try:
        report = read(**vars(parser.parse_args()))
    except (ValueError, pr_watch.WatchError, delivery.DeliveryError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return int(report['status'] == 'inconclusive')


if __name__ == '__main__':
    sys.exit(main())
