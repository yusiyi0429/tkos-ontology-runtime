import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';
import { createServer } from 'node:http';
import { runtimeConnection, worldOrigin } from './connection.mjs';

export class LoginError extends Error {
  // client_id is set once world has issued a credential that this login could not keep; revoked tells whether world
  // confirmed revoking it.
  constructor(code, client_id = null) { super(code); this.code = code; this.client_id = client_id; this.revoked = false; }
}

const page = (response, status, text) => {
  response.writeHead(status, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer', 'Content-Security-Policy': "default-src 'none'", 'X-Frame-Options': 'DENY' });
  response.end(`<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>World Capture</title><p>${text}</p></html>`);
};
const digest = value => createHash('sha256').update(value, 'utf8').digest();
const same = (a, b) => timingSafeEqual(digest(a), digest(b));

// RFC 8252 loopback receiver: listens on 127.0.0.1 only while one authorization is pending. Requests with another
// Host, method, path or state are refused individually so a local page or process cannot end the login.
async function loopback() {
  const server = createServer();
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve); });
  const host = `127.0.0.1:${server.address().port}`;
  const redirect_uri = `http://${host}/oauth/callback`;
  let pending = null;
  const settle = (error, code) => {
    if (!pending) return;
    const { resolve, reject, timer, signal, aborted } = pending;
    pending = null;
    clearTimeout(timer);
    signal?.removeEventListener('abort', aborted);
    if (error) reject(new LoginError(error)); else resolve(code);
  };
  server.on('request', (request, response) => {
    const url = new URL(request.url, redirect_uri);
    if (!pending || request.headers.host !== host || request.method !== 'GET' || url.pathname !== '/oauth/callback') {
      response.writeHead(404, { 'Cache-Control': 'no-store' });
      response.end();
      return;
    }
    const params = url.searchParams;
    if (!same(params.get('state') ?? '', pending.state)) {
      page(response, 400, '这次回跳不属于当前登录，已忽略。');
    } else if (params.has('iss') && params.get('iss').replace(/\/$/, '') !== pending.issuer) {
      page(response, 400, '登录回跳未通过校验，已放弃本次登录。请回到 World Capture 重试。');
      settle('issuer_mismatch');
    } else if (params.has('error') || !params.get('code')) {
      page(response, 200, '登录未完成，组件未启用。可以关闭此页面。');
      settle(params.get('error') === 'access_denied' ? 'cancelled' : 'authorization_failed');
    } else {
      page(response, 200, 'world 登录已交给 World Capture，可以关闭此页面并回到组件。');
      settle(null, params.get('code'));
    }
  });
  const wait = ({ state, issuer, timeout, signal }) => new Promise((resolve, reject) => {
    const aborted = () => settle('cancelled');
    pending = { state, issuer, resolve, reject, signal, aborted, timer: setTimeout(() => settle('timeout'), timeout) };
    signal?.addEventListener('abort', aborted, { once: true });
    if (signal?.aborted) aborted();
  });
  const close = () => {
    settle('cancelled');
    return new Promise(resolve => { server.closeAllConnections(); server.close(() => resolve()); });
  };
  return { redirect_uri, wait, close };
}

// One public client per device: registered once with the port-free loopback redirect (RFC 8252 section 7.3 lets the
// authorization request use the ephemeral port); every request below names the actual port.
export const REDIRECT_URI = 'http://127.0.0.1/oauth/callback';

const fetching = signal => async (url, init = {}) => {
  try {
    return await fetch(url, { redirect: 'error', ...init,
      signal: AbortSignal.any([AbortSignal.timeout(15000), ...(signal ? [signal] : [])]) });
  } catch { throw new LoginError(signal?.aborted ? 'cancelled' : 'connection_unavailable'); }
};

// Authorization server metadata of the configured world; every endpoint must be on that origin.
async function discover(world, request) {
  const metadata = await (await request(`${world}/.well-known/oauth-authorization-server`)).json().catch(() => ({}));
  const endpoint = name => {
    const url = new URL(metadata[name] ?? 'invalid:');
    if (url.origin !== world || url.search || url.hash) throw new LoginError('issuer_mismatch');
    return url.href;
  };
  if (typeof metadata.issuer !== 'string' || metadata.issuer.replace(/\/$/, '') !== world) throw new LoginError('issuer_mismatch');
  if (!metadata.code_challenge_methods_supported?.includes('S256')) throw new LoginError('issuer_mismatch');
  // A revocation endpoint elsewhere is treated as absent: the token is never sent off this world.
  const revoke = (() => { try { return endpoint('revocation_endpoint'); } catch { return null; } })();
  return { authorize: endpoint('authorization_endpoint'), token: endpoint('token_endpoint'), register: endpoint('registration_endpoint'), revoke };
}

// RFC 7009, best effort: true only when world answered 200 (the token no longer works there). Never throws.
export async function revokeToken({ origin, client_id, token, timeout = 10000 }) {
  try {
    const world = worldOrigin(origin).origin;
    const signal = AbortSignal.timeout(timeout);
    const request = fetching(signal);
    const { revoke } = await discover(world, request);
    if (!revoke) return false;
    const answer = await request(revoke, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ token, token_type_hint: 'access_token', client_id }) });
    await answer.body?.cancel();
    return answer.status === 200;
  } catch { return false; }
}

// Authorization code + S256 PKCE for this device's public client (client_name names the device). A stored client_id
// is reused; when world no longer accepts it (unknown or removed), one new client is registered and handed to
// onClient. Returns the token only to the caller's memory; the caller decides where it is kept.
export async function signIn({ origin, device_id, client_id = null, onClient = async () => {}, open, signal, timeout = 5 * 60 * 1000 }) {
  const world = worldOrigin(origin).origin;
  const request = fetching(signal);
  const endpoints = await discover(world, request);

  const callback = await loopback();
  try {
    const verifier = randomBytes(32).toString('base64url');
    const state = randomBytes(32).toString('base64url');
    const authorization = id => {
      const url = new URL(endpoints.authorize);
      url.search = new URLSearchParams({ response_type: 'code', client_id: id, redirect_uri: callback.redirect_uri,
        code_challenge: createHash('sha256').update(verifier).digest('base64url'), code_challenge_method: 'S256', state, resource: world });
      return url.href;
    };
    // world redirects (to its login page) only for a client and redirect it accepts, and answers 400 otherwise.
    // Any other answer (5xx, 429, a dropped connection) says nothing about the client: a broken connection.
    const accepted = async id => {
      const answer = await request(authorization(id), { redirect: 'manual' });
      await answer.body?.cancel();
      if (answer.status >= 300 && answer.status < 400) return true;
      if (answer.status === 400) return false;
      throw new LoginError('connection_unavailable');
    };
    if (!client_id || !await accepted(client_id)) {
      const registration = await request(endpoints.register, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ redirect_uris: [REDIRECT_URI], token_endpoint_auth_method: 'none',
          grant_types: ['authorization_code'], response_types: ['code'], application_type: 'native',
          client_name: `world-local-capture/${device_id}` }) });
      const client = registration.status === 201 ? await registration.json() : {};
      if (typeof client.client_id !== 'string' || !client.client_id || client.client_secret
        || client.redirect_uris?.length !== 1 || client.redirect_uris[0] !== REDIRECT_URI || !await accepted(client.client_id)) {
        throw new LoginError('registration_rejected');
      }
      client_id = client.client_id;
      await onClient(client_id);
    }
    const code = callback.wait({ state, issuer: world, timeout, signal });
    code.catch(() => {});
    try { await open(authorization(client_id)); }
    catch { throw new LoginError('browser_unavailable'); }
    const authorized = await code;
    await callback.close();
    const exchange = await request(endpoints.token, { method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded', Accept: 'application/json' },
      body: new URLSearchParams({ grant_type: 'authorization_code', code: authorized, redirect_uri: callback.redirect_uri,
        client_id, code_verifier: verifier, resource: world }) });
    const issued = exchange.ok ? await exchange.json().catch(() => ({})) : {};
    // No refresh token is issued; a returned one would be ignored rather than stored.
    if (typeof issued.access_token !== 'string' || !issued.access_token || String(issued.token_type).toLowerCase() !== 'bearer') {
      throw new LoginError('token_rejected');
    }
    const token = issued.access_token;
    let identity;
    try { identity = await runtimeConnection({ origin: world, credential: async () => token }).identity(); }
    catch (error) {
      const failure = new LoginError(['login_required', 'permission_denied'].includes(error.message) ? error.message : 'connection_unavailable',
        client_id);
      failure.revoked = await revokeToken({ origin: world, client_id, token });
      throw failure;
    }
    return { token, client_id, issuer: world, identity };
  } finally { await callback.close(); }
}
