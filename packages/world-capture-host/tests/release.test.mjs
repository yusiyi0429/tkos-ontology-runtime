import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtemp, mkdir, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';

const env = { ...process.env, WORLD_CAPTURE_ORIGIN: 'https://world.example.invalid',
  WORLD_CAPTURE_UPDATE_FEED: 'https://updates.example.invalid/world',
  WORLD_MAC_SIGN_IDENTITY: 'Synthetic Developer ID', WORLD_MAC_NOTARY_PROFILE: 'synthetic-keychain-profile',
  WORLD_WINDOWS_CERT_SHA1: 'a'.repeat(40), WORLD_WINDOWS_TIMESTAMP_URL: 'https://timestamp.example.invalid' };

test('a release build writes public configuration only into staging and requires explicit signing references', async t => {
  const directory = await mkdtemp(join(tmpdir(), 'world-release-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  await mkdir(join(directory, 'app'));
  const original = await readFile('app/release.json', 'utf8');
  execFileSync(process.execPath, ['-e', `const config = require('./release.config.cjs');
    config.hooks.packageAfterCopy(null, process.env.WORLD_TEST_STAGE, null, process.platform).catch(() => process.exit(1));`],
  { env: { ...env, WORLD_TEST_STAGE: directory }, stdio: 'pipe' });
  assert.deepEqual(JSON.parse(await readFile(join(directory, 'app/release.json'), 'utf8')),
    { world_origin: 'https://world.example.invalid', update_feed: env.WORLD_CAPTURE_UPDATE_FEED });
  assert.equal(await readFile('app/release.json', 'utf8'), original);
  const identity = process.platform === 'darwin' ? 'WORLD_MAC_SIGN_IDENTITY' : 'WORLD_WINDOWS_CERT_SHA1';
  for (const change of [{ [identity]: '' }, { WORLD_CAPTURE_UPDATE_FEED: 'http://updates.example.invalid' },
    { WORLD_CAPTURE_UPDATE_FEED: 'https://user:private@updates.example.invalid' }]) {
    assert.throws(() => execFileSync(process.execPath, ['-e', "require('./release.config.cjs')"],
      { env: { ...env, ...change }, stdio: 'pipe' }));
  }
});
