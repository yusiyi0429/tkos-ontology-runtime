import assert from 'node:assert/strict';
import { listPackage } from '@electron/asar';
import { cp, mkdtemp, readdir, realpath, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, resolve, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { after } from 'node:test';
import { resources } from './release-override.mjs';

const output = resolve(dirname(fileURLToPath(import.meta.url)), '../../../artifacts/world-capture-host');
const bundle = join(output, `World Capture-${process.platform}-${process.arch}`);
// The desktop test rewrites release.json of the app it runs, so it runs a disposable copy, never the artifact. The
// native realpath gives the long-form temp path; Windows runners set TEMP to an 8.3 short path that the page URL check
// does not match.
const temporary = await mkdtemp(join(await realpath(tmpdir()), 'world-packaged-'));
after(() => rm(temporary, { recursive: true, force: true }));
await cp(bundle, join(temporary, 'bundle'), { recursive: true, verbatimSymlinks: true });
const executable = process.platform === 'darwin'
  ? join(temporary, 'bundle/World Capture.app/Contents/MacOS/WorldCapture') : join(temporary, 'bundle/WorldCapture.exe');
const files = [...listPackage(join(resources(executable), 'app.asar'), { isPack: false }),
  ...(await readdir(join(resources(executable), 'app.asar.unpacked'), { recursive: true }).catch(() => []))].map(String);
// Only the binding this platform loads ships; Windows uses its own credential bridge instead of the keyring binary.
assert.equal(files.some(file => /keyring-win32/.test(file)), false);
if (process.platform === 'darwin') assert.ok(files.some(file => /keyring-darwin-.*\.node$/.test(file)));
process.env.CAPTURE_TEST_APP = executable;
await import('./desktop.test.mjs');
