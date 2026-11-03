import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { randomUUID } from 'node:crypto';
import { test } from 'node:test';
import { runtimeConnection } from '../connection.mjs';

async function server(t, answer) {
  const calls = [];
  const http = createServer(async (request, response) => {
    let body = '';
    for await (const chunk of request) body += chunk;
    calls.push({ path: request.url, body: body ? JSON.parse(body) : null, authorized: request.headers.authorization === 'Bearer SYNTHETIC_IN_MEMORY_ONLY' });
    const result = answer(request.url, calls.at(-1).body);
    if (result.drop) { request.socket.destroy(); return; }
    response.writeHead(result.status ?? 200, { 'Content-Type': 'application/json', ...result.headers });
    response.end(JSON.stringify(result.body));
  });
  await new Promise(resolve => http.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => http.close(resolve)));
  return { origin: `http://127.0.0.1:${http.address().port}`, calls };
}

test('the transient HTTP connector reads back each exact imported source version without claiming business completion', async t => {
  const selection_id = randomUUID();
  const import_id = randomUUID();
  const s = await server(t, path => path.endsWith('/imports') ? { body: { imports: [{ import_id }] } } : {
    body: { import: { import_id, selection_id, selection_version: 2, source_item_id: 'one', source_version: 'v1', status: 'pending' } },
  });
  const connection = runtimeConnection({ origin: s.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' });
  const result = await connection.receive({ selection_id, selection_version: 2, increment: { items: [{ item_id: 'one', item_version: 'v1' }] } });
  assert.equal(result.accepted, true);
  assert.deepEqual(result.import_ids, [import_id]);
  assert.ok(s.calls.every(call => call.authorized));
  assert.equal(s.calls.length, 2);
  assert.equal('business_success' in result, false);
});

test('a dropped read is retried once while a dropped source POST keeps its original uncertain outcome', async t => {
  let reads = 0;
  const s = await server(t, path => {
    if (path === '/v1/whoami' && reads++ > 0) return { body: {
      principal: { principal_type: 'human', principal_id: randomUUID(), display_name: 'Synthetic member' },
      scope: { scope_id: randomUUID(), company_id: randomUUID() },
      credential: { access_level: 'full', expires_at: '2099-01-01T00:00:00Z' },
    } };
    return { drop: true };
  });
  const connection = runtimeConnection({ origin: s.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' });
  assert.equal((await connection.identity()).person, 'Synthetic member');
  assert.equal(reads, 2);
  await assert.rejects(connection.receive({ selection_id: randomUUID(), selection_version: 1, increment: { items: [] } }));
  assert.equal(s.calls.filter(call => call.path.endsWith('/imports')).length, 1);
});

test('repeated read transport failures stop after one retry and authorization refusals are never retried', async t => {
  const broken = await server(t, () => ({ drop: true }));
  await assert.rejects(runtimeConnection({ origin: broken.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' }).identity());
  assert.equal(broken.calls.length, 2);
  for (const status of [401, 403]) {
    const s = await server(t, () => ({ status, body: {} }));
    let invalidated = 0;
    const connection = runtimeConnection({ origin: s.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY', onLoginRequired: () => { invalidated += 1; } });
    await assert.rejects(connection.identity(), new RegExp(status === 401 ? 'login_required' : 'permission_denied'));
    assert.equal(s.calls.length, 1);
    assert.equal(invalidated, status === 401 ? 1 : 0);
  }
});

test('a mismatched persisted source version cannot acknowledge the checkpoint', async t => {
  const id = randomUUID();
  const s = await server(t, path => path.endsWith('/imports') ? { body: { imports: [{ import_id: id }] } } : {
    body: { import: { import_id: id, selection_id: id, selection_version: 1, source_item_id: 'one', source_version: 'new' } },
  });
  const connection = runtimeConnection({ origin: s.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' });
  assert.equal((await connection.receive({ selection_id: id, selection_version: 1,
    increment: { items: [{ item_id: 'one', item_version: 'original' }] } })).accepted, false);
});

test('credentials cannot follow HTTP redirects to another service', async t => {
  const s = await server(t, () => ({ status: 302, headers: { Location: 'https://example.invalid/' }, body: {} }));
  const connection = runtimeConnection({ origin: s.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' });
  await assert.rejects(connection.identity());
  assert.equal(s.calls.length, 1);
  assert.throws(() => runtimeConnection({ origin: 'http://example.com', credential: async () => 'unused' }));
});

test('the setup list holds only in-progress Tasks and Missions the person is responsible for; a 422 is a refusal, not an outage', async t => {
  const me = randomUUID();
  const ids = { mine: randomUUID(), other: randomUUID(), closed: randomUUID(), mission: randomUUID() };
  const object = (id, type, owner) => ({ object_id: id, business: { object_type: type, title: `${type} ${id.slice(0, 4)}` },
    identity: { responsible: { principals: [{ principal_id: owner }] } } });
  const s = await server(t, path => {
    if (path.startsWith('/v1/world/objects?type=Task')) {
      return { body: { items: [{ object_id: ids.mine, lifecycle: { status: 'in_progress' } }, { object_id: ids.other, lifecycle: { status: 'in_progress' } },
        { object_id: ids.closed, lifecycle: { status: 'closed' } }], next_cursor: null } };
    }
    if (path.startsWith('/v1/world/objects?type=Mission')) return { body: { items: [{ object_id: ids.mission, lifecycle: { status: 'in_progress' } }], next_cursor: null } };
    if (path === `/v1/world/objects/${ids.mine}`) return { body: object(ids.mine, 'Task', me) };
    if (path === `/v1/world/objects/${ids.other}`) return { body: object(ids.other, 'Task', randomUUID()) };
    if (path === `/v1/world/objects/${ids.mission}`) return { body: object(ids.mission, 'Mission', me) };
    if (path === '/v1/world-app/sources') return { status: 422, body: { detail: 'synthetic refusal' } };
    return { status: 404, body: {} };
  });
  const connection = runtimeConnection({ origin: s.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' });
  const targets = await connection.targets(me);
  assert.deepEqual(targets.map(item => [item.id, item.type]), [[ids.mine, 'Task'], [ids.mission, 'Mission']]);
  // A closed Task's object is never read.
  assert.equal(s.calls.some(call => call.path === `/v1/world/objects/${ids.closed}`), false);
  await assert.rejects(connection.choose({}), /request_refused/);
});
