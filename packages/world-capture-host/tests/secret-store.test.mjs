import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { test } from 'node:test';
import { promisify } from 'node:util';
import { osSecretStore, productionNames, secretTarget, testNames } from '../secret-store.mjs';

const binding = { issuer: 'https://world.example/', scope_id: randomUUID(), principal_id: randomUUID(),
  client_id: 'synthetic-client', device_id: randomUUID() };
const sha = value => createHash('sha256').update(value).digest('hex');
const native = ['darwin', 'win32'].includes(process.platform);

test('the exact OS target is derived from issuer, scope, principal, client and device only', () => {
  const parts = [sha('https://world.example'), binding.scope_id, binding.principal_id, sha('synthetic-client'), binding.device_id];
  assert.deepEqual(secretTarget(binding), { service: 'com.example.world.capture.oauth.v1', account: parts.join(':'),
    target: `example-org/WorldCapture/OAuth/v1/${parts.join('/')}` });
  assert.deepEqual(productionNames, { service: 'com.example.world.capture.oauth.v1', target: 'example-org/WorldCapture/OAuth/v1' });
  assert.notEqual(testNames.service, productionNames.service);
  assert.notEqual(testNames.target, productionNames.target);
  assert.throws(() => secretTarget({ ...binding, scope_id: 'local' }), TypeError);
  assert.throws(() => secretTarget({ ...binding, client_id: '' }), TypeError);
});

test('the actual OS store writes, replaces, reads and deletes only the exact test target', { skip: !native && 'Keychain and Credential Manager exist only on macOS and Windows.' }, async t => {
  const suffix = randomUUID();
  const names = { service: `${testNames.service}.${suffix}`, target: `${testNames.target}/${suffix}` };
  const store = osSecretStore(names);
  const other = { ...binding, client_id: 'another-synthetic-client' };
  t.after(async () => { await store.remove(binding).catch(() => {}); await store.remove(other).catch(() => {}); });
  assert.equal(await store.available(), true);
  assert.equal(await store.read(binding), null);
  await store.write(binding, 'SYNTHETIC_STORE_VALUE_ONE');
  assert.equal(await store.read(binding), 'SYNTHETIC_STORE_VALUE_ONE');
  await store.write(binding, 'SYNTHETIC_STORE_VALUE_TWO');
  assert.equal(await store.read(binding), 'SYNTHETIC_STORE_VALUE_TWO');
  assert.equal(await store.read(other), null);
  await store.write(other, 'SYNTHETIC_STORE_VALUE_OTHER');
  const target = secretTarget(binding, names);
  if (process.platform === 'darwin') {
    // Attributes only: without -g or -w the security tool does not decrypt or print the stored value.
    const { stdout } = await promisify(execFile)('/usr/bin/security', ['find-generic-password', '-s', target.service, '-a', target.account]);
    assert.match(stdout, /login\.keychain/);
    assert.match(stdout, /class: "genp"/);
    assert.ok(stdout.includes(`"svce"<blob>="${target.service}"`) && stdout.includes(`"acct"<blob>="${target.account}"`));
    assert.equal(stdout.includes('SYNTHETIC_STORE_VALUE'), false);
  }
  // On Windows a successful read already proves CRED_TYPE_GENERIC with CRED_PERSIST_LOCAL_MACHINE: read rejects others.
  assert.equal(await store.remove(binding), true);
  assert.equal(await store.read(binding), null);
  assert.equal(await store.read(other), 'SYNTHETIC_STORE_VALUE_OTHER');
  assert.equal(await store.remove(binding), false);
  if (process.platform === 'darwin') {
    await assert.rejects(promisify(execFile)('/usr/bin/security', ['find-generic-password', '-s', target.service, '-a', target.account]));
  }
});

test('the store probe proves it can write, read and delete without touching any login target', { skip: !native && 'OS store only on macOS and Windows.' }, async () => {
  const suffix = randomUUID();
  const names = { service: `${testNames.service}.${suffix}`, target: `${testNames.target}/${suffix}` };
  const store = osSecretStore(names);
  assert.equal(await store.probe(), true);
  assert.equal(await store.read(binding), null);
  if (process.platform === 'darwin') {
    await assert.rejects(promisify(execFile)('/usr/bin/security', ['find-generic-password', '-s', `${names.service}.probe`]));
  }
});
