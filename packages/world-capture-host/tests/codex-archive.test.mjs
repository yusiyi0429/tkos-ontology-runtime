import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { appendFile, mkdir, readFile, realpath, rename, rm, unlink, writeFile } from 'node:fs/promises';
import { basename, join } from 'node:path';
import { test } from 'node:test';
import zlib from 'node:zlib';
import { CaptureHost, defaultLocations, readScope } from '../host.mjs';
import { fixture, until } from './fixture.mjs';

const LEASE = 30_000;

const codex = 'codex-rollout-jsonl/1';
const compress = text => zlib.zstdCompressSync(Buffer.from(text));
const items = f => f.batches.flatMap(batch => batch.increment.items);

// A session the way the fixture writes one: a session_meta row and one final answer.
const session = (f, id, turn) => JSON.stringify({ type: 'session_meta', payload: { id } }) + '\n' + f.record(turn);

async function idle(f) {
  await until(() => !f.host.busy);
  return f.host.view();
}

test('only Codex is read together with an archive, beside its sessions folder and under the same CODEX_HOME', () => {
  const [first, second] = defaultLocations({ home: '/home/member', env: {} });
  assert.deepEqual(first.also, [join('/home/member', '.codex', 'archived_sessions')]);
  assert.equal(second.also, undefined);
  assert.deepEqual(defaultLocations({ home: '/home/member', env: { CODEX_HOME: '/data/codex' } })[0].also, [join('/data/codex', 'archived_sessions')]);
});

test('the window learns only folder names and whether each exists, never a path', async t => {
  const f = await fixture(t, { archive: true });
  const present = (await f.host.refresh()).locations[0];
  const { scope, ...rest } = present;
  assert.deepEqual(rest, { format: codex, label: 'Codex', found: true,
    folders: [{ name: basename(f.local), found: true }, { name: 'archived_sessions', found: true }] });
  assert.match(scope, /下的 .+ 和 archived_sessions 两个文件夹，包括压缩过的 \.jsonl\.zst 会话文件）$/);
  assert.equal(JSON.stringify(present).includes(f.root), false);
  await rm(f.archived, { recursive: true });
  assert.deepEqual((await f.host.refresh()).locations[0].folders.map(folder => folder.found), [true, false]);
});

test('a default Codex location confirmed in words that name the archive reads the archive and compressed sessions too', async t => {
  const f = await fixture(t, { archive: true });
  await writeFile(join(f.archived, 'rollout-b.jsonl.zst'), compress(session(f, 'archived-session', 'turn-b')));
  await writeFile(join(f.archived, 'rollout-c.jsonl'), session(f, 'archived-plain-session', 'turn-c'));
  const view = await f.host.start();
  assert.equal(view.status, 'accepted');
  assert.equal(view.notice ?? null, null);
  assert.equal(items(f).length, 3, 'the selected folder, the compressed archive session and the plain archive session');
  assert.deepEqual(view.also_locations, [f.archived]);
  assert.equal(f.reports.at(-1).discovered_files, 3);
  assert.equal(f.reports.at(-1).issues.length, 0);
});

// A confirmation made by 0.1.4 or earlier never named the archive; it was shown a window that said only sessions.
test('a setting confirmed before the archive was read keeps reading its own folder, compressed files in it included, and not the archive', async t => {
  const f = await fixture(t, { archive: true, legacy: true });
  await writeFile(join(f.archived, 'rollout-b.jsonl.zst'), compress(session(f, 'archived-session', 'turn-b')));
  await writeFile(join(f.archived, 'rollout-c.jsonl'), session(f, 'archived-plain-session', 'turn-c'));
  await writeFile(join(f.local, 'rollout-d.jsonl.zst'), compress(session(f, 'packed-session', 'turn-d')));
  const view = await f.host.start();
  assert.equal(view.status, 'accepted', 'nothing is paused');
  assert.equal(view.enabled, true);
  assert.equal(view.notice ?? null, null);
  assert.deepEqual(view.also_locations, []);
  assert.equal(items(f).length, 2, 'the plain and the compressed session in the confirmed folder, none from the archive');
  assert.equal(f.reports.at(-1).discovered_files, 2);
  assert.equal(f.resolved(), 2);
  assert.deepEqual(view.archive_hint, { reads: basename(f.local), not_read: ['archived_sessions'] });
  await f.host.stop();
  assert.equal(JSON.parse(await readFile(join(f.directory, 'settings.json'), 'utf8')).selection_id, f.selection.selection_id, 'the setting is kept');
});

test('a confirmation that world returns without words covers no more than its first folder', async t => {
  const f = await fixture(t, { archive: true });
  delete f.selection.confirmation.text;
  await writeFile(join(f.archived, 'rollout-b.jsonl.zst'), compress(session(f, 'archived-session', 'turn-b')));
  const view = await f.host.start();
  assert.equal(view.status, 'accepted');
  assert.deepEqual(view.also_locations, []);
  assert.equal(items(f).length, 1);
});

test('the window says what an older setting does not read only while there is something to read, and not once the archive is covered', async t => {
  const legacy = await fixture(t, { archive: true, legacy: true });
  assert.deepEqual((await legacy.host.refresh()).archive_hint, { reads: basename(legacy.local), not_read: ['archived_sessions'] });
  await rm(legacy.archived, { recursive: true });
  assert.equal((await legacy.host.refresh()).archive_hint, null, 'no archive folder, nothing to say');
  const current = await fixture(t, { archive: true });
  assert.equal((await current.host.refresh()).archive_hint, null);
  const plain = await fixture(t);
  assert.equal((await plain.host.refresh()).archive_hint, null, 'a setting with no archive beside it');
});

// The window's step 3 on a host whose older setting is still in place: what world records for the new confirmation is
// what the setting is read back under.
async function reconfirm(f, { root }) {
  const sent = [];
  let chosen = null;
  Object.assign(f.connection, { targets: async () => [], selection: async id => id === chosen?.selection_id ? chosen : f.selection,
    prepare: async body => ({ status: 'source_choice_requires_confirmation', request: { choice: body.choice, digest: 'a'.repeat(64) } }),
    choose: async body => {
      sent.push(body);
      chosen = { ...f.selection, selection_id: randomUUID(), confirmation: body.confirmation,
        choice: { ...body.request.choice, history: { ...body.request.choice.history, start_at: '2026-01-01T00:00:00Z' } } };
      return chosen;
    },
    revoke: async () => {} });
  await f.host.refresh();
  const view = await f.host.setup({ format: codex, root, task_ids: [f.selection.choice.target_task_ids[0]], start_date: '2026-10-27',
    time_zone: 'Asia/Shanghai', workdays: [1, 2, 3] });
  return { view, text: sent[0].confirmation.text };
}

test('confirming again in step 3 records words that name the archive, and from then on the archive is read', async t => {
  const f = await fixture(t, { archive: true, legacy: true });
  await writeFile(join(f.archived, 'rollout-b.jsonl.zst'), compress(session(f, 'archived-session', 'turn-b')));
  await f.host.start();
  assert.equal(items(f).length, 1);
  const { view, text } = await reconfirm(f, { root: null });
  assert.match(text, /sessions 和 archived_sessions 两个文件夹|和 archived_sessions 两个文件夹/);
  assert.equal(view.status, 'accepted');
  assert.deepEqual(view.also_locations, [f.archived]);
  assert.equal(view.archive_hint, null);
  assert.equal(f.reports.at(-1).discovered_files, 2);
  await f.host.stop();
  const restarted = await CaptureHost.open({ directory: f.directory, version: '0.1.0', connection: f.connection, timing: f.timing,
    locations: f.host.locations });
  f.hosts.push(restarted);
  assert.deepEqual((await restarted.start()).also_locations, [f.archived], 'read back from the recorded words after a restart');
});

test('a folder picked with 「其他位置…」 is read alone even when it is the default sessions folder, and the words say so', async t => {
  const f = await fixture(t, { archive: true });
  await writeFile(join(f.archived, 'rollout-b.jsonl.zst'), compress(session(f, 'archived-session', 'turn-b')));
  const { view, text } = await reconfirm(f, { root: await realpath(f.local) });
  assert.match(text, /读取本机 Codex 会话（你选的那个文件夹，包括压缩过的 \.jsonl\.zst 会话文件），从/);
  assert.equal(text.includes('archived_sessions'), false);
  assert.equal(view.status, 'accepted');
  assert.deepEqual(view.also_locations, []);
  assert.equal(f.reports.at(-1).discovered_files, 1, 'the archive beside it is not read');
  assert.equal(view.archive_hint !== null, true, 'and the window says how to read it too');
});

test('what the window shows beside the button is the clause the confirmation carries, whether or not the archive folder exists yet', async t => {
  const f = await fixture(t, { archive: true });
  await rm(f.archived, { recursive: true });
  const view = await f.host.refresh();
  const [codexLocation] = view.locations;
  assert.equal(codexLocation.scope, readScope(codex, f.host.locations[0]));
  assert.match(codexLocation.scope, /archived_sessions 两个文件夹/);
  assert.deepEqual(codexLocation.folders.map(folder => folder.found), [true, false]);
  assert.equal(view.picked_scope[codex], readScope(codex, null));
  const { text } = await reconfirm(f, { root: null });
  assert.ok(text.includes(codexLocation.scope), 'the stored words carry the same clause');
  assert.equal(view.picked_scope['claude-session-jsonl/1'], '');
  // The archive appears later: the words already name it, so it is read from the next start on.
  await mkdir(f.archived);
  await writeFile(join(f.archived, 'rollout-b.jsonl.zst'), compress(session(f, 'archived-session', 'turn-b')));
  assert.deepEqual((await f.host.start()).also_locations, [f.archived]);
});

test('a round makes the same few requests to world whatever the size of the folders', async t => {
  const small = await fixture(t, { semantic: true, timing: { settle_ms: 20, gap_ms: 20 } });
  await small.host.start();
  const base = small.authorizations();
  const big = await fixture(t, { semantic: true, timing: { settle_ms: 20, gap_ms: 20 } });
  for (let n = 0; n < 30; n += 1) {
    const rows = [JSON.stringify({ type: 'session_meta', payload: { id: `bulk-${n}` } })];
    for (let turn = 0; turn < 100; turn += 1) rows.push(big.record(`bulk-${n}-${turn}`).trim());
    await writeFile(join(big.local, `rollout-bulk-${n}.jsonl`), rows.join('\n') + '\n');
  }
  const view = await big.host.start();
  assert.equal(view.status, 'accepted');
  assert.ok(big.batches.length >= 60, `Expected a large round, got ${big.batches.length} batches`);
  t.diagnostic(`world authorization checks: ${base} for a round of one entry, ${big.authorizations()} for a round of ${big.batches.length * 50} entries`);
  assert.ok(base <= 4, `A small round asked ${base} times`);
  assert.equal(big.authorizations(), base, 'a round of three thousand entries asks no more often than a round of one');
});

test('a revocation is seen once the lease is over, and not asked again before; stopping capture is seen at once', async t => {
  const f = await fixture(t, { timing: { settle_ms: 20, gap_ms: 20 } });
  t.mock.timers.enable({ apis: ['Date'], now: Date.now() });
  assert.equal((await f.host.start()).status, 'accepted');
  const asked = f.authorizations();
  f.revoke();
  await appendFile(f.file, f.record('inside-the-lease'));
  await f.host.run('manual_retry');
  assert.equal(f.authorizations(), asked, 'no request to world while the lease holds');
  t.mock.timers.tick(LEASE - 1);
  await f.host.run('manual_retry');
  assert.equal(f.authorizations(), asked);
  assert.equal(f.host.view().enabled, true);
  t.mock.timers.tick(1);
  await appendFile(f.file, f.record('after-the-lease'));
  await f.host.run('manual_retry');
  assert.equal(f.host.view().enabled, false);
  assert.equal(f.host.view().status, 'permission_denied');
  assert.equal(f.authorizations(), asked + 1, 'one request found it');
  const sent = f.batches.length;
  await f.host.run('manual_retry');
  assert.equal(f.batches.length, sent, 'nothing more is sent');
});

test('stopping capture does not wait for the lease', async t => {
  const f = await fixture(t, { timing: { settle_ms: 20, gap_ms: 20 } });
  await f.host.start();
  const context = { ...f.host.source, stage: 'read' };
  assert.equal(await f.host.authorize(context), true);
  await f.host.stop();
  assert.equal(await f.host.authorize(context), false);
  await f.host.start();
  assert.equal(await f.host.authorize(context), true);
});

test('a folder the person picked is read alone, even with an archive beside the default one', async t => {
  const f = await fixture(t, { archive: true });
  await f.host.stop();
  await writeFile(join(f.archived, 'rollout-b.jsonl.zst'), compress(session(f, 'archived-session', 'turn-b')));
  const host = await CaptureHost.open({ directory: f.directory, version: '0.1.0', connection: f.connection,
    locations: [{ format: codex, path: join(f.root, 'the-default-sessions'), also: [f.archived] }] });
  f.hosts.push(host);
  const view = await host.start();
  assert.equal(view.status, 'accepted');
  assert.deepEqual(view.also_locations, []);
  assert.equal(items(f).length, 1);
  assert.equal(f.reports.at(-1).discovered_files, 1);
});

test('a session compressed in place and then archived is neither sent again nor reported as missing', async t => {
  const f = await fixture(t, { archive: true });
  await f.host.start();
  assert.equal(items(f).length, 1);
  const text = await readFile(f.file, 'utf8');
  const packed = join(f.local, 'session.jsonl.zst');
  await writeFile(packed, compress(text));
  await unlink(f.file);
  await f.host.run('manual_retry');
  let view = await idle(f);
  assert.equal(view.status, 'accepted');
  assert.equal(items(f).length, 1, 'compressing sends nothing again');
  assert.equal(f.reports.at(-1).issues.length, 0);
  await rename(packed, join(f.archived, 'session.jsonl.zst'));
  await f.host.run('manual_retry');
  view = await idle(f);
  assert.equal(view.status, 'accepted');
  assert.equal(items(f).length, 1, 'archiving sends nothing again');
  assert.equal(f.reports.at(-1).issues.length, 0);
  assert.equal(f.reports.at(-1).planned_batches, 0);
  // More of the same session written after the move arrives once.
  const bigger = text + f.record('turn-later');
  await unlink(join(f.archived, 'session.jsonl.zst'));
  await writeFile(join(f.archived, 'session.jsonl.zst'), compress(bigger));
  await f.host.run('manual_retry');
  await idle(f);
  assert.equal(items(f).length, 2);
});

test('an entry still waiting for its Agent keeps its place and waiting time when its file is compressed and archived', async t => {
  const f = await fixture(t, { semantic: false, archive: true });
  await f.host.start();
  const queue = async () => JSON.parse(await readFile(join(f.directory, `extraction-${f.selection.selection_id}.json`), 'utf8')).pending;
  const [before] = await queue();
  assert.ok(before);
  const text = await readFile(f.file, 'utf8');
  await writeFile(join(f.archived, 'session.jsonl.zst'), compress(text));
  await unlink(f.file);
  await f.host.run('manual_retry');
  await idle(f);
  const after = await queue();
  assert.equal(after.length, 1, 'one waiting entry, not one for the old file and one for the new');
  assert.notEqual(after[0].file_id, before.file_id);
  assert.deepEqual({ ...after[0], file_id: before.file_id }, before);
  assert.equal(f.host.view().extraction.pending, 1);
  assert.equal(f.reports.at(-1).issues.some(issue => issue.code === 'previous_file_missing'), false);
});

// The window's own confirmation as world receives it, for each kind of location.
async function confirmed(f, { root, locations, format = codex }) {
  const sent = [];
  let chosen = null;
  const connection = { ...f.connection, targets: async () => [], selection: async id => id === chosen?.selection_id ? chosen : f.selection,
    prepare: async body => ({ status: 'source_choice_requires_confirmation', request: { choice: body.choice, digest: 'a'.repeat(64) } }),
    choose: async body => {
      sent.push(body);
      chosen = { ...f.selection, selection_id: randomUUID(), confirmation: body.confirmation,
        choice: { ...body.request.choice, history: { ...body.request.choice.history, start_at: '2026-01-01T00:00:00Z' } } };
      return chosen;
    },
    revoke: async () => {} };
  const host = await CaptureHost.open({ directory: join(f.root, `private-${randomUUID()}`), version: '0.1.0', connection, locations });
  f.hosts.push(host);
  await host.refresh();
  await host.setup({ format, root, task_ids: [f.selection.choice.target_task_ids[0]], start_date: '2026-10-27', time_zone: 'Asia/Shanghai', workdays: [1, 2, 3] });
  return sent[0].confirmation.text;
}

test('the confirmation names the Codex folders it reads and that compressed files count, without the person\'s own paths', async t => {
  const f = await fixture(t, { archive: true });
  const sessions = join(f.root, 'sessions');
  await mkdir(sessions);
  const locations = [{ format: codex, path: sessions, also: [f.archived] }];
  const standard = await confirmed(f, { root: null, locations });
  assert.match(standard, /^在 World Capture 窗口点了「确认并开始采集」：读取本机 Codex 会话（Codex 数据目录（\$CODEX_HOME，默认 ~\/\.codex）下的 sessions 和 archived_sessions 两个文件夹，包括压缩过的 \.jsonl\.zst 会话文件），从 2026-10-27 起/);
  const picked = await confirmed(f, { root: f.local, locations });
  assert.match(picked, /读取本机 Codex 会话（你选的那个文件夹，包括压缩过的 \.jsonl\.zst 会话文件），从/);
  const alone = await confirmed(f, { root: null, locations: [{ format: codex, path: sessions }] });
  assert.match(alone, /下的 sessions 文件夹，包括压缩过的/);
  for (const text of [standard, picked, alone]) assert.equal(text.includes(f.root), false);
});

test('Claude Code keeps the confirmation it always had', async t => {
  const f = await fixture(t);
  const projects = join(f.root, 'projects');
  await mkdir(projects);
  const text = await confirmed(f, { root: null, format: 'claude-session-jsonl/1', locations: [{ format: 'claude-session-jsonl/1', path: projects }] });
  assert.match(text, /读取本机 Claude Code 会话，从 2026-10-27 起把必要进展送到/);
});
