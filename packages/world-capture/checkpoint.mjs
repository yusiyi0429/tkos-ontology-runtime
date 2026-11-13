import { randomUUID } from 'node:crypto';
import { lstat, mkdir, readFile, realpath, rename, unlink, writeFile } from 'node:fs/promises';
import { dirname, isAbsolute } from 'node:path';
import { capture } from './index.mjs';
import { hash, sourceContext } from './contract.mjs';
import { finishRun, runAcknowledged, runSource } from './orchestration.mjs';
import { bounded } from './lease.mjs';

// Windows refuses to replace a file while another handle has it open (a reader of the same checkpoint, an antivirus or
// indexer scan) with EPERM, EACCES or EBUSY until that handle closes. Such a refusal is waited out for a bounded time;
// any other error, or one that lasts, is thrown as before.
const BUSY = new Set(['EPERM', 'EACCES', 'EBUSY']);
export async function renameOver(from, to, { attempts = 10, delay_ms = 10 } = {}) {
  for (let attempt = 1; ; attempt += 1) {
    try { return await rename(from, to); }
    catch (error) {
      if (!BUSY.has(error?.code) || attempt >= attempts) throw error;
      await new Promise(resolve => setTimeout(resolve, delay_ms * attempt));
    }
  }
}

// This file contains only necessary increments and operational metadata, never tokens.
export async function runStoredSource({ state_path, ...given }, callbacks) {
  // One lease for the whole run: the first check, the reading, any resend of an earlier plan, and the sending.
  const options = { ...given, authorize: bounded(given.authorize) };
  if (typeof state_path !== 'string' || !isAbsolute(state_path)) throw new TypeError('Use the component private state file.');
  const context = sourceContext(options.source);
  let allowed;
  try { allowed = await options.authorize({ ...context, stage: 'read' }); }
  catch { return { status: 'authorization_unavailable', progress: null }; }
  if (allowed !== true) return { status: 'permission_denied', progress: null };
  const sameLocation = await realpath(options.source.root).then(path => path === options.source.canonical_root, () => false);
  if (!sameLocation) return runSource(options, callbacks);
  // The first root alone names the checkpoint: folders read along with it (extra_roots) can come and go without
  // starting the source over.
  const sourceHash = hash(JSON.stringify({ ...context, root: options.source.root, canonical_root: options.source.canonical_root }));
  let state = { format: 'world-source-run-checkpoint/0.1', source_hash: sourceHash, progress: null, pending: null };
  try {
    const stat = await lstat(state_path);
    if (!stat.isFile() || stat.isSymbolicLink()) throw new TypeError('The component state must be a private regular file.');
    state = JSON.parse(await readFile(state_path, 'utf8'));
  } catch (error) { if (error.code !== 'ENOENT') throw error; }
  if (state?.format !== 'world-source-run-checkpoint/0.1' || state.source_hash !== sourceHash) {
    throw new TypeError('The checkpoint belongs to a different person, scope, device or source selection.');
  }
  const save = async () => {
    await mkdir(dirname(state_path), { recursive: true, mode: 0o700 });
    const temporary = `${state_path}.${randomUUID()}.tmp`;
    try {
      await writeFile(temporary, JSON.stringify(state), { flag: 'wx', mode: 0o600 });
      await renameOver(temporary, state_path);
    } finally {
      try { await unlink(temporary); } catch (error) { if (error.code !== 'ENOENT') throw error; }
    }
  };
  const commit = async (plan, delivery) => {
    if (delivery.progress) { state.progress = delivery.progress; state.pending = null; }
    else if (plan.batches.length === 0) state.pending = null;
    else state.pending = { phase: 'prepared', plan, run: null };
    await save();
  };
  const io = { ...callbacks, authorize: options.authorize,
    prepared: async (plan, run) => { state.pending = { phase: 'prepared', plan, run }; await save(); },
    reporting: async (plan, report, delivery) => { state.pending = { phase: 'report', plan, report, delivery }; await save(); },
    acknowledged: commit,
  };
  let recovered = null;
  if (state.pending?.phase === 'report') {
    const { plan, report, delivery } = state.pending;
    let stored;
    try { stored = (await callbacks.report(context.selection_id, report))?.run; } catch { /* Retry the original report on the next run. */ }
    if (!runAcknowledged(stored, context, report)) return { status: 'run_receipt_unknown', report, progress: null };
    await commit(plan, delivery);
    recovered = stored;
  }
  // A plan that was prepared, or whose replayed report shows its delivery did not finish, is sent again first.
  if (state.pending) {
    if (state.pending.phase !== 'prepared') throw new TypeError('The component checkpoint has an unknown phase.');
    const run = state.pending.run ?? { trigger: options.trigger, request_key: options.request_key, started_at: options.observed_at };
    const result = await finishRun(state.pending.plan, run, io);
    if (!result.progress) return result;
    recovered = result.run;
  }
  const plan = await capture({ ...options, progress: state.progress });
  const run = { trigger: options.trigger, request_key: recovered ? `source-run:${randomUUID()}` : options.request_key,
    started_at: options.observed_at };
  const result = await finishRun(plan, run, io);
  return { ...result, ...(recovered ? { recovered_run: recovered } : {}) };
}
