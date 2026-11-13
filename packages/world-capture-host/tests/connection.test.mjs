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

test('the person\'s company is named by the Company object world shows them, never by the scope\'s company id', async t => {
  const company_id = randomUUID();
  const whoami = { principal: { principal_type: 'human', principal_id: randomUUID(), display_name: 'Synthetic member' },
    scope: { scope_id: randomUUID(), company_id }, credential: { access_level: 'full', expires_at: '2099-01-01T00:00:00Z' } };
  for (const [answer, company] of [
    [{ body: { items: [{ object_id: randomUUID(), object_type: 'Company', title: '合成测试公司' }], next_cursor: null } }, '合成测试公司'],
    [{ body: { items: [], next_cursor: null } }, '当前公司'],
    [{ status: 403, body: {} }, '当前公司'],
  ]) {
    const s = await server(t, path => path === '/v1/whoami' ? { body: whoami }
      : path === '/v1/world/objects?type=Company&limit=1' ? answer : { status: 404, body: {} });
    const person = await runtimeConnection({ origin: s.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' }).identity();
    assert.equal(person.company, company);
    assert.equal(JSON.stringify(person).includes(company_id), false);
  }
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

test('a busy 503 is the same outage to the host as an evidence-unavailable 503 and is not retried inside the call', async t => {
  const busy = { error: { code: 'SERVICE_BUSY', retryable: true, retry_after_seconds: 5 } };
  const unavailable = { error: { code: 'EVIDENCE_UNAVAILABLE', message: 'Required evidence could not be verified.' } };
  for (const [body, headers] of [[busy, { 'Retry-After': '5' }], [unavailable, {}]]) {
    const s = await server(t, () => ({ status: 503, headers, body }));
    const connection = runtimeConnection({ origin: s.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' });
    await assert.rejects(connection.identity(), /connection_unavailable/);
    await assert.rejects(connection.selection(randomUUID()), /connection_unavailable/);
    assert.equal(s.calls.length, 2);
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

// A world answering the person's own object reads: each object has a type, a lifecycle state with its display name and
// a DRI; only the person's own objects are theirs.
async function objects(t, me, rows) {
  const made = rows.map(([type, status, display_name, mine]) => ({ object_id: randomUUID(), type, status, display_name, mine }));
  const s = await server(t, path => {
    const type = path.match(/^\/v1\/world\/objects\?type=(\w+)/)?.[1];
    if (type) {
      return { body: { items: made.filter(item => item.type === type)
        .map(item => ({ object_id: item.object_id, lifecycle: { status: item.status, display_name: item.display_name } })), next_cursor: null } };
    }
    const object = made.find(item => path === `/v1/world/objects/${item.object_id}`);
    if (object) {
      return { body: { object_id: object.object_id, business: { object_type: object.type, title: `${object.type} ${object.status}` },
        identity: { responsible: { principals: [{ principal_id: object.mine ? me : randomUUID() }] } } } };
    }
    if (path === '/v1/world-app/sources') return { status: 422, body: { detail: 'synthetic refusal' } };
    return { status: 404, body: {} };
  });
  return { connection: runtimeConnection({ origin: s.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' }), made, calls: s.calls };
}

test('an established Mission the person is responsible for is a target, labelled with its state; closed ones are not even read', async t => {
  const me = randomUUID();
  const world = await objects(t, me, [['Mission', 'established', '已成立', true], ['Mission', 'closed', '已关闭', true],
    ['Task', 'cancelled', '已取消', true], ['Mission', 'established', '已成立', false]]);
  const [established, closed, cancelled] = world.made;
  assert.deepEqual(await world.connection.targets(me), [{ id: established.object_id, type: 'Mission', title: 'Mission established',
    status: 'established', status_label: '已成立' }]);
  for (const ended of [closed, cancelled]) assert.equal(world.calls.some(call => call.path === `/v1/world/objects/${ended.object_id}`), false);
  await assert.rejects(world.connection.choose({}), /request_refused/);
});

test('in-progress and assigned work the person is responsible for are listed with their states; another person\'s is not', async t => {
  const me = randomUUID();
  const world = await objects(t, me, [['Task', 'assigned', '已指派', true], ['Task', 'in_progress', '进行中', true],
    ['Task', 'in_progress', '进行中', false], ['Mission', 'in_progress', '进行中', true]]);
  assert.deepEqual((await world.connection.targets(me)).map(item => [item.type, item.status_label]),
    [['Task', '已指派'], ['Task', '进行中'], ['Mission', '进行中']]);
});

test('a person responsible for nothing open gets an empty list, not an error', async t => {
  const me = randomUUID();
  const world = await objects(t, me, [['Task', 'closed', '已关闭', true], ['Mission', 'in_progress', '进行中', false]]);
  assert.deepEqual(await world.connection.targets(me), []);
});

test('the events read sends one object\'s id and a timezone-aware since with the token and returns world\'s answer as it is', async t => {
  const id = randomUUID();
  const answer = { object_id: id, events: [{ occurred_at: '2026-11-05T01:00:00Z', content: { text: '合成' }, withdrawn_by: [], corrected_by: [] }] };
  const s = await server(t, () => ({ body: answer }));
  const connection = runtimeConnection({ origin: s.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' });
  const since = '2026-11-04T09:02:03.456+08:00';
  assert.deepEqual(await connection.events(id, since), answer);
  assert.deepEqual(s.calls.map(call => [call.path, call.authorized]), [[`/v1/world/objects/${id}/events?since=${encodeURIComponent(since)}`, true]]);
  const refused = await server(t, () => ({ status: 403, body: {} }));
  await assert.rejects(runtimeConnection({ origin: refused.origin, credential: async () => 'SYNTHETIC_IN_MEMORY_ONLY' }).events(id, since), /permission_denied/);
});
