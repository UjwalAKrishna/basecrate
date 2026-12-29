// Run a real basecrate session against examples/fake_api.py and write website/demo-data.json from its output.
import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { cp, mkdtemp, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { runCommand, writeDemoData } from './capture-helpers.mjs';

const REPO = fileURLToPath(new URL('../../', import.meta.url));
const API = 'http://127.0.0.1:19040';
const ARCHIVE = 'backup/appStudio00000001';
const PULL = `basecrate pull --all --api-url ${API}`;

function findPython() {
  const candidates = [
    process.env.PYTHON,
    path.join(REPO, '.venv', 'Scripts', 'python.exe'),
    path.join(REPO, '.venv', 'bin', 'python'),
  ];
  const python = candidates.find((file) => file && existsSync(file));
  if (!python) throw new Error('No .venv found. Create it as in CONTRIBUTING.md, or set PYTHON to an interpreter path.');
  return python;
}

async function startApi(python) {
  const child = spawn(python, [path.join(REPO, 'examples', 'fake_api.py')], { stdio: ['ignore', 'pipe', 'inherit'] });
  await new Promise((resolve, reject) => {
    child.stdout.once('data', resolve);
    child.once('error', reject);
    child.once('exit', (code) => reject(new Error(`examples/fake_api.py stopped with exit code ${code}`)));
  });
  return child;
}

async function session() {
  const python = findPython();
  const cwd = await mkdtemp(path.join(os.tmpdir(), 'basecrate-demo-'));
  const api = await startApi(python);
  const basecrate = async (expected, ...args) => {
    const env = { AIRTABLE_TOKEN: 'demo' };
    const result = await runCommand(python, ['-m', 'basecrate', ...args], { cwd, env });
    if (result.code !== expected) {
      throw new Error(`basecrate ${args.join(' ')}: expected exit code ${expected}, got ${result.code}\n${result.output}`);
    }
    return result.output.replaceAll('\r\n', '\n').replaceAll('\\', '/');
  };
  try {
    const first = await basecrate(0, 'pull', '--all', '--api-url', API);
    await fetch(`${API}/_edit`, { method: 'POST' });
    const second = await basecrate(0, 'pull', '--all', '--api-url', API);
    const diff = await basecrate(1, 'diff', ARCHIVE);
    if (process.argv[2]) await cp(path.join(cwd, 'backup'), process.argv[2], { recursive: true });
    return { first, second, diff };
  } finally {
    const stopped = new Promise((resolve) => api.once('exit', resolve));
    api.kill();
    await stopped;
    await rm(cwd, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
  }
}

const output = await session();
// The social card has room for about eight lines.
const ogText = output.diff.slice(output.diff.indexOf('Projects\n'), output.diff.indexOf('\n1 schema'));

await writeDemoData(path.join(REPO, 'website', 'demo-data.json'), {
  product: 'basecrate',
  tagline: 'Whole Airtable bases, archived to SQLite and files. Unofficial.',
  install: 'uvx basecrate pull --all',
  url: 'https://basecrate.pages.dev',
  accent: '#ff8a70',
  timing: { titleMs: 3000, closingMs: 4500 },
  og: { command: `basecrate diff ${ARCHIVE}`, text: ogText },
  scenes: [
    {
      title: 'Archive',
      caption: 'Schema, records, links and attachment files. This session uses the sample API in the repository.',
      hold: 8000,
      steps: [
        { type: 'command', text: PULL },
        { type: 'output', text: output.first },
      ],
    },
    {
      title: 'Update',
      caption: 'After some edits in the base, the next pull writes only what changed and fetches one new file.',
      hold: 7000,
      steps: [
        { type: 'command', text: PULL },
        { type: 'output', text: output.second },
      ],
    },
    {
      title: 'Diff',
      caption: 'See what the last pull changed: fields, records and values.',
      hold: 11000,
      steps: [
        { type: 'command', text: `basecrate diff ${ARCHIVE}` },
        { type: 'output', text: output.diff },
      ],
    },
  ],
});
for (const text of Object.values(output)) process.stdout.write(text);
