import assert from 'node:assert/strict';
import { createHash, randomUUID } from 'node:crypto';
import { getEventListeners } from 'node:events';
import { request } from 'node:http';
import { test } from 'node:test';
import { REDIRECT_URI, revokeToken, signIn } from '../auth.mjs';
import { browser, syntheticWorld } from './oauth-server.mjs';

const device_id = randomUUID();
const registered = world => JSON.parse(world.calls.find(call => call.path === '/register').raw);
// The loopback address of the pending login, as the authorization request names it.
const callback = world => world.calls.find(call => call.path === '/authorize').query.redirect_uri;
const status = async (world, token) => (await fetch(`${world.origin}/v1/whoami`, { headers: { Authorization: `Bearer ${token}` } })).status;
const closed = async redirect => assert.rejects(fetch(redirect, { signal: AbortSignal.timeout(2000) }), 'The callback port must be closed.');
const failure = code => error => { assert.equal(error.code, code); return true; };
// A request to the loopback callback with a chosen method, Host header, path and query.
const send = (redirect, { method = 'GET', host, path = '/oauth/callback', query = '' } = {}) => new Promise((resolve, reject) => {
  const target = new URL(redirect);
  const call = request({ host: '127.0.0.1', port: target.port, method, path: path + query,
    headers: { Host: host ?? target.host } }, response => {
    let body = '';
    response.setEncoding('utf8');
    response.on('data', chunk => { body += chunk; });
    response.on('end', () => resolve({ status: response.statusCode, body }));
  });
  call.on('error', reject);
  call.end();
});

test('the component registers its own public client, completes S256 PKCE on a loopback callback and fixes the person', async t => {
  const world = await syntheticWorld(t);
  const opened = [];
  const clients = [];
  const result = await signIn({ origin: world.origin, device_id, onClient: async id => { clients.push(id); },
    open: async url => { opened.push(url); await browser(url); } });
  const registration = registered(world);
  assert.equal(registration.client_name, `world-local-capture/${device_id}`);
  assert.equal(registration.token_endpoint_auth_method, 'none');
  assert.deepEqual(registration.grant_types, ['authorization_code']);
  // One port-free loopback redirect for the device; each authorization names its ephemeral port.
  assert.deepEqual(registration.redirect_uris, [REDIRECT_URI]);
  assert.equal(REDIRECT_URI, 'http://127.0.0.1/oauth/callback');
  assert.deepEqual(clients, [result.client_id]);
  assert.equal(result.client_id, world.calls.find(call => call.path === '/authorize').query.client_id);
  const authorize = world.calls.find(call => call.path === '/authorize').query;
  assert.equal(opened.length, 1);
  assert.equal(opened[0], new URL(`/authorize?${new URLSearchParams(authorize)}`, world.origin).href);
  assert.equal(authorize.code_challenge_method, 'S256');
  assert.equal(authorize.resource, world.origin);
  assert.match(authorize.redirect_uri, /^http:\/\/127\.0\.0\.1:[0-9]+\/oauth\/callback$/);
  assert.ok(authorize.state.length >= 43);
  const exchange = Object.fromEntries(new URLSearchParams(world.calls.find(call => call.path === '/token').raw));
  assert.equal(createHash('sha256').update(exchange.code_verifier).digest('base64url'), authorize.code_challenge);
  assert.equal(exchange.redirect_uri, authorize.redirect_uri);
  assert.equal(exchange.resource, world.origin);
  assert.equal(result.issuer, world.origin);
  assert.ok(world.tokens.has(result.token));
  assert.deepEqual({ principal_id: result.identity.principal_id, scope_id: result.identity.scope_id, access_level: result.identity.access_level },
    { principal_id: world.person.principal_id, scope_id: world.person.scope_id, access_level: 'full' });
  assert.equal(result.identity.expires_at, world.tokens.get(result.token).expires_at);
  await closed(authorize.redirect_uri);
});

test('a callback with another state is refused and never exchanged', async t => {
  const world = await syntheticWorld(t, { redirect: target => target.searchParams.set('state', 'forged-state') });
  await assert.rejects(signIn({ origin: world.origin, device_id, open: browser, timeout: 400 }), failure('timeout'));
  assert.equal(world.calls.some(call => call.path === '/token'), false);
  await closed(callback(world));
});

test('stray callbacks are rejected one by one without echoing them and without ending the login', async t => {
  const world = await syntheticWorld(t);
  const answers = [];
  const result = await signIn({ origin: world.origin, device_id, open: async url => {
    const redirect = callback(world);
    const state = new URL(url).searchParams.get('state');
    const multibyte = 'é' + state.slice(1);
    assert.equal(multibyte.length, state.length);
    for (const forged of [
      { query: `?code=FORGED_CODE&state=${encodeURIComponent(multibyte)}` },
      { query: `?code=FORGED_CODE&state=FORGED_STATE` },
      { query: `?code=FORGED_CODE&state=${state}`, method: 'POST' },
      { query: `?code=FORGED_CODE&state=${state}`, path: '/oauth/callback/' },
      { query: `?code=FORGED_CODE&state=${state}`, host: 'evil.example' },
      { query: `?code=FORGED_CODE&state=${state}`, host: 'localhost:' + new URL(redirect).port },
    ]) answers.push(await send(redirect, forged));
    const real = await fetch(url);
    answers.push({ status: real.status, body: await real.text() });
    await send(redirect, { query: `?code=FORGED_CODE&state=${state}` }).then(answer => answers.push(answer), () => answers.push({ status: 'closed' }));
  } });
  assert.ok(world.tokens.has(result.token));
  assert.deepEqual(answers.slice(0, 6).map(answer => answer.status >= 400), [true, true, true, true, true, true]);
  assert.equal(answers[6].status, 200);
  assert.ok(answers[7].status === 'closed' || answers[7].status >= 400);
  assert.equal(world.calls.filter(call => call.path === '/token').length, 1);
  for (const answer of answers) assert.equal(/FORGED|code=|state=/.test(answer.body ?? ''), false);
});

test('a token endpoint redirect is not followed', async t => {
  const world = await syntheticWorld(t, { tokenRedirect: true });
  await assert.rejects(signIn({ origin: world.origin, device_id, open: browser }));
  assert.equal(world.calls.some(call => call.path === '/redirected-token'), false);
  assert.equal(world.tokens.size, 0);
});

test('a browser that cannot open leaves no timer or abort listener behind', async t => {
  const world = await syntheticWorld(t);
  const controller = new AbortController();
  const timers = () => process.getActiveResourcesInfo().filter(kind => kind === 'Timeout').length;
  const before = timers();
  await assert.rejects(signIn({ origin: world.origin, device_id, signal: controller.signal,
    open: async () => { throw new Error('no browser'); } }), failure('browser_unavailable'));
  assert.equal(timers(), before);
  assert.equal(getEventListeners(controller.signal, 'abort').length, 0);
  await closed(callback(world));
});

test('an identity that cannot be confirmed after the exchange revokes the issued token and names its client', async t => {
  for (const [options, revoked] of [[{}, true], [{ revoke: 503 }, false]]) {
    const world = await syntheticWorld(t, { access_level: 'owner', ...options });
    let failed;
    await assert.rejects(signIn({ origin: world.origin, device_id, open: browser }), error => { failed = error; return true; });
    assert.equal(failed.code, 'connection_unavailable');
    assert.equal(failed.client_id, world.calls.find(call => call.path === '/authorize').query.client_id);
    assert.equal(failed.revoked, revoked);
    assert.equal(world.tokens.size, 1);
    assert.equal(world.valid().length, revoked ? 0 : 1);
  }
});

test('a code delivered to a different redirect path is never accepted', async t => {
  const world = await syntheticWorld(t, { redirect: target => { target.pathname = '/callback'; } });
  await assert.rejects(signIn({ origin: world.origin, device_id, open: browser, timeout: 400 }), failure('timeout'));
  assert.equal(world.calls.some(call => call.path === '/token'), false);
  await closed(callback(world));
});

test('a registration that does not keep the exact loopback redirect is abandoned before the browser opens', async t => {
  const world = await syntheticWorld(t, { registration: client => ({ ...client, redirect_uris: ['http://127.0.0.1:9/oauth/callback'] }) });
  let opened = false;
  await assert.rejects(signIn({ origin: world.origin, device_id, open: async () => { opened = true; } }), failure('registration_rejected'));
  assert.equal(opened, false);
});

test('a world that does not accept the ephemeral port on the registered loopback redirect is refused before the browser opens', async t => {
  const world = await syntheticWorld(t, { exactRedirect: true });
  let opened = false;
  await assert.rejects(signIn({ origin: world.origin, device_id, open: async () => { opened = true; } }), failure('registration_rejected'));
  assert.equal(opened, false);
  assert.equal(world.tokens.size, 0);
});

test('an authorization code bound to another PKCE challenge cannot be exchanged', async t => {
  const world = await syntheticWorld(t, { challenge: createHash('sha256').update('attacker-verifier').digest('base64url') });
  await assert.rejects(signIn({ origin: world.origin, device_id, open: browser }), failure('token_rejected'));
  assert.equal(world.tokens.size, 0);
});

test('cancelling, denying or timing out the login leaves nothing enabled and closes the callback port', async t => {
  const world = await syntheticWorld(t);
  const controller = new AbortController();
  const cancelled = signIn({ origin: world.origin, device_id, open: async () => {}, signal: controller.signal });
  setTimeout(() => controller.abort(), 100);
  await assert.rejects(cancelled, failure('cancelled'));
  await closed(callback(world));
  await assert.rejects(signIn({ origin: world.origin, device_id, open: async () => {}, timeout: 150 }), failure('timeout'));
  const denied = await syntheticWorld(t, { redirect: target => { target.searchParams.delete('code'); target.searchParams.set('error', 'access_denied'); } });
  await assert.rejects(signIn({ origin: denied.origin, device_id, open: browser }), failure('cancelled'));
  assert.equal(world.tokens.size + denied.tokens.size, 0);
});

test('another issuer or a token endpoint outside the configured world is refused before registration', async t => {
  for (const options of [{ issuer: 'http://127.0.0.1:9' }, { tokenEndpoint: 'http://127.0.0.1:9/token' }]) {
    const world = await syntheticWorld(t, options);
    let opened = false;
    await assert.rejects(signIn({ origin: world.origin, device_id, open: async () => { opened = true; } }), failure('issuer_mismatch'));
    assert.equal(opened, false);
    assert.equal(world.calls.some(call => call.path === '/register'), false);
  }
  await assert.rejects(signIn({ origin: 'http://example.com', device_id, open: browser }), TypeError);
});

test('a stored client is reused without registering again, and world ends the token it issued before', async t => {
  const world = await syntheticWorld(t);
  const first = await signIn({ origin: world.origin, device_id, open: browser });
  const clients = [];
  const second = await signIn({ origin: world.origin, device_id, client_id: first.client_id, open: browser,
    onClient: async id => { clients.push(id); } });
  assert.equal(second.client_id, first.client_id);
  assert.deepEqual(clients, []);
  assert.notEqual(first.token, second.token);
  assert.equal(world.calls.filter(call => call.path === '/register').length, 1);
  const ports = world.calls.filter(call => call.path === '/authorize').map(call => new URL(call.query.redirect_uri).port);
  assert.notEqual(ports[0], ports.at(-1));
  assert.equal(await status(world, first.token), 401);
  assert.equal(await status(world, second.token), 200);
});

test('a client world no longer knows is registered once more and handed to the caller', async t => {
  const world = await syntheticWorld(t);
  const first = await signIn({ origin: world.origin, device_id, open: browser });
  world.clients.delete(first.client_id);
  const clients = [];
  const second = await signIn({ origin: world.origin, device_id, client_id: first.client_id, open: browser,
    onClient: async id => { clients.push(id); } });
  assert.notEqual(second.client_id, first.client_id);
  assert.deepEqual(clients, [second.client_id]);
  assert.equal(world.calls.filter(call => call.path === '/register').length, 2);
  assert.ok(world.calls.filter(call => call.path === '/register').every(call => JSON.parse(call.raw).client_name === `world-local-capture/${device_id}`));
});

test('a preflight that fails other than with 400 is a broken connection: no new registration, no browser', async t => {
  for (const answer of [503, 429, 500, 'drop']) {
    const world = await syntheticWorld(t);
    const first = await signIn({ origin: world.origin, device_id, open: browser });
    world.options.authorize = () => answer;
    let opened = false;
    const clients = [];
    await assert.rejects(signIn({ origin: world.origin, device_id, client_id: first.client_id, onClient: async id => { clients.push(id); },
      open: async () => { opened = true; } }), failure('connection_unavailable'));
    assert.equal(opened, false);
    assert.deepEqual(clients, []);
    assert.equal(world.calls.filter(call => call.path === '/register').length, 1, String(answer));
  }
  // A fresh registration whose preflight fails the same way is not reported as rejected.
  const world = await syntheticWorld(t, { authorize: () => 503 });
  await assert.rejects(signIn({ origin: world.origin, device_id, open: browser }), failure('connection_unavailable'));
  assert.equal(world.calls.filter(call => call.path === '/register').length, 1);
});

test('revocation answers whether world confirmed it and never throws', async t => {
  const world = await syntheticWorld(t);
  const issued = await signIn({ origin: world.origin, device_id, open: browser });
  assert.equal(await revokeToken({ origin: world.origin, client_id: issued.client_id, token: issued.token }), true);
  assert.equal(await status(world, issued.token), 401);
  const revocation = Object.fromEntries(new URLSearchParams(world.calls.find(call => call.path === '/revoke').raw));
  assert.deepEqual(revocation, { token: issued.token, token_type_hint: 'access_token', client_id: issued.client_id });
  // RFC 7009: unknown or already revoked tokens are also 200.
  assert.equal(await revokeToken({ origin: world.origin, client_id: issued.client_id, token: issued.token }), true);
  assert.equal(await revokeToken({ origin: world.origin, client_id: 'unknown-client', token: issued.token }), false);
  for (const options of [{ revoke: 503 }, { noRevocation: true }, { revocationEndpoint: 'http://127.0.0.1:9/revoke' }]) {
    const other = await syntheticWorld(t, options);
    const token = (await signIn({ origin: other.origin, device_id, open: browser })).token;
    assert.equal(await revokeToken({ origin: other.origin, client_id: [...other.clients.keys()][0], token }), false);
    assert.equal(await status(other, token), 200);
  }
  assert.equal(await revokeToken({ origin: 'http://127.0.0.1:9', client_id: 'x', token: 'y', timeout: 500 }), false);
});
