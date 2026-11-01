import { selectedHistoryMatches } from '@tkos/world-capture';

// One HTTPS world origin; plain HTTP only for a loopback test service.
export function worldOrigin(origin) {
  const url = new URL(origin);
  if ((url.protocol !== 'https:' && !(url.protocol === 'http:' && url.hostname === '127.0.0.1'))
    || url.username || url.password || url.search || url.hash || url.pathname !== '/') {
    throw new TypeError('Use one world origin.');
  }
  return url;
}

// `credential` returns the component's token from memory or the OS store; this module never persists it.
// `onLoginRequired` lets the owner drop a rejected credential instead of replaying it.
export function runtimeConnection({ origin, credential, resolve = null, onLoginRequired = () => {} }) {
  const url = worldOrigin(origin);
  if (typeof credential !== 'function') throw new TypeError('Use an explicitly supplied in-memory connection.');
  const json = async (path, body) => {
    const request = async () => {
      const token = await credential();
      if (typeof token !== 'string' || !token) throw new Error('not_connected');
      const response = await fetch(url.origin + path, { redirect: 'error',
        method: body === undefined ? 'GET' : 'POST', signal: AbortSignal.timeout(15000),
        headers: { Authorization: `Bearer ${token}`, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
      if (response.status === 401) { onLoginRequired(); throw new Error('login_required'); }
      if (!response.ok) throw new Error(response.status === 403 ? 'permission_denied' : 'connection_unavailable');
      return response.json();
    };
    try { return await request(); }
    catch (error) {
      const transient = error?.name === 'TimeoutError'
        || ['ECONNRESET', 'UND_ERR_SOCKET', 'UND_ERR_CONNECT_TIMEOUT'].includes(error?.cause?.code);
      // Reads can recover a lost socket; uncertain POSTs retain their original receipt-recovery path.
      if (body !== undefined || !transient) throw error;
      return request();
    }
  };
  const identity = async () => {
    const value = await json('/v1/whoami');
    const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    const expires = Date.parse(value?.credential?.expires_at);
    // Only an explicit expiry ends the login here; an answer this version does not understand is not a logout.
    if (Number.isFinite(expires) && expires <= Date.now()) { onLoginRequired(); throw new Error('login_required'); }
    if (value?.principal?.principal_type !== 'human' || !uuid.test(value.principal.principal_id)
      || !uuid.test(value.scope?.scope_id) || !['full', 'read'].includes(value.credential?.access_level) || !Number.isFinite(expires)) {
      throw new Error('connection_unavailable');
    }
    return { principal_id: value.principal.principal_id, person: value.principal.display_name,
      scope_id: value.scope.scope_id, company: value.scope.company_id, access_level: value.credential.access_level,
      expires_at: value.credential.expires_at };
  };
  const selection = async id => (await json(`/v1/world-app/sources/${encodeURIComponent(id)}`)).selection;
  return {
    identity, selection, resolve,
    selections: async () => {
      const items = [];
      let cursor;
      do {
        const page = await json('/v1/world-app/sources?limit=100' + (cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''));
        items.push(...page.items);
        cursor = page.next_cursor;
      } while (cursor);
      return items.filter(item => item.status === 'active' && item.choice.source.locator.startsWith('local-capture:'));
    },
    authorize: async source => {
      const person = await identity();
      return person.access_level === 'full' && person.principal_id === source.binding.principal_id
        && person.scope_id === source.binding.scope_id && selectedHistoryMatches(source, await selection(source.selection_id));
    },
    receive: async ({ selection_id, ...body }) => {
      const result = await json(`/v1/world-app/sources/${selection_id}/imports`, body);
      if (result.imports.length !== body.increment.items.length) return { accepted: false };
      const ids = [];
      for (const imported of result.imports) {
        const { import: stored } = await json(`/v1/world-app/sources/imports/${imported.import_id}/result`);
        const original = body.increment.items.find(item => item.item_id === stored.source_item_id && item.item_version === stored.source_version);
        if (!original || stored.selection_id !== selection_id || stored.selection_version !== body.selection_version) return { accepted: false };
        ids.push(stored.import_id);
      }
      return { accepted: new Set(ids).size === ids.length, import_ids: ids };
    },
    report: (id, body) => json(`/v1/world-app/sources/${id}/runs`, body),
    runs: id => json(`/v1/world-app/sources/${id}/runs?limit=1`),
  };
}
