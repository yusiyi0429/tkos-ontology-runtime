import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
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
const registrations = world => world.calls.filter(call => call.path === '/register').length;
// After a disconnect or a login that kept nothing, account.json only remembers this device's client.
async function onlyClient(directory) {
  assert.deepEqual((await readdir(directory)).filter(file => file.startsWith('account')), ['account.json']);
  const saved = JSON.parse(await readFile(join(directory, 'account.json'), 'utf8'));
  assert.deepEqual(Object.keys(saved).sort(), ['client_id', 'device_id', 'format', 'issuer', 'namespace']);
  return saved;
}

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
  assert.equal(c.account.view().revocation, '本机交还的凭证已在 world 服务端吊销。');
  assert.ok(c.world.calls.some(call => call.path === '/revoke'));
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

test('disconnect stops first, revokes the token at world, then deletes the exact target and keeps only the client', async t => {
  const c = await component(t);
  await c.account.connect({ open: browser });
  await c.host.refresh();
  const { client_id, issued_at } = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  assert.ok(c.account.view().revocation.includes(client_id) && c.account.view().revocation.includes(issued_at));
  assert.match(c.account.view().revocation, /先请 world 在服务端吊销/);
  const order = [];
  const stop = c.host.stop.bind(c.host);
  c.host.stop = async () => { order.push('stop'); return stop(); };
  const remove = c.store.remove;
  c.store.remove = async binding => {
    order.push(c.world.valid().length ? 'remove before revocation' : 'remove'); return remove(binding);
  };
  await c.host.stop();
  const view = await c.account.disconnect();
  assert.deepEqual(order, ['stop', 'remove']);
  assert.equal(view.status, 'disconnected');
  assert.equal(view.removed, true);
  assert.equal(view.revocation, '本机交还的凭证已在 world 服务端吊销。');
  assert.equal(c.store.items.size, 0);
  assert.deepEqual(c.world.valid(), []);
  assert.equal((await onlyClient(c.directory)).client_id, client_id);
  assert.equal((await c.host.refresh()).status, 'not_connected');
});

test('when world does not confirm the revocation the local secret is still deleted and the credential is named', async t => {
  const world = await syntheticWorld(t, { revoke: 503 });
  const c = await component(t, { world });
  await c.account.connect({ open: browser });
  const { client_id, issued_at } = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  const view = await c.account.disconnect();
  assert.equal(view.status, 'disconnected');
  assert.equal(c.store.items.size, 0);
  assert.match(view.revocation, /^服务端吊销未确认，凭证到期前可能仍有效，可请管理员吊销/);
  assert.ok(view.revocation.includes(client_id) && view.revocation.includes(issued_at));
  assert.ok(view.revocation.includes(`world-local-capture/${c.host.settings.device_id}`) && view.revocation.includes('revoke-credential'));
  assert.equal(world.valid().length, 1);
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
    await onlyClient(item.directory);
    assert.equal((await item.host.refresh()).status, 'not_connected');
  }
});

test('a later login reuses the device client, replaces the stored token and leaves world one valid credential', async t => {
  const c = await component(t);
  await c.account.connect({ open: browser });
  const [[target, first]] = c.store.items;
  await c.account.connect({ open: browser });
  assert.equal(c.store.items.size, 1);
  const [[again, second]] = c.store.items;
  assert.equal(again, target);
  assert.notEqual(second, first);
  assert.deepEqual(c.world.valid(), [second]);
  assert.equal(registrations(c.world), 1);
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
  await onlyClient(c.directory);
  assert.deepEqual(c.world.valid(), []);
  assert.equal((await c.host.refresh()).status, 'not_connected');
});

test('cancel while the secret is being written removes what was written and revokes it at world', async t => {
  for (const [options, confirmed] of [[{}, true], [{ revoke: 503 }, false]]) {
    const world = await syntheticWorld(t, options);
    const c = await component(t, { world });
    const write = c.store.write;
    c.store.write = async (binding, value) => { await write(binding, value); c.account.cancel(); };
    const view = await c.account.connect({ open: browser });
    assert.equal(view.failure, 'cancelled');
    assert.equal(c.store.items.size, 0);
    assert.equal(world.valid().length, confirmed ? 0 : 1);
    if (confirmed) {
      assert.equal(view.orphan, null);
      assert.doesNotMatch(view.message, /管理员吊销/);
    } else assert.ok(view.message.includes(view.orphan.client_id) && /吊销未确认.*管理员吊销/.test(view.message));
  }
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

test('a credential issued but not kept is revoked, or named for an administrator when world does not confirm it', async t => {
  for (const [options, confirmed] of [[{}, true], [{ revoke: 503 }, false]]) {
    const world = await syntheticWorld(t, { access_level: 'owner', ...options });
    const c = await component(t, { world });
    const view = await c.account.connect({ open: browser });
    assert.equal(view.status, 'failed');
    assert.equal(c.store.items.size, 0);
    assert.equal(world.valid().length, confirmed ? 0 : 1);
    const client_id = world.calls.find(call => call.path === '/authorize').query.client_id;
    if (confirmed) assert.equal(view.orphan, null);
    else {
      assert.equal(view.orphan.client_id, client_id);
      assert.ok(view.message.includes(client_id) && /管理员吊销/.test(view.message));
      assert.ok(view.revocation.includes(client_id));
    }
  }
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

test('the registered client survives disconnect and restart, and is registered again once world forgets it', async t => {
  const first = await component(t);
  await first.account.connect({ open: browser });
  const { client_id } = JSON.parse(await readFile(join(first.directory, 'account.json'), 'utf8'));
  await first.account.disconnect();
  first.account.close();
  const again = await component(t, { world: first.world, store: first.store, directory: first.directory });
  assert.equal(again.account.view().status, 'disconnected');
  assert.equal((await again.account.connect({ open: browser })).status, 'connected');
  assert.equal(JSON.parse(await readFile(join(first.directory, 'account.json'), 'utf8')).client_id, client_id);
  assert.equal(registrations(first.world), 1);
  await again.account.disconnect();
  first.world.clients.clear();
  assert.equal((await again.account.connect({ open: browser })).status, 'connected');
  const renewed = JSON.parse(await readFile(join(first.directory, 'account.json'), 'utf8')).client_id;
  assert.notEqual(renewed, client_id);
  assert.equal(again.account.view().client_id, renewed);
  assert.equal(registrations(first.world), 2);
});

test('an unconfirmed revocation older than the credential lifetime is no longer listed', async t => {
  const world = await syntheticWorld(t, { revoke: 503 });
  const first = await component(t, { world });
  await first.account.connect({ open: browser });
  await first.account.disconnect();
  const file = join(first.directory, 'account.json');
  const saved = JSON.parse(await readFile(file, 'utf8'));
  saved.unrevoked = saved.unrevoked.map(entry => ({ ...entry, issued_at: new Date(Date.now() - 91 * 86400000).toISOString() }));
  await writeFile(file, JSON.stringify(saved));
  first.account.close();
  const again = await component(t, { world, store: first.store, directory: first.directory });
  assert.doesNotMatch(again.account.view().revocation ?? '', /未确认/);
  again.account.close();
});

test('unconfirmed revocations stay in account.json across restarts until world confirms them', async t => {
  const world = await syntheticWorld(t, { revoke: 503 });
  const first = await component(t, { world });
  await first.account.connect({ open: browser });
  const [token] = first.store.items.values();
  const { client_id, issued_at } = JSON.parse(await readFile(join(first.directory, 'account.json'), 'utf8'));
  await first.account.disconnect();
  const saved = JSON.parse(await readFile(join(first.directory, 'account.json'), 'utf8'));
  assert.deepEqual(saved.unrevoked, [{ client_id, issued_at, scope_id: world.person.scope_id, principal_id: world.person.principal_id }]);
  await noSecretOnDisk(first.directory, token);
  first.account.close();
  const again = await component(t, { world, store: first.store, directory: first.directory });
  assert.equal(again.account.view().status, 'disconnected');
  assert.match(again.account.view().revocation, /^服务端吊销未确认/);
  assert.ok(again.account.view().revocation.includes(client_id) && again.account.view().revocation.includes(issued_at));
  // The same person logs in again through the same client: world revokes the earlier credential, the entry goes.
  delete world.options.revoke;
  assert.equal((await again.account.connect({ open: browser })).status, 'connected');
  assert.doesNotMatch(again.account.view().revocation, /未确认/);
  assert.equal(JSON.parse(await readFile(join(first.directory, 'account.json'), 'utf8')).unrevoked, undefined);
  again.account.close();
  const third = await component(t, { world, store: first.store, directory: first.directory });
  assert.equal(third.account.view().status, 'connected');
  assert.doesNotMatch(third.account.view().revocation, /未确认/);
});

test('a revocation not confirmed during a login loss is retried after restart and dropped once confirmed', async t => {
  const world = await syntheticWorld(t, { revoke: 503 });
  const store = memoryStore();
  const c = await component(t, { world, store });
  await c.account.connect({ open: browser });
  const { client_id } = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  const remove = store.remove;
  store.remove = async () => { throw new Error('locked'); };
  world.respond(401);
  assert.equal((await c.host.refresh()).status, 'login_required');
  await until(() => /未能删除/.test(c.account.view().message));
  // The failure message can appear before the revocation metadata finishes persisting.
  await c.account.pending;
  let saved = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  assert.equal(saved.state, 'login_required');
  assert.deepEqual(saved.unrevoked.map(entry => entry.client_id), [client_id]);
  c.account.close();
  store.remove = remove;
  delete world.options.revoke;
  const again = await component(t, { world, store, directory: c.directory });
  await until(() => store.items.size === 0 && again.account.view().revocation === '本机交还的凭证已在 world 服务端吊销。');
  await again.account.pending;
  saved = JSON.parse(await readFile(join(c.directory, 'account.json'), 'utf8'));
  assert.equal(saved.unrevoked, undefined);
  assert.deepEqual(world.valid(), []);
});

test('a login world rejects is revoked before its local secret is deleted', async t => {
  const store = memoryStore();
  const c = await component(t, { store });
  await c.account.connect({ open: browser });
  const [token] = store.items.values();
  const remove = store.remove;
  const seen = [];
  store.remove = async binding => { seen.push(c.world.calls.some(call => call.path === '/revoke' && call.raw.includes(token))); return remove(binding); };
  c.world.respond(401);
  assert.equal((await c.host.refresh()).status, 'login_required');
  await until(() => store.items.size === 0);
  assert.deepEqual(seen, [true]);
});

test('disconnecting during a reconnect leaves nothing stored and nothing valid at world', async t => {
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
  assert.equal(second, first.client_id);
  const view = await c.account.disconnect();
  await reconnecting;
  assert.equal(view.status, 'disconnected');
  assert.equal(c.store.items.size, 0);
  assert.deepEqual(c.world.valid(), []);
  assert.equal(c.world.tokens.size, 2);
  assert.equal(view.revocation, '本机交还的凭证已在 world 服务端吊销。');
});
