import { watch } from 'node:fs';
import { realpath } from 'node:fs/promises';
import { capture, deliver } from './index.mjs';
import { identifier, sourceContext, utc } from './contract.mjs';
import { bounded } from './lease.mjs';

// The managed component owns scheduling, authentication and durable progress.
export async function runSource({ trigger, request_key, ...given }, { receive, report, now = () => new Date().toISOString() }) {
  // One lease for the reading and the sending of this run.
  const captureOptions = { ...given, authorize: bounded(given.authorize) };
  const plan = await capture(captureOptions);
  return finishRun(plan, { trigger, request_key, started_at: captureOptions.observed_at }, { authorize: captureOptions.authorize, receive, report, now });
}

export function runAcknowledged(stored, context, report) {
  return stored?.request_key === report.request_key && stored.selection_id === context.selection_id
    && stored.selection_version === context.selection_version
    && stored.binding?.scope_id === context.binding.scope_id && stored.binding?.principal_id === context.binding.principal_id;
}

// Checkpoint hooks are owned by the private file runner, not a second executor.
export async function finishRun(plan, { trigger, request_key, started_at }, { authorize, receive, report,
  now = () => new Date().toISOString(), prepared, reporting, acknowledged }) {
  if (!['source_change', 'end_of_day', 'manual_retry'].includes(trigger)
    || !identifier(request_key) || request_key.length < 16 || request_key.length > 128
    || typeof report !== 'function') throw new TypeError('Use one explicit source run and a durable operational reporter.');
  if (prepared) await prepared(plan, { trigger, request_key, started_at });
  const imports = new Set();
  const delivery = await deliver(plan, { authorize, receive: async batch => {
    const receipt = await receive(batch);
    if (receipt?.accepted === true && Array.isArray(receipt.import_ids)) {
      for (const id of receipt.import_ids) imports.add(id);
    }
    return receipt;
  } });
  const coverage = plan.coverage;
  const observation = {
    request_key, selection_version: plan.context.selection_version, trigger,
    observed_at: coverage.checked_at, started_at: utc(started_at), finished_at: utc(now()),
    coverage_status: coverage.status, coverage_code: coverage.code,
    discovered_files: coverage.discovered_files, read_files: coverage.read_files, read_bytes: coverage.read_bytes,
    issue_count: coverage.issues.length,
    issues: coverage.issues.slice(0, 200).map(({ code, file_id, line }) => ({ code, ...(file_id ? { file_id } : {}), ...(line ? { line } : {}) })),
    pending_count: plan.pending.length,
    pending: plan.pending.slice(0, 200).map(({ item_id, reason, item_version }) => ({ item_id, reason,
      ...(reason === 'extraction_pending' ? { item_version } : {}) })),
    planned_batches: plan.batches.length, accepted_batches: delivery.accepted_batches,
    delivery_status: delivery.status, import_count: imports.size, import_ids: [...imports].slice(0, 1000),
  };
  if (reporting) await reporting(plan, observation, delivery);
  let stored;
  try { stored = (await report(plan.context.selection_id, observation))?.run; }
  catch { /* Replay this exact operational report; Source import receipts remain authoritative. */ }
  const accepted = runAcknowledged(stored, plan.context, observation);
  if (accepted && acknowledged) await acknowledged(plan, delivery);
  return { status: accepted ? delivery.status : 'run_receipt_unknown', run: accepted ? stored : null,
    report: observation, coverage, pending: plan.pending, progress: accepted ? delivery.progress : null };
}

// A burst of file events is one change: the round starts SETTLE_MS after the first event (later events join it; it does not
// wait for the files to go quiet), and never sooner than
// GAP_MS after the previous round ended, or twice as long as that round took if it took longer, so that at most a third
// of the time goes on rounds. A Codex session that is being written to would otherwise start a round, and read its whole
// growing file again (measured on a real ~/.codex: several gigabytes decompressed, 9 to 15 seconds), as fast as rounds
// can finish.
export const SETTLE_MS = 2000;
export const GAP_MS = 10_000;

// Native install/login and the end-of-day clock belong to the platform component.
export async function watchSource({ source, authorize, onChange, onError, settle_ms = SETTLE_MS, gap_ms = GAP_MS }) {
  const context = sourceContext(source);
  const lease = bounded(authorize);
  if (typeof onChange !== 'function' || typeof onError !== 'function'
    || await lease({ ...context, stage: 'read' }) !== true) throw new TypeError('Select an authorized source before watching it.');
  if (typeof source.canonical_root !== 'string' || await realpath(source.root) !== source.canonical_root) {
    throw new TypeError('The selected actual source location changed.');
  }
  let closed = false;
  let running = false;
  let changed = false;
  let timer = null;
  let endedAt = -Infinity;
  let took = 0;
  const schedule = () => {
    if (closed || running || timer || !changed) return;
    timer = setTimeout(() => { timer = null; void drain(); }, Math.max(settle_ms, endedAt + Math.max(gap_ms, 2 * took) - Date.now()));
    timer.unref();
  };
  const changing = () => {
    changed = true;
    schedule();
  };
  const drain = async () => {
    if (running || closed || !changed) return;
    running = true;
    const began = Date.now();
    try {
      changed = false;
      let allowed;
      try { allowed = await lease({ ...context, stage: 'read' }); }
      catch {
        closed = true;
        closeAll();
        onError({ code: 'authorization_unavailable', handler: { role: 'component_maintainer' } });
        return;
      }
      if (allowed !== true) {
        closed = true;
        closeAll();
        onError({ code: 'source_authorization_changed', handler: { role: 'current_person', principal_id: context.binding.principal_id } });
        return;
      }
      if (await realpath(source.root) !== source.canonical_root) {
        closed = true;
        closeAll();
        onError({ code: 'source_location_changed', handler: { role: 'current_person', principal_id: context.binding.principal_id } });
        return;
      }
      await onChange();
    } catch {
      onError({ code: 'source_change_processing_failed', handler: { role: 'component_maintainer' } });
    } finally {
      running = false;
      endedAt = Date.now();
      took = endedAt - began;
      schedule();
    }
  };
  const watcher = watch(source.canonical_root, { recursive: true }, changing);
  // Folders read along with the source: losing one only ends watching it; the next run reports what became unreadable.
  const alsoWatched = (source.extra_roots ?? []).flatMap(extra => {
    try {
      const also = watch(extra.canonical_root, { recursive: true }, changing);
      also.on('error', () => also.close());
      return [also];
    } catch { return []; }
  });
  const closeAll = () => {
    clearTimeout(timer);
    timer = null;
    watcher.close();
    for (const also of alsoWatched) also.close();
  };
  watcher.on('error', () => {
    closed = true;
    closeAll();
    onError({ code: 'selected_location_unavailable', handler: { role: 'component_maintainer' } });
  });
  return { close() { closed = true; closeAll(); } };
}
