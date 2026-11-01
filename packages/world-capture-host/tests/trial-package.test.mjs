import assert from 'node:assert/strict';
import { extractFile } from '@electron/asar';
import { readFile, readdir } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { test } from 'node:test';

test('the actual internal make output contains the selected world and manual update mode', async () => {
  const output = resolve('../../artifacts/world-capture-internal');
  const bundle = join(output, `World Capture-${process.platform}-${process.arch}`);
  const resources = process.platform === 'darwin' ? join(bundle, 'World Capture.app/Contents/Resources') : join(bundle, 'resources');
  assert.deepEqual(JSON.parse(extractFile(join(resources, 'app.asar'), 'app/release.json').toString()),
    { world_origin: new URL(process.env.WORLD_CAPTURE_ORIGIN).origin, update_feed: null, internal_trial: true });
  assert.equal(extractFile(join(resources, 'app.asar'), join('node_modules', '@tkos', 'world-capture', 'index.mjs'))
    .equals(await readFile(resolve('../world-capture/index.mjs'))), true, 'The bundle must include the current local capture dependency.');
  const files = await readdir(join(output, 'make'), { recursive: true });
  assert.ok(files.some(file => file.endsWith('.zip')));
  if (process.platform === 'darwin') assert.ok(files.some(file => file.endsWith('.dmg')));
  assert.equal(files.some(file => file.endsWith('Setup.exe') || file.endsWith('.nupkg')), false);
});
