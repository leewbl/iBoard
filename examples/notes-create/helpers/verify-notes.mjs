import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { once } from 'node:events';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';

const root = process.env.NOTES_APP || '/app';
const entry = join(root, 'notes.mjs');
const url = 'http://127.0.0.1:4173';
const [mode] = process.argv.slice(2);
const expected = process.env.NOTES_EXPECTED_REVISION || (mode === 'create-note'
  ? readFileSync('/workspace/expected-commit.txt', 'utf8').trim() : undefined);
const directory = mkdtempSync(join(tmpdir(), 'notes-example-'));
const env = { ...process.env, NOTES_DATA_DIR: directory };
const cli = (...args) => JSON.parse(execFileSync(process.execPath, [entry, ...args], { env, encoding: 'utf8' }));
const server = spawn(process.execPath, [entry, 'serve'], { env, stdio: ['ignore', 'pipe', 'inherit'] });
const finished = once(server, 'exit');
const stdout = createInterface({ input: server.stdout });
let browser;
let evidence;
let screenshot = false;
try {
  const [line] = await Promise.race([once(stdout, 'line'), finished.then(() => { throw Error('Notes failed to start'); })]);
  assert.equal(line, 'NOTES_LISTENING');
  const health = await (await fetch(url + '/health')).json();
  assert.equal(health.directory, directory);
  assert.match(health.revision, /^[a-f0-9]{40}$/);
  if (expected) assert.equal(health.revision, expected);
  assert.deepEqual(cli('list'), []);
  evidence = { url, servedCommit: health.revision, emptyAtStart: true };
  if (mode === 'create-note') {
    const require = createRequire(entry);
    const { chromium } = require(process.env.NOTES_PLAYWRIGHT || 'playwright-core');
    browser = await chromium.launch({ headless: true,
      executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || chromium.executablePath() });
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    await page.goto(url);
    const main = page.getByRole('main');
    await main.getByRole('heading', {name: 'All notes'}).waitFor();
    const title = page.getByRole('textbox', {name: 'Title'});
    const body = page.getByRole('textbox', {name: 'Body'});
    const save = page.getByRole('button', {name: 'Save note'});
    async function blankEditor() {
      await page.getByRole('form', {name: 'Note editor'}).waitFor();
      assert.equal(await title.inputValue(), '');
      assert.equal(await body.inputValue(), '');
      assert(await title.evaluate(node => node === document.activeElement));
      assert(await save.isDisabled());
    }
    async function reopen(name, contents) {
      await page.getByRole('link', {name: 'All notes'}).click();
      await main.getByRole('link', {name, exact: true}).click();
      await main.getByRole('heading', {name, exact: true}).waitFor();
      const observed = { title: await title.inputValue(), body: await body.inputValue() };
      assert.deepEqual(observed, { title: name, body: contents });
      return observed;
    }
    await page.getByRole('button', {name: 'New note'}).click();
    await blankEditor();
    await title.fill('  Release checklist  ');
    await body.fill('Tag and publish');
    assert(await save.isEnabled());
    await save.click();
    await main.getByRole('heading', {name: 'Release checklist', exact: true}).waitFor();
    assert.equal(await main.getByRole('status').innerText(), 'Note saved');
    await reopen('Release checklist', 'Tag and publish');
    const beforeCancel = cli('list');
    assert.deepEqual(beforeCancel.map(({title, body}) => [title, body]), [['Release checklist', 'Tag and publish']]);
    await page.getByRole('link', {name: 'All notes'}).click();
    await main.getByRole('link', {name: 'Release checklist'}).waitFor();
    await page.getByRole('button', {name: 'New note'}).focus();
    await page.keyboard.press('n');
    await blankEditor();
    await title.fill('Discard me');
    await body.fill('unsaved');
    await body.press('End');
    await page.keyboard.press('n');
    assert.equal(await body.inputValue(), 'unsavedn');
    assert.equal(await title.inputValue(), 'Discard me');
    await page.getByRole('button', {name: 'Cancel'}).click();
    await main.getByRole('heading', {name: 'All notes'}).waitFor();
    assert.equal(await main.getByRole('link', {name: 'Discard me'}).count(), 0, 'Cancel left the discarded note in the list');
    assert.deepEqual(cli('list'), beforeCancel, 'Cancel changed the saved list');
    const created = cli('create', '--title', 'CLI note', '--body', 'Created from terminal', '--format', 'json');
    assert(created.id && created.title === 'CLI note');
    await page.reload();
    const reopened = [await reopen('CLI note', 'Created from terminal'),
      await reopen('Release checklist', 'Tag and publish')];
    await page.getByRole('link', {name: 'All notes'}).click();
    await main.getByRole('link', {name: 'CLI note'}).waitFor();
    const listing = await main.ariaSnapshot();
    assert.deepEqual(await main.getByRole('link').allTextContents(), ['Release checklist', 'CLI note']);
    await page.screenshot({ path: process.env.WORKBENCH_SCREENSHOT_PATH });
    screenshot = true;
    evidence = { ...evidence, phase: 'ui', screenshot, cliNote: created, reopened, savedRows: cli('list'),
      cancelPreservedList: true, shortcutTypedInField: true, listAria: listing };
  } else assert.equal(mode, 'doctor');
} finally {
  try { await browser?.close(); } finally {
    stdout.close();
    if (server.exitCode === null && server.signalCode === null) server.kill();
    await finished;
    rmSync(directory, { recursive: true, force: true });
  }
}
assert(!existsSync(directory));
console.log(JSON.stringify({ ...evidence, removedFixture: true }));
console.log(mode === 'doctor' ? 'NOTES_DOCTOR_PASS' : 'NOTES_CREATE_PASS');
