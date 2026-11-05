import assert from 'node:assert/strict';
import { mkdtemp, mkdir, writeFile, rm, rename, realpath, symlink } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { AdapterRegistry, capture, deliver, leased, prepareSourceLocation } from '../index.mjs';

const linkType = process.platform === 'win32' ? 'junction' : 'dir';
const base = { device_id: 'synthetic-device', observed_at: '2026-10-28T03:00:00Z' };
const authorize = async () => true;

async function selectedLocation(t) {
  const temporary = await mkdtemp(join(tmpdir(), 'world-capture-location-'));
  t.after(() => rm(temporary, { recursive: true, force: true }));
  const allowed = join(temporary, 'allowed');
  const outside = join(temporary, 'outside');
  await mkdir(join(allowed, 'sessions/nested'), { recursive: true });
  await mkdir(join(outside, 'sessions/nested'), { recursive: true });
  await writeFile(join(allowed, 'sessions/nested/probe.jsonl'), '{"marker":"allowed"}\n');
  await writeFile(join(outside, 'sessions/nested/probe.jsonl'), '{"marker":"outside"}\n');
  const alias = join(temporary, 'selected-parent');
  await symlink(allowed, alias, linkType);
  const selected = join(alias, 'sessions');
  const source = { source_id: 'synthetic-selected-source', device_id: base.device_id, ...await prepareSourceLocation(selected),
    format: 'location-probe-jsonl/1',
    selection_id: '1a2c950b-bb72-4f20-81ce-b5fa7261e2c7', selection_version: 1,
    binding: { scope_id: 'eab56759-2f5b-4fc0-bf61-d6eda0a29e44', principal_id: '18429a7f-8bd9-47d9-9d62-d8c19c6ac211' },
    history: { from: '2026-10-28T00:00:00Z', to: null } };
  const read = { allowed: 0, outside: 0 };
  const registry = new AdapterRegistry().register({ format: source.format, suffixes: ['.jsonl'], parse: async rows => {
    const records = [];
    for await (const { value, line } of rows) {
      read[value.marker] += 1;
      records.push({ id: 'synthetic-entry', role: 'report', text: 'Synthetic local report', line, reported_at: '2026-10-28T02:00:00Z' });
    }
    return { recognized: true, issues: [], records };
  } });
  const switchAlias = async () => { await rm(alias); await symlink(outside, alias, linkType); };
  return { source, registry, read, switchAlias, allowed, outside };
}

test('授权保存后首次capture之前祖先别名改指，不把新实际位置当新授权', async t => {
  const { source, registry, read, switchAlias } = await selectedLocation(t);
  await switchAlias();
  const result = await capture({ ...base, source, registry, authorize });
  assert.equal(result.coverage.status, 'permission_denied');
  assert.equal(result.coverage.code, 'source_location_changed');
  assert.equal(result.coverage.read_bytes, 0);
  assert.equal(read.outside, 0);
  assert.equal(result.batches.length, 0);
});

test('capture运行中授权回调切换祖先别名，也不读取新指向正文', async t => {
  const { source, registry, read, switchAlias } = await selectedLocation(t);
  let switched = false;
  const result = await capture({ ...base, source, registry, authorize: async () => {
    if (!switched) { switched = true; await switchAlias(); }
    return true;
  } });
  assert.equal(result.coverage.status, 'permission_denied');
  assert.equal(result.coverage.code, 'source_location_changed');
  assert.equal(result.coverage.read_bytes, 0);
  assert.equal(read.outside, 0);
});

test('发现文件后父目录换成外部链接，打开前按所选实际root拒绝候选', async t => {
  const { source, registry, read, allowed, outside } = await selectedLocation(t);
  let checks = 0;
  // Swapped at the gate in front of the file, after it was found and before it is opened; every gate asks here.
  const result = await capture({ ...base, source, registry, authorize: leased(async () => {
    checks += 1;
    if (checks === 2) {
      await rename(join(allowed, 'sessions/nested'), join(allowed, 'saved-nested'));
      await symlink(join(outside, 'sessions/nested'), join(allowed, 'sessions/nested'), linkType);
    }
    return true;
  }, { ttl_ms: 0 }) });
  assert.equal(result.coverage.status, 'permission_denied');
  assert.equal(result.coverage.code, 'source_location_changed');
  assert.equal(result.coverage.read_bytes, 0);
  assert.equal(read.outside, 0);
});

test('正常别名绑定canonical位置后可持久往返；缺绑定不可自动重新批准', async t => {
  const { source, registry, read } = await selectedLocation(t);
  assert.equal(source.canonical_root, await realpath(source.root));
  const selected = JSON.parse(JSON.stringify(source));
  const first = await capture({ ...base, source: selected, registry, authorize });
  assert.equal(first.coverage.status, 'ready');
  assert.equal(read.allowed, 1);
  assert.equal(read.outside, 0);
  const accepted = await deliver(first, { authorize, receive: async () => ({ accepted: true }) });
  const progress = JSON.parse(JSON.stringify(accepted.progress));
  const resumed = await capture({ ...base, source: { ...selected, root: selected.canonical_root }, registry, authorize, progress });
  assert.equal(resumed.coverage.status, 'ready');
  assert.equal(resumed.coverage.code, 'no_new_content');
  const { canonical_root, ...unbound } = source;
  await assert.rejects(capture({ ...base, source: unbound, registry, authorize }), TypeError);
});
