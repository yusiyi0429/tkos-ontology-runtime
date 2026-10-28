import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { cp, mkdir, mkdtemp, readFile, rm, access } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { after } from 'node:test';

// Run only in the disposable native CI runner, never against a member's installation.
if (process.env.CI !== 'true' && process.env.CAPTURE_ISOLATED_INSTALL !== 'true') throw new Error('Use an explicitly isolated installation environment.');
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const output = resolve(root, '../../artifacts/world-capture-host');
if (process.platform === 'darwin') {
  const temporary = await mkdtemp(join(tmpdir(), 'world-installed-'));
  after(() => rm(temporary, { recursive: true, force: true }));
  // The DMG is independently verified by the build; copy into a temporary Applications directory.
  const target = join(temporary, 'Applications/World Capture.app');
  await mkdir(dirname(target), { recursive: true });
  await cp(join(output, `World Capture-darwin-${process.arch}/World Capture.app`), target, { recursive: true, verbatimSymlinks: true });
  process.env.CAPTURE_TEST_APP = join(target, 'Contents/MacOS/WorldCapture');
} else if (process.platform === 'win32') {
  const { version } = JSON.parse(await readFile(join(root, 'package.json'), 'utf8'));
  const setup = join(output, `make/squirrel.windows/${process.arch}/WorldCaptureSetup.exe`);
  await new Promise((done, reject) => {
    const child = spawn(setup, ['--silent'], { stdio: 'ignore' });
    child.once('error', reject);
    child.once('exit', code => code === 0 ? done() : reject(new Error('The isolated Windows installer did not complete.')));
  });
  const executable = join(process.env.LOCALAPPDATA, `WorldCapture/app-${version}/WorldCapture.exe`);
  const deadline = Date.now() + 30000;
  while (true) {
    try { await access(executable); break; }
    catch { assert.ok(Date.now() < deadline, 'The Windows installer did not produce its executable.'); }
    await new Promise(done => setTimeout(done, 100));
  }
  process.env.CAPTURE_TEST_APP = executable;
} else throw new Error('Use the actual Mac or Windows runner.');
await import('./desktop.test.mjs');
