// Screenshot the browsable page of an archive made by `node capture.mjs <folder>`.
import { mkdtemp, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { loadPlaywright } from './lib.mjs';

const { chromium } = loadPlaywright();
const folder = await mkdtemp(path.join(os.tmpdir(), 'basecrate-page-'));
try {
  const capture = fileURLToPath(new URL('./capture.mjs', import.meta.url));
  const done = spawnSync(process.execPath, [capture, folder], { stdio: 'inherit' });
  if (done.status !== 0) throw new Error('capture.mjs failed');
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1200, height: 640 }, colorScheme: 'dark' });
  await page.goto(`${pathToFileURL(path.join(folder, 'appStudio00000001', 'index.html')).href}#tblProjects000002`);
  await page.waitForSelector('tbody tr');
  await page.click('.open');
  await page.waitForFunction(() => [...document.images].every((image) => image.complete));
  await page.screenshot({ path: fileURLToPath(new URL('../../assets/page.png', import.meta.url)) });
  await browser.close();
} finally {
  await rm(folder, { recursive: true, force: true });
}
