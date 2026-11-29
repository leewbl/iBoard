import { renderChart } from './render-chart.mjs';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { copyFileSync, existsSync, lstatSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const tools = '/opt/iboard-statechart';
const jar = join(tools, 'tla2tools.jar');
const java = join(tools, 'jre/bin/java');
const tlcSha256 = '936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88';
const [renderMode, ...args] = process.argv.slice(2);

const temporary = mkdtempSync(join(tmpdir(), 'iboard-statechart-'));
try {
  const hash = createHash('sha256').update(readFileSync(jar)).digest('hex');
  if (hash !== tlcSha256) throw new Error('TLC JAR must match the pinned 1.7.4 checksum');
  const version = spawnSync(java, ['-version'], { encoding: 'utf8', timeout: 10_000 });
  if (version.status !== 0 || !version.stderr) throw new Error('cannot run the prepared Java runtime');
  const output = join(temporary, 'output');
  const run = spawnSync(process.execPath, [
    '--disable-warning=ExperimentalWarning', '/workspace/engine/statechart.ts',
    ...args, '--out', output,
  ], { env: { ...process.env, TLA2TOOLS: jar, JAVA: java }, stdio: ['ignore', 'ignore', 'inherit'] });
  if (run.status !== 0 && run.status !== 1) {
    throw new Error(`statechart did not complete (exit ${run.status ?? run.signal ?? 'unknown'})`);
  }
  for (const name of readdirSync(output)) {
    const file = join(output, name);
    if (!lstatSync(file).isFile()) throw new Error(`statechart produced a nonregular file: ${name}`);
    copyFileSync(file, join('/artifacts', name));
  }
  const chart = join(output, 'chart.mmd');
  let renderer = existsSync(chart) ? 'skipped' : 'no-chart';
  if (renderMode === 'svg' && existsSync(chart)) {
    try {
      const svg = await renderChart(join(tools, 'pele'), readFileSync(chart, 'utf8'));
      writeFileSync('/artifacts/chart.svg', svg, { flag: 'wx' });
      renderer = 'Pele 1.9.0';
    } catch (error) {
      renderer = 'failed';
      writeFileSync('/artifacts/render-error.txt', String(error.message || error).slice(0, 4000) + '\n');
    }
  }
  writeFileSync('/artifacts/runtime.json', JSON.stringify({
    node: process.version, java: version.stderr.trim(), tlc: '1.7.4', tlc_sha256: hash,
    verdict: run.status, renderer,
  }, null, 2) + '\n', { flag: 'wx' });
  process.exitCode = run.status;
} catch (error) {
  console.error(String(error.message || error));
  process.exitCode = 2;
} finally {
  rmSync(temporary, { recursive: true, force: true });
}
