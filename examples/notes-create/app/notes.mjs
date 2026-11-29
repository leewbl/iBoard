import { randomUUID } from 'node:crypto';
import { readFileSync, renameSync, statSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { join } from 'node:path';

const directory = process.env.NOTES_DATA_DIR;
const store = join(directory, 'notes.json');
function load() {
  try {
    return JSON.parse(readFileSync(store, 'utf8'));
  } catch (error) {
    if (error.code === 'ENOENT' && statSync(directory).isDirectory()) return [];
    throw error;
  }
}

function search(query, includeArchived) {
  const term = query.trim().toLowerCase();
  return load().reverse().filter(note =>
    (includeArchived || !note.archived) &&
    (note.title.toLowerCase().includes(term) || note.body.toLowerCase().includes(term)));
}

function create(title, body, archived = false) {
  if (typeof title !== 'string' || !title.trim() || typeof body !== 'string') throw Error('title and body required');
  const note = { id: randomUUID(), title: title.trim(), body };
  if (archived) note.archived = true;
  const temporary = `${store}.${note.id}.tmp`;
  writeFileSync(temporary, JSON.stringify([...load(), note]), { flag: 'wx' });
  renameSync(temporary, store);
  return note;
}

const [command, ...args] = process.argv.slice(2);
if (command === 'create') {
  let title, body, archived = false;
  for (let i = 0; i < args.length; i++) {
    if (args[i] === '--title') title = args[++i];
    else if (args[i] === '--body') body = args[++i];
    else if (args[i] === '--archived') archived = true;
    else if (args[i] === '--format' && args[i + 1] === 'json') i++;
    else throw Error('Unknown create option or format');
  }
  console.log(JSON.stringify(create(title, body, archived)));
} else if (command === 'list') {
  console.log(JSON.stringify(load()));
} else if (command === 'search') {
  const [query, ...options] = args;
  let format = 'text';
  let includeArchived = false;
  if (query === undefined) throw Error('Use search QUERY [--include-archived] [--format text|json]');
  for (let i = 0; i < options.length; i++) {
    if (options[i] === '--include-archived') includeArchived = true;
    else if (options[i] === '--format' && ['json', 'text'].includes(options[i + 1])) format = options[++i];
    else throw Error('Unknown search option or format');
  }
  try {
    const matches = search(query, includeArchived);
    if (format === 'json') console.log(JSON.stringify(matches));
    else console.log(matches.map(note => note.title).join('\n') || 'No matching notes');
  } catch {
    console.error('Search unavailable');
    process.exitCode = 1;
  }
} else if (command === 'serve') {
  const revision = process.env.NOTES_REVISION || readFileSync('/opt/notes-revision', 'utf8').trim();
  const html = readFileSync(new URL('./index.html', import.meta.url));
  const server = createServer(async (req, res) => {
    function json(status, data) {
      res.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
      res.end(JSON.stringify(data));
    }
    if (req.method === 'GET' && req.url === '/') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      res.end(html);
    } else if (req.method === 'GET' && req.url === '/health') json(200, { revision, directory: process.env.NOTES_DATA_DIR });
    else if (req.method === 'GET' && req.url === '/notes') {
      try { json(200, load()); } catch { json(503, { error: 'Notes unavailable' }); }
    } else if (req.method === 'GET' && req.url.split('?')[0] === '/search') {
      const params = new URL(req.url, 'http://localhost').searchParams;
      try { json(200, search(params.get('q') ?? '', params.get('includeArchived') === 'true')); }
      catch { json(503, { error: 'Search unavailable' }); }
    } else if (req.method === 'POST' && req.url === '/notes') {
      try {
        let payload = '';
        for await (const chunk of req) payload += chunk;
        const { title, body } = JSON.parse(payload);
        json(201, create(title, body));
      } catch { json(400, { error: 'invalid note' }); }
    } else json(404, { error: 'not found' });
  });
  server.listen(4173, '127.0.0.1', () => console.log('NOTES_LISTENING'));
} else throw Error('Use serve, create --title TITLE --body BODY [--archived], search QUERY [--include-archived] [--format json], or list');
