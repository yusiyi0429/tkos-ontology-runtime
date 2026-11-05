import assert from 'node:assert/strict';
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { LEASE_MS, capture, deliver, extractionPending, leased, prepareSourceLocation } from '../index.mjs';
import { bounded } from '../lease.mjs';
import { runSource, watchSource } from '../orchestration.mjs';
import { runStoredSource } from '../checkpoint.mjs';

const target = '1d067f23-0dc5-4c36-b50f-c094c8b1e481@1';
const observed = '2026-11-01T00:00:00Z';
const ID = n => `b0f1c0de-0000-4000-8000-${String(n).padStart(12, '0')}`;

// A clock the test moves by hand, in place of waiting out the lease.
const clock = (start = 1_000_000) => {
  const time = { at: start, now: () => time.at };
  return time;
};

test('the lease is thirty seconds', () => {
  assert.equal(LEASE_MS, 30_000);
});

test('a positive answer is kept for the lease and asked again once it is over', async () => {
  const time = clock();
  let asked = 0;
  const check = leased(async () => { asked += 1; return true; }, { ttl_ms: 1000, now: time.now });
  for (let n = 0; n < 50; n += 1) assert.equal(await check({ stage: 'read' }), true);
  assert.equal(asked, 1);
  time.at += 999;
  assert.equal(await check({ stage: 'read' }), true);
  assert.equal(asked, 1);
  time.at += 1;
  assert.equal(await check({ stage: 'read' }), true);
  assert.equal(asked, 2);
});

test('the lease is counted from when the check started, so a slow check is not trusted for longer', async () => {
  const time = clock();
  let asked = 0;
  let answer;
  const check = leased(() => { asked += 1; return new Promise(resolve => { answer = resolve; }); }, { ttl_ms: 1000, now: time.now });
  const first = check({ stage: 'read' });
  time.at += 900;
  answer(true);
  assert.equal(await first, true);
  time.at += 99;
  assert.equal(await check({ stage: 'read' }), true);
  assert.equal(asked, 1);
  time.at += 1;
  const second = check({ stage: 'read' });
  answer(true);
  assert.equal(await second, true);
  assert.equal(asked, 2, 'a thousand milliseconds after the check began, although it ended only a hundred ago');
});

test('a refusal, a failed check and a clock that moved backwards are never kept', async () => {
  const time = clock();
  const answers = [false, true, new Error('offline'), true, true];
  let asked = 0;
  const check = leased(async () => { asked += 1; const next = answers.shift(); if (next instanceof Error) throw next; return next; }, { ttl_ms: 1000, now: time.now });
  assert.equal(await check({ stage: 'read' }), false);
  assert.equal(await check({ stage: 'read' }), true);
  time.at += 1000;
  await assert.rejects(check({ stage: 'read' }), /offline/);
  assert.equal(await check({ stage: 'read' }), true);
  assert.equal(asked, 4);
  time.at -= 5000;
  assert.equal(await check({ stage: 'read' }), true);
  assert.equal(asked, 5, 'an answer from the future is no answer');
});

test('callers that arrive during a check share it, and each stage has its own lease', async () => {
  let asked = 0;
  let answer;
  const check = leased(() => { asked += 1; return new Promise(resolve => { answer = resolve; }); });
  const together = [check({ stage: 'read' }), check({ stage: 'read' }), check({ stage: 'read' })];
  answer(true);
  assert.deepEqual(await Promise.all(together), [true, true, true]);
  assert.equal(asked, 1);
  const transfer = check({ stage: 'transfer' });
  answer(true);
  assert.equal(await transfer, true);
  assert.equal(asked, 2);
});

test('a lease of no length asks every time; a function that vouches for its own age is not leased again', async () => {
  let asked = 0;
  const every = leased(async () => { asked += 1; return true; }, { ttl_ms: 0 });
  await every({}); await every({}); await every({});
  assert.equal(asked, 3);
  assert.equal(bounded(every), every);
  const own = Object.assign(async () => true, { max_age_ms: LEASE_MS });
  assert.equal(bounded(own), own);
  const plain = async () => true;
  assert.notEqual(bounded(plain), plain);
  const slow = Object.assign(async () => true, { max_age_ms: LEASE_MS * 2 });
  assert.notEqual(bounded(slow), slow, 'an answer allowed to be older than the lease is leased shorter');
  assert.equal(bounded(undefined), undefined);
});

// Thirty session files of two hundred turns each, all of them waiting for their Agent: 12000 entries to look at.
async function sessions(t, { files = 30, turns = 200 } = {}) {
  const root = await mkdtemp(join(tmpdir(), 'world-capture-lease-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  await mkdir(join(root, '2026/10/20'), { recursive: true });
  for (let file = 1; file <= files; file += 1) {
    const rows = [{ type: 'session_meta', timestamp: '2026-10-20T10:00:00.000Z', payload: { id: ID(file) } }];
    for (let turn = 1; turn <= turns; turn += 1) {
      const at = new Date(Date.UTC(2026, 9, 20, 10, 0, turn)).toISOString();
      rows.push({ type: 'event_msg', timestamp: at, payload: { type: 'user_message', message: `request ${file}.${turn}` } },
        { type: 'event_msg', timestamp: at, payload: { type: 'task_complete', turn_id: `turn-${file}-${turn}`, last_agent_message: `answer ${file}.${turn}` } });
    }
    await writeFile(join(root, `2026/10/20/rollout-2026-10-20T10-00-00-${ID(file)}.jsonl`), rows.map(row => JSON.stringify(row)).join('\n') + '\n');
  }
  const source = { source_id: 'work-source-1', device_id: 'device-a', ...await prepareSourceLocation(root), format: 'codex-rollout-jsonl/1',
    selection_id: '6cbeb7c9-5887-4af7-99c3-ab7aac2335fb', selection_version: 1, history: { from: '2026-10-01T00:00:00Z', to: null },
    binding: { scope_id: 'db545d32-b2ba-4874-a2a0-fb0e52b5df42', principal_id: '4e3cdb8b-91a6-402e-8a33-26ad47d29592' } };
  return { root, source };
}

const fact = entry => entry.role === 'assistant' ? { classification: 'fact', target_ref: target, field_key: 'state.progress',
  quote: entry.text, value: 'synthetic', occurred_at: entry.reported_at } : null;

test('a round over thirty files of two hundred turns, all waiting, makes the same few permission checks as one over a single turn', async t => {
  const big = await sessions(t);
  const small = await sessions(t, { files: 1, turns: 1 });
  const count = async source => {
    const stages = [];
    const plan = await capture({ source, device_id: 'device-a', observed_at: observed, resolve: () => extractionPending,
      authorize: async context => { stages.push(context.stage); return true; } });
    return { plan, stages };
  };
  const many = await count(big.source);
  const few = await count(small.source);
  assert.ok(many.plan.pending.length >= 6000, `Expected thousands of waiting entries, got ${many.plan.pending.length}`);
  assert.equal(many.plan.coverage.read_files, 30);
  assert.deepEqual(many.stages, ['read']);
  assert.deepEqual(few.stages, ['read']);
});

test('a whole run, reading thirty files, extracting and sending, makes a few permission checks whatever the number of entries', async t => {
  const big = await sessions(t);
  const stages = [];
  const authorize = async context => { stages.push(context.stage); return true; };
  const received = [];
  const run = await runSource({ source: big.source, device_id: 'device-a', observed_at: observed, trigger: 'source_change',
    request_key: 'run-key-0123456789', authorize, resolve: fact }, { now: () => observed,
    receive: async batch => { received.push(batch); return { accepted: true, import_ids: [`import-${received.length}`] }; },
    report: async (id, body) => ({ run: { ...body, selection_id: id, binding: big.source.binding } }) });
  assert.equal(run.status, 'accepted');
  assert.ok(received.length >= 100, `Expected over a hundred batches, got ${received.length}`);
  assert.deepEqual(stages.toSorted(), ['read', 'transfer']);
});

test('a stored run asks once for reading and once for sending, however many entries and files it passes', async t => {
  const big = await sessions(t, { files: 10, turns: 100 });
  const state = join(big.root, '..', `state-${Date.now()}.json`);
  t.after(() => rm(state, { force: true }));
  const stages = [];
  const result = await runStoredSource({ state_path: state, source: big.source, device_id: 'device-a', observed_at: observed, trigger: 'source_change',
    request_key: 'run-key-0123456789', authorize: async context => { stages.push(context.stage); return true; }, resolve: fact },
  { now: () => observed, receive: async () => ({ accepted: true, import_ids: [] }),
    report: async (id, body) => ({ run: { ...body, selection_id: id, binding: big.source.binding } }) });
  assert.equal(result.status, 'accepted');
  assert.deepEqual(stages.toSorted(), ['read', 'transfer']);
});

test('after a revocation the read stops at the first gate past the lease, before the Agent is asked about another entry', async t => {
  const big = await sessions(t, { files: 5, turns: 20 });
  t.mock.timers.enable({ apis: ['Date'], now: 1_000_000 });
  let allowed = true;
  let checks = 0;
  const asked = [];
  const result = await capture({ source: big.source, device_id: 'device-a', observed_at: observed,
    authorize: async () => { checks += 1; return allowed; },
    resolve: entry => {
      asked.push(entry.text);
      if (asked.length === 10) allowed = false;
      // Inside the lease the revocation is not seen yet; once the lease is over the next gate sees it.
      if (asked.length === 20) t.mock.timers.tick(LEASE_MS - 1);
      if (asked.length === 25) t.mock.timers.tick(1);
      return null;
    } });
  assert.equal(result.coverage.code, 'source_authorization_changed');
  assert.equal(result.coverage.status, 'permission_denied');
  assert.equal(asked.length, 25, 'the entries between the revocation and the end of the lease were still handled, none after');
  assert.equal(checks, 2);
  assert.deepEqual(result.batches, []);
});

test('a transfer stops before the next batch once the lease is over, and nothing further is sent', async t => {
  const big = await sessions(t, { files: 3, turns: 60 });
  t.mock.timers.enable({ apis: ['Date'], now: 1_000_000 });
  const plan = await capture({ source: big.source, device_id: 'device-a', observed_at: observed, resolve: fact, authorize: async () => true });
  assert.ok(plan.batches.length >= 3);
  let allowed = true;
  const sent = [];
  const result = await deliver(plan, { authorize: async () => allowed, receive: async batch => {
    sent.push(batch);
    if (sent.length === 1) allowed = false;
    if (sent.length === 2) t.mock.timers.tick(LEASE_MS);
    return { accepted: true };
  } });
  assert.equal(result.status, 'permission_denied');
  assert.equal(sent.length, 2, 'the batch after the first is still inside the lease, the third is not sent');
  assert.equal(result.progress, null);
});

test('events in a burst start one round, and the next round waits for the gap after the last one ended', async t => {
  const big = await sessions(t, { files: 1, turns: 1 });
  const { appendFile } = await import('node:fs/promises');
  const file = join(big.root, '2026/10/20', `rollout-2026-10-20T10-00-00-${ID(1)}.jsonl`);
  const rounds = [];
  let release;
  const watcher = await watchSource({ source: big.source, authorize: async () => true, settle_ms: 100, gap_ms: 600,
    onError: error => assert.fail(error.code),
    onChange: () => new Promise(resolve => { rounds.push({ start: Date.now() }); release = () => { rounds.at(-1).end = Date.now(); resolve(); }; }) });
  t.after(() => watcher.close());
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  for (let n = 0; n < 20; n += 1) { await appendFile(file, '\n'); await wait(5); }
  await wait(250);
  assert.equal(rounds.length, 1, 'twenty writes are one change');
  // While the round runs, more writes arrive; the round has to end and the gap pass before another starts.
  for (let n = 0; n < 20; n += 1) { await appendFile(file, '\n'); await wait(5); }
  await wait(150);
  assert.equal(rounds.length, 1, 'no second round while one is running');
  release();
  await wait(200);
  assert.equal(rounds.length, 1, 'not right after the round ended');
  while (rounds.length < 2) await wait(20);
  const waited = rounds[1].start - rounds[0].end;
  const needed = Math.max(600, 2 * (rounds[0].end - rounds[0].start));
  assert.ok(waited >= needed - 10, `Expected at least ${needed} ms between rounds, got ${waited} ms`);
  release();
  await wait(100);
  assert.equal(rounds.length, 2, 'no writes since: no third round');
});

test('a round that takes long is followed by a longer wait, so rounds take at most a third of the time', async t => {
  const big = await sessions(t, { files: 1, turns: 1 });
  const { appendFile } = await import('node:fs/promises');
  const file = join(big.root, '2026/10/20', `rollout-2026-10-20T10-00-00-${ID(1)}.jsonl`);
  const starts = [];
  const ends = [];
  const watcher = await watchSource({ source: big.source, authorize: async () => true, settle_ms: 30, gap_ms: 50,
    onError: error => assert.fail(error.code),
    onChange: async () => { starts.push(Date.now()); await new Promise(resolve => setTimeout(resolve, 300)); ends.push(Date.now()); } });
  t.after(() => watcher.close());
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const writing = setInterval(() => { void appendFile(file, '\n').catch(() => {}); }, 20);
  t.after(() => clearInterval(writing));
  while (starts.length < 2) await wait(20);
  assert.ok(starts[1] - ends[0] >= 590, `Expected twice the 300 ms round, got ${starts[1] - ends[0]} ms`);
});

test('closing a watcher cancels the round it was about to start', async t => {
  const big = await sessions(t, { files: 1, turns: 1 });
  const { appendFile } = await import('node:fs/promises');
  let rounds = 0;
  const watcher = await watchSource({ source: big.source, authorize: async () => true, settle_ms: 100, gap_ms: 100,
    onError: error => assert.fail(error.code), onChange: () => { rounds += 1; } });
  await appendFile(join(big.root, '2026/10/20', `rollout-2026-10-20T10-00-00-${ID(1)}.jsonl`), '\n');
  watcher.close();
  await new Promise(resolve => setTimeout(resolve, 300));
  assert.equal(rounds, 0);
});
