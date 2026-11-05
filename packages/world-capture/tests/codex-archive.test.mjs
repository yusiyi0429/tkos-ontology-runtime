import assert from 'node:assert/strict';
import { appendFile, mkdir, mkdtemp, readFile, rename, rm, symlink, unlink, utimes, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import zlib from 'node:zlib';
import { capture, deliver, extractionPending, leased, prepareSourceLocation } from '../index.mjs';

const target = '1d067f23-0dc5-4c36-b50f-c094c8b1e481@1';
const now = '2026-11-01T00:00:00Z';
const authorize = async () => true;
const everyGate = check => leased(check, { ttl_ms: 0 });
const compress = text => zlib.zstdCompressSync(Buffer.from(text));
const long = Date.UTC(2026, 8, 1) / 1000;

test('this Node can decompress zstd, which the package engines promise', () => {
  assert.equal(typeof zlib.createZstdDecompress, 'function');
});

// One synthetic Codex session: its id, and for each turn a user message and a final answer with their own times.
function session(id, turns) {
  return [{ type: 'session_meta', timestamp: '2026-10-20T10:00:00.000Z', payload: { id } },
    ...turns.flatMap(turn => [
      { type: 'event_msg', timestamp: turn.at, payload: { type: 'user_message', message: `request ${turn.n}` } },
      { type: 'event_msg', timestamp: turn.at, payload: { type: 'task_complete', turn_id: `turn-${turn.n}`, last_agent_message: `answer ${turn.n}` } },
    ])].map(row => JSON.stringify(row)).join('\n') + '\n';
}
const turn = n => ({ n, at: `2026-10-20T10:${String(10 + n).padStart(2, '0')}:00.000Z` });
const name = (id, ext = '.jsonl') => `rollout-2026-10-20T10-00-00-${id}${ext}`;
const ID = 'b0f1c0de-0000-4000-8000-000000000001';

async function setup(t, { history = { from: '2026-10-01T00:00:00Z', to: null } } = {}) {
  const base = await mkdtemp(join(tmpdir(), 'world-capture-archive-'));
  t.after(() => rm(base, { recursive: true, force: true }));
  const sessions = join(base, 'sessions');
  const archive = join(base, 'archived_sessions');
  await mkdir(join(sessions, '2026/10/20'), { recursive: true });
  await mkdir(archive);
  const common = { source_id: 'work-source-1', device_id: 'device-a', format: 'codex-rollout-jsonl/1',
    selection_id: '6cbeb7c9-5887-4af7-99c3-ab7aac2335fb', selection_version: 1, history,
    binding: { scope_id: 'db545d32-b2ba-4874-a2a0-fb0e52b5df42', principal_id: '4e3cdb8b-91a6-402e-8a33-26ad47d29592' } };
  const own = { ...common, ...await prepareSourceLocation(sessions) };
  return { base, sessions, archive, day: join(sessions, '2026/10/20'),
    source: { ...own, extra_roots: [await prepareSourceLocation(archive)] }, own };
}

const fact = entry => entry.role === 'assistant' ? { classification: 'fact', target_ref: target, field_key: 'state.progress',
  quote: entry.text, value: 'synthetic', occurred_at: entry.reported_at } : null;

async function run(source, progress, resolve = fact) {
  const plan = await capture({ source, device_id: 'device-a', authorize, observed_at: now, progress, resolve });
  const accepted = await deliver(plan, { authorize, receive: async () => ({ accepted: true }) });
  return { plan, accepted, quotes: plan.batches.flatMap(batch => batch.increment.items).map(item => item.quote).sort(),
    progress: accepted.progress ? JSON.parse(JSON.stringify(accepted.progress)) : null, codes: plan.coverage.issues.map(issue => issue.code) };
}

test('a plain session and the same session compressed give the same entries and the same content version', async t => {
  const plain = await setup(t);
  const packed = await setup(t);
  const text = session(ID, [turn(1), turn(2)]);
  await writeFile(join(plain.day, name(ID)), text);
  await writeFile(join(packed.day, name(ID, '.jsonl.zst')), compress(text));
  const a = await run(plain.own);
  const b = await run(packed.own);
  assert.deepEqual(a.quotes, ['answer 1', 'answer 2']);
  assert.deepEqual(b.quotes, a.quotes);
  assert.equal(b.plan.coverage.status, 'ready');
  const [left] = Object.values(a.progress.files);
  const [right] = Object.values(b.progress.files);
  assert.equal(right.content_version, left.content_version, 'the version is that of the decompressed content');
  assert.equal(right.bytes, left.bytes);
  assert.ok(right.disk_bytes < left.disk_bytes, 'disk_bytes is the compressed size');
  assert.deepEqual(Object.keys(b.progress.entries), Object.keys(a.progress.entries));
});

test('a session read in part, then appended to, compressed in place and moved into the archive is delivered once, without a gap', async t => {
  const s = await setup(t);
  const original = join(s.day, name(ID));
  await writeFile(original, session(ID, [turn(1), turn(2)]));
  const first = await run(s.source);
  assert.deepEqual(first.quotes, ['answer 1', 'answer 2']);

  // More work lands in the file, then Codex packs it where it is and keeps its modification time.
  await appendFile(original, session(ID, [turn(3)]).split('\n').slice(1).join('\n'));
  const full = await readFile(original, 'utf8');
  const packed = join(s.day, name(ID, '.jsonl.zst'));
  await writeFile(packed, compress(full));
  await unlink(original);
  const second = await run(s.source, first.progress);
  assert.deepEqual(second.quotes, ['answer 3'], 'only the entry added after the first read is delivered');
  assert.equal(second.plan.coverage.status, 'ready');
  assert.deepEqual(second.codes, [], 'the compressed file is the file that was read, not a missing one');
  assert.equal(second.plan.coverage.moved_files.length, 1);
  assert.equal(Object.keys(second.progress.files).length, 1);

  // Then it is archived (flat, no date folders).
  const archived = join(s.archive, name(ID, '.jsonl.zst'));
  await rename(packed, archived);
  const third = await run(s.source, second.progress);
  assert.deepEqual(third.quotes, []);
  assert.deepEqual(third.codes, []);
  assert.equal(third.plan.coverage.status, 'ready');
  assert.equal(third.plan.coverage.moved_files.length, 1);
  assert.equal(third.plan.coverage.code, 'no_new_content');
  assert.deepEqual(Object.keys(third.progress.entries), Object.keys(second.progress.entries));

  // Nothing changed since: the archived file is not decompressed again.
  const fourth = await run(s.source, third.progress, () => assert.fail('a settled, unchanged file is not read again'));
  assert.equal(fourth.plan.coverage.read_files, 0);
  assert.equal(fourth.plan.coverage.skipped_files, 1);
  assert.deepEqual(fourth.codes, []);
});

test('a session that really disappeared, with nothing of the same name left, still leaves its gap', async t => {
  const s = await setup(t);
  await writeFile(join(s.day, name(ID)), session(ID, [turn(1)]));
  const first = await run(s.source);
  await unlink(join(s.day, name(ID)));
  await writeFile(join(s.day, name('b0f1c0de-0000-4000-8000-000000000002')), session('b0f1c0de-0000-4000-8000-000000000002', [turn(2)]));
  const next = await run(s.source, first.progress);
  assert.deepEqual(next.codes, ['previous_file_missing']);
  assert.equal(next.plan.coverage.status, 'partial');
});

// Codex adds `_<uuid>` before the extension when the archive already holds a file of the plain name. Seen on one real
// archive, by file names alone, beside `rollout-<time>-<thread>.jsonl.zst` of the same thread.
test('a session archived under the same name plus _<uuid> is the file that was read, not a missing one, and its entries are not sent again', async t => {
  const s = await setup(t);
  const original = join(s.day, name(ID));
  await writeFile(original, session(ID, [turn(1), turn(2)]));
  const first = await run(s.source);
  assert.deepEqual(first.quotes, ['answer 1', 'answer 2']);
  await appendFile(original, session(ID, [turn(3)]).split('\n').slice(1).join('\n'));
  const renamed = join(s.archive, `rollout-2026-10-20T10-00-00-${ID}_b0f1c0de-0000-4000-8000-0000000000aa.jsonl`);
  await rename(original, renamed);
  const second = await run(s.source, first.progress);
  assert.deepEqual(second.quotes, ['answer 3']);
  assert.deepEqual(second.codes, [], 'no previous_file_missing');
  assert.equal(second.plan.coverage.status, 'ready');
  assert.equal(second.plan.coverage.moved_files.length, 1);
  // It is compressed there under the same suffix, and stays recognised on every later run.
  const packed = renamed.replace(/\.jsonl$/, '.jsonl.zst');
  await writeFile(packed, compress(await readFile(renamed, 'utf8')));
  await unlink(renamed);
  const third = await run(s.source, second.progress);
  assert.deepEqual(third.quotes, []);
  assert.deepEqual(third.codes, []);
  const fourth = await run(s.source, third.progress);
  assert.deepEqual(fourth.codes, []);
  assert.equal(fourth.plan.coverage.status, 'ready');
});

test('a file that gains a _<uuid> in its name only stands for the same thread: another thread, or a name that merely ends alike, is still a gap', async t => {
  const s = await setup(t);
  await writeFile(join(s.day, name(ID)), session(ID, [turn(1)]));
  const first = await run(s.source);
  await unlink(join(s.day, name(ID)));
  const other = 'b0f1c0de-0000-4000-8000-000000000002';
  await writeFile(join(s.archive, `rollout-2026-10-20T10-00-00-${other}_${ID}.jsonl`), session(other, [turn(2)]));
  await writeFile(join(s.archive, `rollout-2026-10-20T10-00-00-${ID}_not-a-uuid.jsonl`), session('b0f1c0de-0000-4000-8000-000000000003', [turn(3)]));
  const next = await run(s.source, first.progress);
  assert.deepEqual(next.codes, ['previous_file_missing']);
  assert.equal(next.plan.coverage.status, 'partial');
});

test('a sibling that was already recorded does not cover for a file that really disappeared', async t => {
  const s = await setup(t);
  const kept = join(s.archive, name(ID, '.jsonl.zst'));
  await writeFile(kept, compress(session(ID, [turn(1)])));
  const sibling = join(s.archive, `rollout-2026-10-20T10-00-00-${ID}_b0f1c0de-0000-4000-8000-0000000000bb.jsonl`);
  await writeFile(sibling, session(ID, [turn(5)]));
  const first = await run(s.source);
  assert.deepEqual(first.quotes, ['answer 1', 'answer 5']);
  await unlink(kept);
  const next = await run(s.source, first.progress);
  assert.deepEqual(next.codes, ['previous_file_missing'], 'the older file is gone; the sibling beside it is not that file');
});

test('only a compressed session is read, from either folder', async t => {
  const s = await setup(t);
  await writeFile(join(s.day, name(ID, '.jsonl.zst')), compress(session(ID, [turn(1)])));
  const other = 'b0f1c0de-0000-4000-8000-000000000003';
  await writeFile(join(s.archive, name(other, '.jsonl.zst')), compress(session(other, [turn(2)])));
  const result = await run(s.source);
  assert.deepEqual(result.quotes, ['answer 1', 'answer 2']);
  assert.equal(result.plan.coverage.discovered_files, 2);
  assert.equal(result.plan.coverage.status, 'ready');
});

test('a folder the person chose alone is read alone: the archive beside it is not', async t => {
  const s = await setup(t);
  await writeFile(join(s.day, name(ID)), session(ID, [turn(1)]));
  const other = 'b0f1c0de-0000-4000-8000-000000000004';
  await writeFile(join(s.archive, name(other, '.jsonl.zst')), compress(session(other, [turn(2)])));
  await writeFile(join(s.archive, name(ID)), session(ID, [turn(3)]));
  const alone = await run(s.own);
  assert.deepEqual(alone.quotes, ['answer 1']);
  assert.equal(alone.plan.coverage.discovered_files, 1);
  const together = await run(s.source);
  assert.deepEqual(together.quotes, ['answer 1', 'answer 2', 'answer 3']);
  assert.equal(together.plan.coverage.discovered_files, 3);
});

test('a broken .zst is a gap for that file only; the other sessions are still delivered and a repaired file is read next time', async t => {
  const s = await setup(t);
  await writeFile(join(s.day, name(ID)), session(ID, [turn(1)]));
  const garbage = join(s.archive, name('b0f1c0de-0000-4000-8000-000000000005', '.jsonl.zst'));
  await writeFile(garbage, Buffer.from('this is not a zstd stream'));
  const cut = join(s.archive, name('b0f1c0de-0000-4000-8000-000000000006', '.jsonl.zst'));
  const whole = compress(session('b0f1c0de-0000-4000-8000-000000000006', [turn(2), turn(3), turn(4)]));
  await writeFile(cut, whole.subarray(0, whole.length - 6));
  const result = await run(s.source);
  assert.deepEqual(result.quotes, ['answer 1'], 'a broken file delivers nothing, not half of itself');
  assert.equal(result.plan.coverage.status, 'partial');
  assert.deepEqual(result.codes, ['read_failed', 'read_failed']);
  assert.equal(result.plan.coverage.read_files, 1);
  assert.equal(Object.keys(result.progress.files).length, 1, 'a file that could not be read leaves no record of being read');
  await writeFile(cut, whole);
  const again = await run(s.source, result.progress);
  assert.deepEqual(again.quotes, ['answer 2', 'answer 3', 'answer 4']);
  assert.deepEqual(again.codes, ['read_failed']);
});

test('a file last modified before the start date is never opened; the same file modified later is', async t => {
  const s = await setup(t);
  const broken = join(s.archive, name(ID, '.jsonl.zst'));
  await writeFile(broken, Buffer.from('not zstd, and nobody should look inside'));
  await utimes(broken, long, long);
  const plain = join(s.day, name('b0f1c0de-0000-4000-8000-000000000007'));
  await writeFile(plain, session('b0f1c0de-0000-4000-8000-000000000007', [turn(1)]));
  await utimes(plain, long, long);
  const old = await run(s.source, null, () => assert.fail('nothing in a file older than the start date is read'));
  assert.equal(old.plan.coverage.read_files, 0);
  assert.equal(old.plan.coverage.skipped_files, 2);
  assert.equal(old.plan.coverage.discovered_files, 2);
  assert.equal(old.plan.coverage.status, 'ready');
  const stamp = Date.now() / 1000;
  await utimes(broken, stamp, stamp);
  const recent = await run(s.source, old.progress);
  assert.deepEqual(recent.codes, ['read_failed']);
});

test('a file with an entry still waiting is read again next time; once it is resolved it settles and is skipped', async t => {
  const s = await setup(t);
  await writeFile(join(s.archive, name(ID, '.jsonl.zst')), compress(session(ID, [turn(1)])));
  let asked = 0;
  const waiting = await run(s.source, null, entry => { if (entry.role === 'assistant') { asked += 1; return extractionPending; } return null; });
  assert.equal(asked, 1);
  assert.deepEqual(waiting.codes, ['extraction_pending']);
  const stillWaiting = await run(s.source, waiting.progress, entry => { if (entry.role === 'assistant') { asked += 1; return extractionPending; } return null; });
  assert.equal(asked, 2, 'the waiting entry is offered again');
  assert.equal(stillWaiting.plan.coverage.read_files, 1);
  const done = await run(s.source, stillWaiting.progress);
  assert.deepEqual(done.quotes, ['answer 1']);
  const after = await run(s.source, done.progress, () => assert.fail('settled'));
  assert.equal(after.plan.coverage.skipped_files, 1);
  assert.equal(after.plan.coverage.read_files, 0);
});

test('a settled file that changes is read again', async t => {
  const s = await setup(t);
  const file = join(s.day, name(ID));
  await writeFile(file, session(ID, [turn(1)]));
  const first = await run(s.source);
  await appendFile(file, session(ID, [turn(2)]).split('\n').slice(1).join('\n'));
  const second = await run(s.source, first.progress);
  assert.deepEqual(second.quotes, ['answer 2']);
  assert.equal(second.plan.coverage.skipped_files, 0);
});

test('the same entries in two copies of a session are delivered once, also when each copy holds more than the other', async t => {
  const s = await setup(t);
  await writeFile(join(s.day, name(ID)), session(ID, [turn(1), turn(2)]));
  await writeFile(join(s.archive, name(ID, '.jsonl.zst')), compress(session(ID, [turn(2), turn(3)])));
  const result = await run(s.source);
  assert.deepEqual(result.quotes, ['answer 1', 'answer 2', 'answer 3']);
  const waiting = await run(s.source, null, entry => entry.role === 'assistant' ? extractionPending : null);
  assert.equal(waiting.plan.pending.filter(item => item.reason === 'extraction_pending').length, 3, 'a waiting entry is listed once, not once per copy');
});

test('two files with one session id and no entry in common keep every entry of both', async t => {
  const s = await setup(t);
  await writeFile(join(s.archive, name(ID, '.jsonl.zst')), compress(session(ID, [turn(1), turn(2)])));
  await writeFile(join(s.archive, `rollout-2026-10-20T10-00-00-${ID}_b0f1c0de-0000-4000-8000-000000000009.jsonl`), session(ID, [turn(5), turn(6), turn(7)]));
  const result = await run(s.source);
  assert.deepEqual(result.quotes, ['answer 1', 'answer 2', 'answer 5', 'answer 6', 'answer 7']);
});

test('a checkpoint written before compressed files were read still recognises an in-place compression by content', async t => {
  const s = await setup(t);
  const file = join(s.day, name(ID));
  const text = session(ID, [turn(1), turn(2)]);
  await writeFile(file, text);
  const first = await run(s.source);
  const legacy = structuredClone(first.progress);
  for (const record of Object.values(legacy.files)) { delete record.disk_bytes; delete record.logical; delete record.settled; }
  await writeFile(join(s.day, name(ID, '.jsonl.zst')), compress(text));
  await unlink(file);
  const next = await run(s.source, legacy);
  assert.deepEqual(next.quotes, []);
  assert.deepEqual(next.codes, []);
  assert.equal(next.plan.coverage.moved_files.length, 1);
  for (const record of Object.values(next.progress.files)) assert.ok(record.logical && record.disk_bytes > 0, 'the record now carries what recognises it later');
});

test('an old checkpoint with no extra fields is accepted, new ones survive a JSON round trip, malformed ones are refused', async t => {
  const s = await setup(t);
  await writeFile(join(s.day, name(ID)), session(ID, [turn(1)]));
  const first = await run(s.source);
  const [record] = Object.values(first.progress.files);
  assert.deepEqual(Object.keys(record), ['content_version', 'bytes', 'read_offset', 'modified_at', 'disk_bytes', 'logical', 'settled']);
  const resumed = await run(s.source, JSON.parse(JSON.stringify(first.progress)), () => assert.fail('settled'));
  assert.deepEqual(resumed.progress, first.progress);
  for (const bad of [{ disk_bytes: -1 }, { logical: 'not-a-hash' }, { settled: false }, { other: 1 }]) {
    const broken = structuredClone(first.progress);
    Object.assign(Object.values(broken.files)[0], bad);
    await assert.rejects(capture({ source: s.source, device_id: 'device-a', authorize, observed_at: now, progress: broken, resolve: fact }), TypeError);
  }
});

test('an archive folder that disappears is a gap for its files, not a stop; one that points elsewhere stops the read', async t => {
  const s = await setup(t);
  await writeFile(join(s.day, name(ID)), session(ID, [turn(1)]));
  const other = 'b0f1c0de-0000-4000-8000-00000000000a';
  await writeFile(join(s.archive, name(other, '.jsonl.zst')), compress(session(other, [turn(2)])));
  const first = await run(s.source);
  assert.deepEqual(first.quotes, ['answer 1', 'answer 2']);
  await rm(s.archive, { recursive: true });
  const gone = await run(s.source, first.progress);
  assert.equal(gone.plan.coverage.status, 'partial');
  assert.deepEqual(gone.codes, ['previous_file_missing']);
  assert.deepEqual(gone.quotes, []);

  const elsewhere = join(s.base, 'elsewhere');
  await mkdir(elsewhere);
  await symlink(elsewhere, s.archive, process.platform === 'win32' ? 'junction' : 'dir');
  const redirected = await capture({ source: { ...s.source, extra_roots: [{ root: s.archive, canonical_root: join(s.base, 'archived_sessions') }] },
    device_id: 'device-a', authorize, observed_at: now, resolve: () => assert.fail('a redirected folder is not read') });
  assert.equal(redirected.coverage.code, 'source_location_changed');
});

test('a compressed session passes the permission gate about once per megabyte, not once per small decompressed piece', async t => {
  const s = await setup(t);
  const filler = 'x'.repeat(1024 * 1024);
  const rows = [JSON.stringify({ type: 'session_meta', timestamp: '2026-10-20T10:00:00.000Z', payload: { id: ID } })];
  for (let n = 0; n < 12; n += 1) rows.push(JSON.stringify({ type: 'response_item', timestamp: '2026-10-20T10:05:00.000Z', payload: { type: 'function_call_output', output: filler } }));
  const file = join(s.archive, name(ID, '.jsonl.zst'));
  await writeFile(file, compress(rows.join('\n') + '\n'));
  let checks = 0;
  const result = await capture({ source: s.source, device_id: 'device-a', observed_at: now, resolve: () => null,
    authorize: everyGate(async () => { checks += 1; return true; }) });
  assert.equal(result.coverage.status, 'ready');
  assert.ok(result.coverage.read_bytes > 12 * 1024 * 1024);
  assert.ok(checks >= 12 && checks <= 30, `Expected about one check per decompressed megabyte, got ${checks}`);
  let denied = 0;
  const stopped = await capture({ source: s.source, device_id: 'device-a', observed_at: now, resolve: () => null,
    authorize: everyGate(async () => ++denied < 5) });
  assert.equal(stopped.coverage.code, 'source_authorization_changed');
});

test('a file of many zstd frames is read to its last frame, and its small pieces still pass the gate about once per megabyte', async t => {
  const s = await setup(t);
  const row = n => JSON.stringify({ type: n === 0 ? 'session_meta' : 'response_item', timestamp: '2026-10-20T10:00:00.000Z',
    ...(n === 0 ? { payload: { id: ID } } : { payload: { type: 'function_call_output', output: 'y'.repeat(100 * 1024) } }) }) + '\n';
  // Forty frames of one row each: Node alone would stop after the first, and each frame comes back as its own, smaller piece.
  await writeFile(join(s.archive, name(ID, '.jsonl.zst')), Buffer.concat(Array.from({ length: 40 }, (_, n) => compress(row(n)))));
  let checks = 0;
  const result = await capture({ source: s.source, device_id: 'device-a', observed_at: now, resolve: () => null,
    authorize: everyGate(async () => { checks += 1; return true; }) });
  assert.equal(result.coverage.status, 'ready');
  assert.ok(result.coverage.read_bytes > 3.9 * 1000 * 1000);
  assert.ok(checks <= 12, `Expected about one check per decompressed megabyte, got ${checks}`);
});
