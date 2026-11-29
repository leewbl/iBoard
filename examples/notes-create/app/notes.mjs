import { randomUUID } from 'node:crypto';
import { existsSync, readFileSync, renameSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { join } from 'node:path';

const store = join(process.env.NOTES_DATA_DIR, 'notes.json');
const load = () => existsSync(store) ? JSON.parse(readFileSync(store, 'utf8')) : [];

function create(title, body) {
  if (typeof title !== 'string' || !title.trim() || typeof body !== 'string') throw Error('title and body required');
  const note = { id: randomUUID(), title: title.trim(), body };
  const temporary = `${store}.${note.id}.tmp`;
  writeFileSync(temporary, JSON.stringify([...load(), note]), { flag: 'wx' });
  renameSync(temporary, store);
  return note;
}

const [command, ...args] = process.argv.slice(2);
if (command === 'create') {
  const get = (name) => args.includes(name) ? args[args.indexOf(name) + 1] : undefined;
  console.log(JSON.stringify(create(get('--title'), get('--body'))));
} else if (command === 'list') {
  console.log(JSON.stringify(load()));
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
    else if (req.method === 'GET' && req.url === '/notes') json(200, load());
    else if (req.method === 'POST' && req.url === '/notes') {
      try {
        let payload = '';
        for await (const chunk of req) payload += chunk;
        const { title, body } = JSON.parse(payload);
        json(201, create(title, body));
      } catch { json(400, { error: 'invalid note' }); }
    } else json(404, { error: 'not found' });
  });
  server.listen(4173, '127.0.0.1', () => console.log('NOTES_LISTENING'));
} else throw Error('Use serve, create --title TITLE --body BODY --format json, or list');
