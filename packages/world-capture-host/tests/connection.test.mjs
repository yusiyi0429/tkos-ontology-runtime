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
