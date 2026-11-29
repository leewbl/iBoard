import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const palette = {
  blue: ['#c3e0ff', '#1b3857'], orange: ['#f0d3bf', '#573117'], purple: ['#e3d5ff', '#3c2e57'],
  yellow: ['#f0dcbf', '#534018'], teal: ['#bfe3df', '#174641'], tan: ['#e5d9ce', '#3d3127'],
  pink: ['#ffcbe6', '#57233e'],
};

function chartStyle() {
  const marks = (error, warning, path, loop) => `
    .pele .breaks rect { fill: ${error[0]} !important; stroke: ${error[1]} !important; stroke-width: 2.5px; }
    .pele .breaks text { fill: ${error[1]} !important; }
    .pele .mayBreak rect { fill: ${warning[0]} !important; stroke: ${warning[1]} !important; stroke-width: 2.5px; }
    .pele .mayBreak text { fill: ${warning[1]} !important; }
    .pele .bugPath rect { stroke: ${path} !important; stroke-width: 2.5px; }
    .pele .repeats rect { stroke: ${loop} !important; stroke-width: 2.5px; stroke-dasharray: 6 3; }`;
  const groups = (index) => Object.entries(palette)
    .map(([key, values]) => `.pele .${key} rect { fill: ${values[index]}; }`).join('\n');
  return `<style>
    ${groups(0)}
    ${marks(['#ffecee', '#cd2834'], ['#fff3e6', '#a34c00'], '#1680f3', '#862bb5')}
    @media (prefers-color-scheme: dark) {
      .pele { --pele-bg: #1f1f1f; --pele-fg: #f5f5f5; --pele-muted: #acacac;
        --pele-line: #939393; --pele-surface: #121212; --pele-surface-alt: #2c2c2c; --pele-border: #4e4e4e; }
      ${groups(1)}
      ${marks(['#2e2021', '#ff6463'], ['#2e2619', '#ffa257'], '#66b0ff', '#c994ef')}
    }
  </style>`;
}

export async function renderChart(pele, diagram) {
  const meta = JSON.parse(readFileSync(join(pele, 'package.json'), 'utf8'));
  if (meta.version !== '1.9.0') throw new Error('requires Pele 1.9.0');
  const { render } = await import(pathToFileURL(join(pele, 'dist/pele.js')).href);
  const { svg } = render(diagram, {
    limit: 1_000_000, outputLimit: 8_000_000, maxEdges: 10_000,
  });
  return svg.replace(/<svg[^>]*>/, (tag) => tag + chartStyle());
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    process.stdout.write(await renderChart(process.argv[2], readFileSync(0, 'utf8')));
  } catch (error) {
    console.error(String(error.message || error).slice(0, 4000));
    process.exitCode = 1;
  }
}
