import assert from 'node:assert/strict';
import { createHash, randomUUID } from 'node:crypto';
import { getEventListeners } from 'node:events';
import { request } from 'node:http';
import { test } from 'node:test';
import { signIn } from '../auth.mjs';
import { browser, syntheticWorld } from './oauth-server.mjs';

const device_id = randomUUID();
const registered = world => JSON.parse(world.calls.find(call => call.path === '/register').raw);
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
  const result = await signIn({ origin: world.origin, device_id, open: async url => { opened.push(url); await browser(url); } });
  const registration = registered(world);
  assert.equal(registration.client_name, `world-local-capture/${device_id}`);
  assert.equal(registration.token_endpoint_auth_method, 'none');
  assert.deepEqual(registration.grant_types, ['authorization_code']);
  assert.match(registration.redirect_uris[0], /^http:\/\/127\.0\.0\.1:[0-9]+\/oauth\/callback$/);
  assert.equal(result.client_id, world.calls.find(call => call.path === '/authorize').query.client_id);
  const authorize = world.calls.find(call => call.path === '/authorize').query;
  assert.equal(opened.length, 1);
  assert.equal(authorize.code_challenge_method, 'S256');
  assert.equal(authorize.resource, world.origin);
  assert.equal(authorize.redirect_uri, registration.redirect_uris[0]);
  assert.ok(authorize.state.length >= 43);
  const exchange = Object.fromEntries(new URLSearchParams(world.calls.find(call => call.path === '/token').raw));
  assert.equal(createHash('sha256').update(exchange.code_verifier).digest('base64url'), authorize.code_challenge);
  assert.equal(exchange.redirect_uri, registration.redirect_uris[0]);
  assert.equal(exchange.resource, world.origin);
  assert.equal(result.issuer, world.origin);
  assert.ok(world.tokens.has(result.token));
  assert.deepEqual({ principal_id: result.identity.principal_id, scope_id: result.identity.scope_id, access_level: result.identity.access_level },
    { principal_id: world.person.principal_id, scope_id: world.person.scope_id, access_level: 'full' });
  assert.equal(result.identity.expires_at, world.tokens.get(result.token).expires_at);
  await closed(registration.redirect_uris[0]);
});

test('a callback with another state is refused and never exchanged', async t => {
  const world = await syntheticWorld(t, { redirect: target => target.searchParams.set('state', 'forged-state') });
  await assert.rejects(signIn({ origin: world.origin, device_id, open: browser, timeout: 400 }), failure('timeout'));
  assert.equal(world.calls.some(call => call.path === '/token'), false);
  await closed(registered(world).redirect_uris[0]);
});

test('stray callbacks are rejected one by one without echoing them and without ending the login', async t => {
  const world = await syntheticWorld(t);
  const answers = [];
  const result = await signIn({ origin: world.origin, device_id, open: async url => {
    const redirect = registered(world).redirect_uris[0];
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
  await closed(registered(world).redirect_uris[0]);
});

test('an identity that cannot be confirmed after the exchange names the issued client for revocation', async t => {
  const world = await syntheticWorld(t, { access_level: 'owner' });
  let failed;
  await assert.rejects(signIn({ origin: world.origin, device_id, open: browser }), error => { failed = error; return true; });
  assert.equal(failed.code, 'connection_unavailable');
  assert.equal(failed.client_id, world.calls.find(call => call.path === '/authorize').query.client_id);
  assert.equal(world.tokens.size, 1);
});

test('a code delivered to a different redirect path is never accepted', async t => {
  const world = await syntheticWorld(t, { redirect: target => { target.pathname = '/callback'; } });
  await assert.rejects(signIn({ origin: world.origin, device_id, open: browser, timeout: 400 }), failure('timeout'));
  assert.equal(world.calls.some(call => call.path === '/token'), false);
  await closed(registered(world).redirect_uris[0]);
});

test('a registration that does not keep the exact loopback redirect is abandoned before the browser opens', async t => {
  const world = await syntheticWorld(t, { registration: client => ({ ...client, redirect_uris: ['http://127.0.0.1:9/oauth/callback'] }) });
  let opened = false;
  await assert.rejects(signIn({ origin: world.origin, device_id, open: async () => { opened = true; } }), failure('registration_rejected'));
  assert.equal(opened, false);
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
  await closed(registered(world).redirect_uris[0]);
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

test('each login is an independent client and leaves other credentials of the person untouched', async t => {
  const world = await syntheticWorld(t);
  const first = await signIn({ origin: world.origin, device_id, open: browser });
  const second = await signIn({ origin: world.origin, device_id, open: browser });
  assert.notEqual(first.client_id, second.client_id);
  assert.notEqual(first.token, second.token);
  assert.equal((await fetch(`${world.origin}/v1/whoami`, { headers: { Authorization: `Bearer ${first.token}` } })).status, 200);
  assert.ok(world.calls.filter(call => call.path === '/register').every(call => JSON.parse(call.raw).client_name === `world-local-capture/${device_id}`));
});
