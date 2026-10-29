import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdtemp, readFile, readdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { WorldAccount } from '../account.mjs';
import { runtimeConnection } from '../connection.mjs';
import { CaptureHost } from '../host.mjs';
import { osSecretStore, secretTarget, testNames } from '../secret-store.mjs';
import { until } from './fixture.mjs';
import { browser, syntheticWorld } from './oauth-server.mjs';

function memoryStore() {
  const items = new Map();
  return { items, available: async () => true, probe: async () => true,
    write: async (binding, value) => { items.set(secretTarget(binding, testNames).account, value); },
    read: async binding => items.get(secretTarget(binding, testNames).account) ?? null,
    remove: async binding => items.delete(secretTarget(binding, testNames).account) };
}

async function component(t, { world, store = memoryStore(), directory } = {}) {
  world ??= await syntheticWorld(t);
  if (!directory) {
    const root = await mkdtemp(join(tmpdir(), 'world-account-'));
    t.after(() => rm(root, { recursive: true, force: true }));
    directory = join(root, 'private');
  }
  const expired = [];
  let account;
  const connection = runtimeConnection({ origin: world.origin, credential: () => account.credential(),
    onLoginRequired: () => account.loginRequired() });
  const host = await CaptureHost.open({ directory, version: '0.1.0', connection });
  account = await WorldAccount.open({ directory, origin: world.origin, device_id: host.settings.device_id, store,
    namespace: 'test', onExpired: () => expired.push(Date.now()) });
  t.after(async () => { account.close(); await host.stop(); });
  return { world, store, directory, host, account, expired };
}

async function noSecretOnDisk(directory, token) {
  for (const file of await readdir(directory)) assert.equal((await readFile(join(directory, file), 'utf8')).includes(token), false, file);
}
const bearerCalls = world => world.calls.filter(call => call.bearer).length;

test('before any login the component reports not connected and sends no credential', async t => {
  const c = await component(t);
  assert.equal(c.account.view().status, 'disconnected');
  assert.equal((await c.host.refresh()).status, 'not_connected');
  assert.equal(bearerCalls(c.world), 0);
});

test('a login stores only the exact OS target; metadata, settings and views never carry the token', async t => {
  const c = await component(t);
  const view = await c.account.connect({ open: browser });
  assert.equal(view.status, 'connected');
  const [token] = c.world.tokens.keys();
  const metadata = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  assert.deepEqual(Object.keys(metadata).sort(), ['access_level', 'client_id', 'device_id', 'expires_at', 'format', 'issued_at', 'issuer',
    'namespace', 'principal_id', 'scope_id'].sort());
  assert.deepEqual([...c.store.items.keys()], [secretTarget({ ...metadata }, testNames).account]);
  assert.equal([...c.store.items.values()][0], token);
  const hostView = await c.host.refresh();
  assert.equal(hostView.status, 'source_required');
  assert.equal(hostView.person.principal_id, c.world.person.principal_id);
  assert.equal(JSON.stringify({ hostView, account: c.account.view() }).includes(token), false);
  await noSecretOnDisk(c.directory, token);
  assert.equal(c.account.view().issued_to, `world-local-capture/${c.host.settings.device_id}`);
});

test('a restarted component reads its own credential back from the store', async t => {
  const first = await component(t);
  await first.account.connect({ open: browser });
  first.account.close();
  const again = await component(t, { world: first.world, store: first.store, directory: first.directory });
  assert.equal(again.account.view().status, 'connected');
  assert.equal((await again.host.refresh()).status, 'source_required');
});

test('a 401 pauses at once, deletes the local secret and never replays it even after the server recovers', async t => {
  const c = await component(t);
  await c.account.connect({ open: browser });
  c.world.respond(401);
  assert.equal((await c.host.refresh()).status, 'login_required');
  await until(() => c.store.items.size === 0);
  assert.equal(c.account.view().status, 'login_required');
  assert.match(c.account.view().message, /已删除/);
  c.world.respond(200);
  const before = bearerCalls(c.world);
  assert.equal((await c.host.refresh()).status, 'login_required');
  await assert.rejects(c.account.credential(), /login_required/);
  assert.equal(bearerCalls(c.world), before);
});

test('expiry pauses before any further request and asks for a new login', async t => {
  const world = await syntheticWorld(t, { lifetime: 1500 });
  const c = await component(t, { world });
  await c.account.connect({ open: browser });
  assert.equal((await c.host.refresh()).status, 'source_required');
  await new Promise(resolve => setTimeout(resolve, 1700));
  assert.equal(c.expired.length, 1);
  await until(() => c.store.items.size === 0);
  assert.equal(c.account.view().status, 'login_required');
  const before = bearerCalls(world);
  assert.equal((await c.host.refresh()).status, 'login_required');
  assert.equal(bearerCalls(world), before);
  assert.equal(c.store.items.size, 0);
});

test('403 and an unknown authorization service pause capture but keep the component login', async t => {
  const c = await component(t);
  await c.account.connect({ open: browser });
  c.world.respond(403);
  assert.equal((await c.host.refresh()).status, 'permission_denied');
  c.world.respond(503);
  assert.equal((await c.host.refresh()).status, 'connection_unavailable');
  assert.equal(c.account.view().status, 'connected');
  assert.equal(c.store.items.size, 1);
  c.world.respond(200);
  assert.equal((await c.host.refresh()).status, 'source_required');
});

test('disconnect stops first, deletes the exact target and explains that the server credential is not revoked', async t => {
  const c = await component(t);
  await c.account.connect({ open: browser });
  await c.host.refresh();
  const { client_id, issued_at } = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  assert.ok(c.account.view().revocation.includes(client_id));
  const order = [];
  const stop = c.host.stop.bind(c.host);
  c.host.stop = async () => { order.push('stop'); return stop(); };
  const remove = c.store.remove;
  c.store.remove = async binding => { order.push('remove'); return remove(binding); };
  await c.host.stop();
  const view = await c.account.disconnect();
  assert.deepEqual(order, ['stop', 'remove']);
  assert.equal(view.status, 'disconnected');
  assert.equal(view.removed, true);
  assert.match(view.revocation, /不等于.*吊销/);
  assert.ok(view.revocation.includes(`world-local-capture/${c.host.settings.device_id}`));
  assert.ok(view.revocation.includes(client_id) && view.revocation.includes(issued_at));
  assert.equal(c.store.items.size, 0);
  assert.deepEqual((await readdir(c.directory)).filter(file => file.startsWith('account')), []);
  assert.equal((await c.host.refresh()).status, 'not_connected');
});

test('a cancelled login or an unwritable store enables nothing', async t => {
  const c = await component(t);
  const pending = c.account.connect({ open: async () => { assert.equal(c.account.view().status, 'connecting'); c.account.cancel(); } });
  assert.equal((await pending).status, 'failed');
  assert.equal(c.account.view().failure, 'cancelled');
  const broken = memoryStore();
  broken.write = async () => { throw new Error('locked'); };
  const d = await component(t, { store: broken });
  assert.equal((await d.account.connect({ open: browser })).failure, 'store_unavailable');
  for (const item of [c, d]) {
    assert.deepEqual((await readdir(item.directory)).filter(file => file.startsWith('account')), []);
    assert.equal((await item.host.refresh()).status, 'not_connected');
  }
});

test('a later login replaces the previous exact target instead of leaving it behind', async t => {
  const c = await component(t);
  await c.account.connect({ open: browser });
  const [first] = c.store.items.keys();
  await c.account.connect({ open: browser });
  assert.equal(c.store.items.size, 1);
  assert.notEqual([...c.store.items.keys()][0], first);
});

test('the actual OS store holds the login and loses it on disconnect', { skip: !['darwin', 'win32'].includes(process.platform) && 'OS store only on macOS and Windows.' }, async t => {
  const suffix = randomUUID();
  const store = osSecretStore({ service: `${testNames.service}.${suffix}`, target: `${testNames.target}/${suffix}` });
  const c = await component(t, { store });
  t.after(() => c.account.disconnect().catch(() => {}));
  await c.account.connect({ open: browser });
  const metadata = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  const [token] = c.world.tokens.keys();
  assert.equal(await store.read(metadata), token);
  assert.equal((await c.host.refresh()).status, 'source_required');
  await c.host.stop();
  await c.account.disconnect();
  assert.equal(await store.read(metadata), null);
});

test('whoami answers this version does not understand pause capture without deleting the login', async t => {
  const world = await syntheticWorld(t);
  const c = await component(t, { world });
  await c.account.connect({ open: browser });
  world.options.access_level = 'owner';
  assert.equal((await c.host.refresh()).status, 'connection_unavailable');
  assert.equal(c.account.view().status, 'connected');
  assert.equal(c.store.items.size, 1);
});

test('disconnect during a login waits for it and leaves nothing stored', async t => {
  const c = await component(t);
  const write = c.store.write;
  let entered;
  const writing = new Promise(resolve => { entered = resolve; });
  c.store.write = async (binding, value) => { entered(); await new Promise(resolve => setTimeout(resolve, 200)); return write(binding, value); };
  const connecting = c.account.connect({ open: browser });
  await writing;
  const view = await c.account.disconnect();
  await connecting;
  assert.equal(view.status, 'disconnected');
  assert.equal(c.account.view().status, 'disconnected');
  assert.equal(c.store.items.size, 0);
  assert.deepEqual((await readdir(c.directory)).filter(file => file.startsWith('account')), []);
  assert.equal((await c.host.refresh()).status, 'not_connected');
});

test('cancel while the secret is being written removes what was written', async t => {
  const c = await component(t);
  const write = c.store.write;
  c.store.write = async (binding, value) => { await write(binding, value); c.account.cancel(); };
  const view = await c.account.connect({ open: browser });
  assert.equal(view.failure, 'cancelled');
  assert.equal(c.store.items.size, 0);
  assert.ok(view.message.includes(view.orphan.client_id) && /管理员吊销/.test(view.message));
});

test('an unusable OS store is found before world issues any credential', async t => {
  const store = memoryStore();
  store.probe = async () => { throw new Error('locked'); };
  const c = await component(t, { store });
  const view = await c.account.connect({ open: browser });
  assert.equal(view.failure, 'store_unavailable');
  assert.equal(c.world.calls.some(call => call.path === '/register'), false);
  assert.equal(c.world.tokens.size, 0);
});

test('a credential issued but not kept is named for administrator revocation', async t => {
  const world = await syntheticWorld(t, { access_level: 'owner' });
  const c = await component(t, { world });
  const view = await c.account.connect({ open: browser });
  assert.equal(view.status, 'failed');
  const client_id = world.calls.find(call => call.path === '/authorize').query.client_id;
  assert.equal(view.orphan.client_id, client_id);
  assert.ok(view.message.includes(client_id) && /管理员吊销/.test(view.message));
  assert.equal(c.store.items.size, 0);
});

test('a login loss whose local deletion fails says so and is still a login loss after restart', async t => {
  const store = memoryStore();
  const c = await component(t, { store });
  await c.account.connect({ open: browser });
  const remove = store.remove;
  store.remove = async () => { throw new Error('locked'); };
  c.world.respond(401);
  assert.equal((await c.host.refresh()).status, 'login_required');
  await until(() => /未能删除/.test(c.account.view().message));
  assert.doesNotMatch(c.account.view().message, /已删除/);
  assert.equal(store.items.size, 1);
  const saved = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  assert.equal(saved.state, 'login_required');
  assert.equal(JSON.stringify(saved).includes([...store.items.values()][0]), false);
  c.account.close();
  store.remove = remove;
  c.world.respond(200);
  const again = await component(t, { world: c.world, store, directory: c.directory });
  assert.equal(again.account.view().status, 'login_required');
  await until(() => store.items.size === 0);
  assert.equal((await again.host.refresh()).status, 'login_required');
});

test('reconnecting names the replaced credential that stays valid until an administrator revokes it', async t => {
  const c = await component(t);
  await c.account.connect({ open: browser });
  const first = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  await c.account.connect({ open: browser });
  assert.ok(c.account.view().revocation.includes(first.client_id));
  assert.match(c.account.view().revocation, /到期前仍然有效/);
});

test('disconnecting during a reconnect names both the stored and the discarded credential', async t => {
  const c = await component(t);
  await c.account.connect({ open: browser });
  const first = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  const write = c.store.write;
  let entered;
  const writing = new Promise(resolve => { entered = resolve; });
  c.store.write = async (binding, value) => { entered(); await new Promise(resolve => setTimeout(resolve, 200)); return write(binding, value); };
  const reconnecting = c.account.connect({ open: browser });
  await writing;
  const second = c.world.calls.filter(call => call.path === '/authorize').at(-1).query.client_id;
  assert.notEqual(second, first.client_id);
  const view = await c.account.disconnect();
  await reconnecting;
  assert.equal(view.status, 'disconnected');
  assert.equal(c.store.items.size, 0);
  assert.ok(view.revocation.includes(first.client_id), 'the stored credential');
  assert.ok(view.revocation.includes(second), 'the credential issued to the cancelled login');
});
