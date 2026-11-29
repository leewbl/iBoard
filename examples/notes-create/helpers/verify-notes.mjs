import assert from 'node:assert/strict';
import { spawn, spawnSync, execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { existsSync, mkdtempSync, readFileSync, renameSync, rmSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';

const root = process.env.NOTES_APP || '/app';
const entry = join(root, 'notes.mjs');
const url = 'http://127.0.0.1:4173';
const [mode] = process.argv.slice(2);
const expected = process.env.NOTES_EXPECTED_REVISION || (mode !== 'doctor'
  ? readFileSync('/workspace/expected-commit.txt', 'utf8').trim() : undefined);
const directory = mkdtempSync(join(tmpdir(), 'notes-example-'));
const env = { ...process.env, NOTES_DATA_DIR: directory };
const cliText = (...args) => execFileSync(process.execPath, [entry, ...args], { env, encoding: 'utf8' }).trimEnd();
const cli = (...args) => JSON.parse(cliText(...args));
const server = spawn(process.execPath, [entry, 'serve'], { env, stdio: ['ignore', 'pipe', 'inherit'] });
const finished = once(server, 'exit');
const stdout = createInterface({ input: server.stdout });
let browser;
let evidence;
let screenshot = false;

async function openBrowser() {
  const require = createRequire(entry);
  const { chromium } = require(process.env.NOTES_PLAYWRIGHT || 'playwright-core');
  browser = await chromium.launch({ headless: true,
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || chromium.executablePath() });
  const page = await browser.newPage();
  page.setDefaultTimeout(6000);
  await page.goto(url);
  return page;
}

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
    const page = await openBrowser();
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
  } else if (mode === 'search') {
    const page = await openBrowser();
    evidence = { ...evidence, ...await verifySearch(page) };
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
console.log({ doctor: 'NOTES_DOCTOR_PASS', 'create-note': 'NOTES_CREATE_PASS', search: 'NOTES_SEARCH_PASS' }[mode]);

async function verifySearch(page) {
  const quarterly = cli('create', '--title', 'Quarterly plan', '--body', 'Draft budget');
  const grocery = cli('create', '--title', 'Grocery list', '--body', 'Buy milk');
  const archived = cli('create', '--title', 'Archived forecast', '--body', 'Past budget', '--archived');
  const store = join(directory, 'notes.json');
  const before = readFileSync(store);
  assert.deepEqual(cli('list'), [quarterly, grocery, archived]);

  const toolbar = page.getByRole('button', { name: 'Search', exact: true });
  const dialog = page.getByRole('dialog', { name: 'Search notes' });
  const query = dialog.getByRole('searchbox', { name: 'Search notes' });
  const results = dialog.getByRole('list', { name: 'Search results' });
  const recent = dialog.getByRole('region', { name: 'Recent notes' });
  const empty = dialog.getByRole('status', { name: 'No matching notes' });
  const unavailable = dialog.getByRole('status', { name: 'Search unavailable' });
  const includeArchived = dialog.getByRole('checkbox', { name: 'Include archived' });

  async function checkOpen() {
    await recent.waitFor();
    assert(await query.evaluate(node => node === document.activeElement));
    assert.equal(await query.inputValue(), '');
    assert.equal(await includeArchived.isChecked(), false);
  }
  async function matches(expected, message) {
    await results.or(empty).or(unavailable).waitFor();
    const links = results.getByRole('link');
    const titles = await links.allTextContents();
    assert.deepEqual([...titles].sort(), expected.map(note => note.title).sort(), message);
    return titles;
  }

  await toolbar.click();
  await checkOpen();
  await dialog.getByRole('button', { name: 'Close search' }).click();
  await toolbar.focus();
  await page.keyboard.press('/');
  await checkOpen();
  await query.press('/');
  assert.equal(await query.inputValue(), '/');
  await query.fill('quarterly');
  const titleMatches = await matches([quarterly], 'Title search omitted Quarterly plan or returned unrelated notes');

  await query.fill('budget');
  const bodyMatches = await matches([quarterly], 'Body-only search omitted Quarterly plan or returned unrelated notes');
  const row = results.getByRole('listitem').filter({ has: page.getByRole('link', { name: quarterly.title }) });
  await row.getByText(quarterly.body, { exact: true }).waitFor();
  const resultsAria = await dialog.ariaSnapshot();
  for (const text of ['Search notes', 'budget', quarterly.title, quarterly.body]) assert(resultsAria.includes(text));
  await page.screenshot({ path: process.env.WORKBENCH_SCREENSHOT_PATH });

  await includeArchived.check();
  const withArchived = await matches([archived, quarterly], 'Opting into archived results did not include both notes');
  await results.getByRole('link', { name: quarterly.title, exact: true }).click();
  await dialog.waitFor({ state: 'hidden' });
  const main = page.getByRole('main');
  await main.getByRole('heading', { name: quarterly.title, exact: true }).waitFor();
  const body = main.getByRole('textbox', { name: 'Body' });
  assert.equal(await main.getByRole('textbox', { name: 'Title' }).inputValue(), quarterly.title);
  assert.equal(await body.inputValue(), quarterly.body);
  await body.press('End');
  await body.press('/');
  assert.equal(await body.inputValue(), quarterly.body + '/');
  assert.equal(await dialog.isVisible(), false);

  await toolbar.click();
  await checkOpen();
  await query.fill('volcano');
  await empty.waitFor();
  assert.equal(await unavailable.count(), 0);
  const cliMiss = cli('search', 'volcano', '--format', 'json');
  assert.deepEqual(cliMiss, []);
  await dialog.getByRole('button', { name: 'Clear search' }).click();
  await recent.waitFor();
  assert.equal(await query.inputValue(), '');
  assert.equal(await results.count(), 0);
  assert.equal(await empty.count(), 0);
  const recentTitles = await recent.getByRole('link').allTextContents();
  assert.deepEqual(recentTitles, [grocery.title, quarterly.title]);

  // Move only this invocation's temporary directory to exercise the actual storage error.
  const offlineDirectory = directory + '-offline';
  let unavailableExit;
  renameSync(directory, offlineDirectory);
  try {
    const response = page.waitForResponse(r => new URL(r.url()).pathname === '/search');
    await query.fill('budget');
    assert.equal((await response).status(), 503);
    await unavailable.waitFor();
    assert.equal(await empty.count(), 0);
    const failed = spawnSync(process.execPath, [entry, 'search', 'budget', '--format', 'json'], { env, encoding: 'utf8' });
    if (failed.error) throw failed.error;
    unavailableExit = failed.status;
    assert.equal(unavailableExit, 1);
    assert.equal(failed.stdout.trim(), '');
    assert.match(failed.stderr, /Search unavailable/);
  } finally {
    renameSync(offlineDirectory, directory);
  }
  await query.fill('quarterly');
  await matches([quarterly], 'Search did not recover when the store returned');

  const jsonSearch = (...args) => cli('search', ...args, '--format', 'json');
  assert.deepEqual(jsonSearch('quarterly'), [quarterly]);
  assert.deepEqual(jsonSearch('budget'), [quarterly]);
  const cliWithArchived = jsonSearch('budget', '--include-archived');
  assert.deepEqual(cliWithArchived.map(note => note.title), withArchived);
  assert.deepEqual(cliWithArchived.find(note => note.id === archived.id), archived);
  const defaultText = cliText('search', 'quarterly');
  assert.equal(defaultText, quarterly.title);
  const after = readFileSync(store);
  assert.deepEqual(after, before, 'Searching or opening a result changed the note store');
  const digest = bytes => createHash('sha256').update(bytes).digest('hex');
  return { phase: 'ui', screenshot: true, toolbarAndShortcutFocus: true, slashTypedInSearchboxAndEditor: true,
    titleMatches, bodyMatches, withArchived, openedResult: { title: quarterly.title, body: quarterly.body },
    emptyStatus: 'No matching notes', unavailableStatus: 'Search unavailable', unavailableHttp: 503,
    unavailableCliExit: unavailableExit, recentAfterClear: recentTitles, cliMatchesBrowser: true, cliMiss, defaultText,
    storeBeforeSha256: digest(before), storeAfterSha256: digest(after), resultsAria };
}
