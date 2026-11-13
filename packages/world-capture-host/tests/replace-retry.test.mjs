import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { createRequire, syncBuiltinESMExports } from 'node:module';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { WorldAccount } from '../account.mjs';
import { AutoRounds } from '../auto-rounds.mjs';
import { fixture } from './fixture.mjs';

// On Windows, replacing a file another handle has open (an antivirus or indexer scan, a reader) fails for a moment with
// EPERM. Every private file this component replaces must ride that out instead of failing the save.
function refuseRename(t, target, times) {
  const fs = createRequire(import.meta.url)('node:fs/promises');
  const real = fs.rename;
  let refused = 0;
  fs.rename = async (from, to) => {
    if (to === target && refused < times) {
      refused += 1;
      throw Object.assign(new Error(`EPERM: operation not permitted, rename '${from}' -> '${to}'`), { code: 'EPERM', syscall: 'rename' });
    }
    return real(from, to);
  };
  syncBuiltinESMExports();
  t.after(() => { fs.rename = real; syncBuiltinESMExports(); });
  return () => refused;
}

async function privateDirectory(t) {
  const root = await mkdtemp(join(tmpdir(), 'world-replace-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  return root;
}

test('the settings file is saved even when replacing it is briefly refused with EPERM', async t => {
  const f = await fixture(t, { semantic: false });
  const file = join(f.directory, 'settings.json');
  const refused = refuseRename(t, file, 2);
  f.host.settings = { ...f.host.settings, capture_enabled: false };
  await f.host.save();
  assert.equal(refused(), 2);
  assert.equal(JSON.parse(await readFile(file, 'utf8')).capture_enabled, false);
});

test('the account metadata is saved even when replacing it is briefly refused with EPERM', async t => {
  const directory = await privateDirectory(t);
  const account = await WorldAccount.open({ directory, origin: 'http://127.0.0.1:9', device_id: 'device:replace', namespace: 'test',
    store: { available: async () => true, probe: async () => true, write: async () => {}, read: async () => null, remove: async () => {} } });
  t.after(() => account.close());
  const file = join(directory, 'account.json');
  const refused = refuseRename(t, file, 2);
  await account.save({ format: 'synthetic', device_id: 'device:replace' });
  assert.equal(refused(), 2);
  assert.equal(JSON.parse(await readFile(file, 'utf8')).format, 'synthetic');
});

test('the background round record is saved even when replacing it is briefly refused with EPERM', async t => {
  const directory = await privateDirectory(t);
  const rounds = await AutoRounds.open(directory);
  const refused = refuseRename(t, join(directory, 'auto-rounds.json'), 2);
  rounds.lastClaimAt = '2026-11-13T00:00:00.000Z';
  await rounds.save();
  assert.equal(refused(), 2);
  assert.equal(JSON.parse(await readFile(join(directory, 'auto-rounds.json'), 'utf8')).last_claim_at, '2026-11-13T00:00:00.000Z');
});
