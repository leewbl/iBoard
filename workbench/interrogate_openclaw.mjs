// iBoard-owned, read-only driver for OpenClaw's Slack reply routing.
import { createHash } from 'node:crypto';
import fs from 'node:fs';

const manifest = fs.readFileSync(new URL('./tree.bin', import.meta.url));
verifyTree(manifest);
await import('/app/scripts/tsx.mjs');
const { buildSlackThreadingToolContext } = await import('/app/extensions/slack/src/threading-tool-context.ts');
const [flag, value] = process.argv.slice(2);
const input = flag === '--iboard-input' ? JSON.parse(value) : { origin: flag, clock: 0 };
if (!['top', 'thread', 'transport-thread', 'reply-thread'].includes(input.origin) || !Number.isInteger(input.clock) || input.clock < 0 || input.clock > 60) {
  throw new Error('Unknown Slack routing input');
}
const parent = `${1773000000 + input.clock}.012345`;
const current = `${1773000100 + input.clock}.234567`;
const context = { ChatType: 'channel', To: 'channel:C123', NativeChannelId: 'C123', CurrentMessageId: current, ReplyToMode: 'off' };
if (input.origin === 'thread') context.MessageThreadId = parent;
if (input.origin === 'transport-thread') context.TransportThreadId = parent;
if (input.origin === 'reply-thread') context.ReplyToId = parent;
const result = buildSlackThreadingToolContext({ cfg: { channels: { slack: { replyToMode: 'off' } } }, context });
const thread = result.currentThreadTs;
const route = thread == null ? 'top' : thread === parent ? 'original-thread' : thread === current ? 'current-message' : 'other';
console.log('IBOARD_RESULT ' + JSON.stringify(route));

function verifyTree(raw) {
  const entries = raw.toString('utf8').split('\0');
  if (entries.pop() !== '' || !entries.length) throw new Error('Incomplete Git manifest');
  for (const entry of entries) {
    const tab = entry.indexOf('\t');
    const [mode, type, oid] = entry.slice(0, tab).split(' ');
    const name = entry.slice(tab + 1);
    if (tab < 0 || type !== 'blob' || !['100755', '100644', '120000'].includes(mode) || name.split('/').some(p => !p || p === '..' || p === '.')) {
      throw new Error('Unsupported Git entry');
    }
    const path = `/app/${name}`;
    const stat = fs.lstatSync(path);
    const link = mode === '120000';
    if (link ? !stat.isSymbolicLink() : !stat.isFile() || Boolean(stat.mode & 0o111) !== (mode === '100755')) {
      throw new Error('Tracked mode differs at ' + name);
    }
    const bytes = link ? fs.readlinkSync(path, { encoding: 'buffer' }) : fs.readFileSync(path);
    const hash = createHash('sha1').update(`blob ${bytes.length}\0`).update(bytes).digest('hex');
    if (hash !== oid) throw new Error('Tracked content differs at ' + name);
  }
  console.log('IBOARD_TREE ' + createHash('sha256').update(raw).digest('hex') + ' ' + entries.length);
}
