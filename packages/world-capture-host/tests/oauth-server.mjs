import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { createServer } from 'node:http';

// Same rule as the Runtime's oauth_routes.loopback_redirect_matches (RFC 8252 section 7.3).
const loopback = /^http:\/\/(127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?([/?#].*)$/s;
const redirectMatches = (registered, requested) => registered === requested || (() => {
  const [left, right] = [loopback.exec(registered), loopback.exec(requested)];
  return !!left && !!right && left[1] === right[1] && left[2] === right[2];
})();

// A synthetic world on 127.0.0.1 with the Runtime's OAuth rules: public clients, exact redirect URIs except any port
// on a loopback IP, S256 PKCE, one-time codes, 90-day access tokens, no refresh token, a new token revokes the
// earlier ones of the same client and person, and RFC 7009 revocation. Options model older or failing servers:
// exactRedirect (no loopback port relaxation), noRevocation, revoke (another status for /revoke), authorize.
export async function syntheticWorld(t, options = {}) {
  const clients = new Map();
  const codes = new Map();
  const tokens = new Map();
  const calls = [];
  const person = { principal_id: randomUUID(), scope_id: randomUUID(), tenant_id: 'synthetic-tenant',
    company_id: 'synthetic-company', company_name: '合成测试公司', display_name: '合成测试成员' };
  const world = { clients, codes, tokens, calls, person, options };
  const http = createServer(async (request, response) => {
    const url = new URL(request.url, world.origin);
    let raw = '';
    for await (const chunk of request) raw += chunk;
    const bearer = request.headers.authorization?.match(/^Bearer (.+)$/)?.[1] ?? null;
    calls.push({ method: request.method, path: url.pathname, query: Object.fromEntries(url.searchParams), raw, bearer });
    const send = (status, body, headers = {}) => {
      response.writeHead(status, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', ...headers });
      response.end(body === undefined ? '' : JSON.stringify(body));
    };
    if (url.pathname === '/.well-known/oauth-authorization-server') {
      return send(200, { issuer: options.issuer ?? world.origin, authorization_endpoint: `${world.origin}/authorize`,
        token_endpoint: options.tokenEndpoint ?? `${world.origin}/token`, registration_endpoint: `${world.origin}/register`,
        ...(options.noRevocation ? {} : { revocation_endpoint: options.revocationEndpoint ?? `${world.origin}/revoke` }),
        response_types_supported: ['code'], grant_types_supported: ['authorization_code', 'refresh_token'],
        token_endpoint_auth_methods_supported: ['client_secret_post', 'none'], code_challenge_methods_supported: ['S256'] });
    }
    if (url.pathname === '/register' && request.method === 'POST') {
      const body = JSON.parse(raw);
      if (body.token_endpoint_auth_method !== 'none' || !Array.isArray(body.redirect_uris)) return send(400, { error: 'invalid_client_metadata' });
      const client = { ...body, client_id: randomUUID(), client_id_issued_at: Math.floor(Date.now() / 1000) };
      clients.set(client.client_id, client);
      return send(201, options.registration ? options.registration(client) : client);
    }
    if (url.pathname === '/authorize' && request.method === 'GET') {
      const query = Object.fromEntries(url.searchParams);
      // options.authorize: another status to answer, or 'drop' to cut the connection.
      const override = options.authorize?.(query);
      if (override === 'drop') { request.socket.destroy(); return; }
      if (override) return send(override, { error: 'synthetic' });
      const client = clients.get(query.client_id);
      const accepted = uri => options.exactRedirect ? uri === query.redirect_uri : redirectMatches(uri, query.redirect_uri);
      if (!client || !client.redirect_uris.some(accepted) || query.code_challenge_method !== 'S256'
        || query.response_type !== 'code' || !query.code_challenge) return send(400, { error: 'invalid_request' });
      if (query.resource !== undefined && ![world.origin, `${world.origin}/mcp`, `${world.origin}/app/mcp`].includes(query.resource)) {
        return send(400, { error: 'invalid_target' });
      }
      const code = randomBytes(24).toString('base64url');
      codes.set(code, { client_id: client.client_id, redirect_uri: query.redirect_uri,
        challenge: options.challenge ?? query.code_challenge, used: false });
      const target = new URL(query.redirect_uri);
      target.searchParams.set('code', code);
      if (query.state) target.searchParams.set('state', query.state);
      options.redirect?.(target, query);
      return send(302, undefined, { Location: target.href });
    }
    if (url.pathname === '/token' && request.method === 'POST' && options.tokenRedirect) {
      return send(307, undefined, { Location: `${world.origin}/redirected-token` });
    }
    if (url.pathname === '/token' && request.method === 'POST') {
      const form = Object.fromEntries(new URLSearchParams(raw));
      const code = codes.get(form.code);
      if (!code || code.used || code.client_id !== form.client_id || code.redirect_uri !== form.redirect_uri
        || createHash('sha256').update(form.code_verifier ?? '').digest('base64url') !== code.challenge) {
        return send(400, { error: 'invalid_grant' });
      }
      code.used = true;
      for (const earlier of tokens.values()) {
        if (earlier.client_id === form.client_id) Object.assign(earlier, { status: 401, revoked: 'replaced' });
      }
      const token = `SYNTHETIC_COMPONENT_TOKEN_${randomBytes(24).toString('base64url')}`;
      const lifetime = options.lifetime ?? 90 * 86400 * 1000;
      tokens.set(token, { client_id: form.client_id, issued_to: clients.get(form.client_id).client_name,
        expires_at: new Date(Date.now() + lifetime).toISOString(), status: 200 });
      return send(200, { access_token: token, token_type: 'Bearer', expires_in: Math.floor(lifetime / 1000) });
    }
    if (url.pathname === '/revoke' && request.method === 'POST') {
      const form = Object.fromEntries(new URLSearchParams(raw));
      if (options.revoke) return send(options.revoke, { error: 'temporarily_unavailable' });
      if (!clients.has(form.client_id)) return send(401, { error: 'invalid_client' });
      const presented = tokens.get(form.token);
      if (presented && presented.client_id === form.client_id && !presented.revoked) Object.assign(presented, { status: 401, revoked: 'holder' });
      return send(200);
    }
    const credential = tokens.get(bearer);
    const status = !credential ? 401 : Date.parse(credential.expires_at) <= Date.now() ? 401 : credential.status;
    if (status !== 200) return send(status, { detail: 'synthetic refusal' });
    if (url.pathname === '/v1/whoami') {
      return send(200, { principal: { principal_id: person.principal_id, display_name: person.display_name, principal_type: 'human' },
        credential: { access_level: options.access_level ?? 'full', expires_at: credential.expires_at },
        scope: { scope_id: person.scope_id, tenant_id: person.tenant_id, company_id: person.company_id }, assignments: [] });
    }
    if (url.pathname === '/v1/world/objects' && url.searchParams.get('type') === 'Company') {
      return send(200, { items: [{ object_id: person.company_id, object_type: 'Company', title: person.company_name }], next_cursor: null });
    }
    if (options.source) {
      const result = await options.source(url.pathname, request.method, raw ? JSON.parse(raw) : null, url.searchParams);
      if (result) return send(200, result);
    }
    if (url.pathname === '/v1/world-app/sources') return send(200, { items: [], next_cursor: null });
    return send(404, { detail: 'not found' });
  });
  await new Promise(resolve => http.listen(0, '127.0.0.1', resolve));
  world.origin = `http://127.0.0.1:${http.address().port}`;
  t.after(() => new Promise(resolve => { http.closeAllConnections(); http.close(resolve); }));
  // Every token issued and not revoked answers with this status (401 rejected/expired, 403 narrowed role, 200 restored).
  world.respond = status => { for (const credential of tokens.values()) if (!credential.revoked) credential.status = status; };
  // Tokens world still honours.
  world.valid = () => [...tokens].filter(([, credential]) => !credential.revoked && credential.status === 200).map(([token]) => token);
  return world;
}

// Replaces only the system browser: follows the authorization redirect to the loopback callback.
export const browser = async url => { await fetch(url); };
