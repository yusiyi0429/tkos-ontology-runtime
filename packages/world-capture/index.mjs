import { createReadStream } from 'node:fs';
import { lstat, open, readdir, realpath } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { basename, isAbsolute, join, relative, sep } from 'node:path';
// The default export, so a Node without zstd (before 22.15) still loads this file and only fails on a .zst file.
import zlib from 'node:zlib';
import { defaultRegistry } from './adapters.mjs';
import { zstdFrames } from './zstd.mjs';
import { batchCopy, before, hash, itemBody, progressCopy, sourceContext, utc } from './contract.mjs';
import { bounded } from './lease.mjs';

export { AdapterRegistry, defaultRegistry } from './adapters.mjs';
export { LEASE_MS, leased } from './lease.mjs';
export { itemBody } from './contract.mjs';
export { selectedHistoryMatches, selectedSource } from './history.mjs';

const problems = {
  semantic_unknown: '需在来源端明确这一变化的业务含义。', target_unknown: '需由本人明确获准的目标与版本。',
  time_unknown: '来源缺少可靠时点，不能用文件时间或处理时间补作事实时间。',
  field_unknown: '需明确这一变化应归到哪个实际内容位置。', source_incomplete: '必要依据尚不完整，保留来源核对。',
  extraction_pending: '等待原来源 Agent 在线提炼这项变化；原文仍留在本机来源。',
};

// Returned by resolve while the entry waits for its original Agent; the version stays unclaimed.
export const extractionPending = Symbol('world-capture.extraction-pending');

const coverageMessages = {
  no_new_content: '已覆盖所选来源，未发现新的可处理消息。', no_business_increment: '已检查新消息，没有需要传递的业务增量。',
  increment_ready: '必要增量已准备，尚需接收端归位与真实结果核验。', coverage_incomplete: '部分来源尚未覆盖，不能据此判断没有工作变化。',
  source_authorization_changed: '当前来源或角色授权已撤销，停止新读取和待执行传递。', authorization_unavailable: '当前授权无法核实，停止读取或传递并等待恢复。',
  device_reselection_required: '新设备需重新选择实际来源位置。', progress_selection_mismatch: '原处理进度不属于当前本人、公司、设备或来源选择。',
  format_not_connected: '该格式尚未接通，不能声称已覆盖。', format_not_recognized: '所选文件无法按已声明格式识别。',
  selected_location_unavailable: '所选本机位置当前不可达，来源覆盖未知。', no_matching_files: '所选位置未发现匹配材料，不能判断没有工作变化。',
  symlink_not_selected: '未读取符号链接指向的额外位置。', read_failed: '来源读取失败，等待组件维护方恢复。',
  parse_failed: '来源解析失败，保留缺口并等待组件维护方处理。', incomplete_tail: '来源末行尚未写完整，等待原来源继续完成。',
  incomplete_turn: '来源消息流尚未完成，等待原来源继续完成。', report_time_unknown: problems.time_unknown,
  future_report_time: '来源报告时刻晚于本次观察，需核对来源时间。', invalid_increment: '提炼结果不符合必要增量契约，未传递原文或越界字段。',
  extraction_failed: '本机提炼失败，原始材料留源，等待组件维护方处理。', previous_file_missing: '曾覆盖的材料不在当前所选位置，保留覆盖缺口。',
  invalid_adapter_result: '适配器没有返回完整且有效的来源读取结果，等待组件维护方修复。',
  source_location_changed: '来源实际位置与已选绑定不符，停止读取并等待本人重新选择。',
  extraction_pending: '有变化等待原来源 Agent 在线提炼；Agent 关闭期间保留覆盖缺口，不能据此判断没有工作。',
};

export async function prepareSourceLocation(root) {
  if (typeof root !== 'string' || !isAbsolute(root)) throw new TypeError('Select an absolute local source location.');
  return { root, canonical_root: await realpath(root) };
}

async function selectedPath(path, canonicalRoot) {
  const actual = await realpath(path);
  const distance = relative(canonicalRoot, actual);
  if (isAbsolute(distance) || distance === '..' || distance.startsWith(`..${sep}`)) throw new Error('capture_location_changed');
  return actual;
}

async function discover(path, suffixes, issues, canonicalRoot) {
  const root = await selectedPath(path, canonicalRoot);
  const stat = await lstat(root);
  if (stat.isSymbolicLink()) { issues.push({ code: 'symlink_not_selected' }); return []; }
  if (stat.isFile()) return suffixes.some(s => root.endsWith(s)) ? [root] : [];
  const files = [];
  for (const entry of (await readdir(root, { withFileTypes: true })).sort((a, b) => a.name.localeCompare(b.name))) {
    const path = join(root, entry.name);
    if (entry.isSymbolicLink()) issues.push({ code: 'symlink_not_selected' });
    else if (entry.isDirectory()) files.push(...await discover(path, suffixes, issues, canonicalRoot));
    else if (entry.isFile() && suffixes.some(s => entry.name.endsWith(s))) files.push(path);
  }
  return files;
}

function decodeRow(bytes, line, issues, tail = false) {
  let value;
  try { value = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes)); }
  catch { issues.push({ code: tail ? 'incomplete_tail' : 'parse_failed', line }); return null; }
  if (!value || typeof value !== 'object' || Array.isArray(value)) { issues.push({ code: 'parse_failed', line }); return null; }
  return { value, line };
}

const BLOCK = 1024 * 1024;

// The bytes of a file as its format defines them. A .zst file is decompressed as a stream, frame by frame (see zstd.mjs),
// so a session of several gigabytes stays a few blocks in memory, and the digest and offsets below are those of the
// decompressed content.
async function* contents(path) {
  if (!path.endsWith('.zst')) { yield* createReadStream(path, { highWaterMark: BLOCK }); return; }
  if (typeof zlib.createZstdDecompress !== 'function') throw new Error('zstd_unavailable');
  const handle = await open(path, 'r');
  let stored = null;
  let decoded = null;
  try {
    // The same descriptor throughout, and only the frames that were checked, so a file that grows meanwhile is not half read.
    const frames = await zstdFrames(handle, (await handle.stat()).size);
    for (const [start, end] of frames) {
      stored = handle.createReadStream({ start, end: end - 1, highWaterMark: BLOCK, autoClose: false });
      decoded = zlib.createZstdDecompress({ chunkSize: BLOCK });
      stored.on('error', error => decoded.destroy(error));
      stored.pipe(decoded);
      yield* decoded;
    }
  } finally {
    stored?.destroy();
    decoded?.destroy();
    await handle.close().catch(() => {});
  }
}

// What a file is called apart from how it is stored, so a session compressed in place or moved into an archive is
// still recognised as the file that was read before. Two storage habits are removed from the name: the .zst suffix, and
// the `_<uuid>` Codex puts before the extension when the archive already holds a file of the plain name (seen on one real
// archive, by file names alone: `rollout-<time>-<thread>_<uuid>.jsonl` beside `rollout-<time>-<thread>.jsonl.zst`). The
// rollout name itself, time and thread id, is left whole.
const logicalName = path => hash(basename(path).replace(/\.zst$/, '')
  .replace(/_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?=\.jsonl$)/i, ''));

async function* rows(path, metadata, allowed) {
  let tail = Buffer.alloc(0);
  let offset = 0;
  let line = 0;
  let unchecked = Infinity;
  const digest = createHash('sha256');
  // The gate is passed for every block of the file as stored; a decompressed piece smaller than that does not pass it
  // again. Whether a pass costs a remote check is the lease's business (lease.mjs), not this loop's.
  for await (const chunk of contents(path)) {
    if (unchecked >= BLOCK) {
      if (!await allowed()) throw new Error('capture_authorization_changed');
      unchecked = 0;
    }
    unchecked += chunk.length;
    digest.update(chunk);
    metadata.bytes += chunk.length;
    tail = Buffer.concat([tail, chunk]);
    let end;
    while ((end = tail.indexOf(10)) >= 0) {
      const bytes = tail.subarray(0, end);
      tail = tail.subarray(end + 1);
      offset += end + 1;
      line += 1;
      if (!bytes.length) continue;
      const row = decodeRow(bytes, line, metadata.issues);
      if (row) yield row;
    }
  }
  if (tail.length) {
    const row = decodeRow(tail, line + 1, metadata.issues, true);
    if (row) { offset += tail.length; yield row; }
  }
  metadata.read_offset = offset;
  metadata.content_version = digest.digest('hex');
}

export async function capture({ source, device_id, authorize, observed_at, progress = null, resolve,
  registry = defaultRegistry() }) {
  const context = sourceContext(source);
  const checkedAt = utc(observed_at);
  const { root: configuredRoot, canonical_root: canonicalRoot } = source;
  // Further folders read as part of the same source (for example a session archive). They may be absent, and the
  // checkpoint's identity stays that of the first root, so adding or losing one never invalidates earlier progress.
  const alsoRead = source.extra_roots ?? [];
  const absolute = value => typeof value === 'string' && isAbsolute(value);
  if (!absolute(configuredRoot) || !absolute(canonicalRoot) || typeof authorize !== 'function'
    || !Array.isArray(alsoRead) || alsoRead.some(item => !absolute(item?.root) || !absolute(item?.canonical_root))) {
    throw new TypeError('Select and confirm an absolute local source with its canonical location.');
  }
  const lease = bounded(authorize);
  const roots = [{ root: configuredRoot, canonical_root: canonicalRoot, optional: false },
    ...alsoRead.map(({ root, canonical_root }) => ({ root, canonical_root, optional: true }))];
  const rootHash = hash(canonicalRoot);
  const fingerprint = hash(JSON.stringify({ ...context, root_hash: rootHash }));
  const next = { format: 'world-capture-progress/0.1', context_hash: fingerprint, ...progressCopy(progress) };
  const result = { context, batches: [], pending: [], draft_progress: next, coverage: {
    source_id: context.source_id, device_id, checked_at: checkedAt, status: 'ready', code: 'no_new_content',
    discovered_files: 0, read_files: 0, read_bytes: 0, skipped_files: 0, moved_files: [], files: [], issues: [],
  } };
  const explain = code => ({ message: coverageMessages[code], handler: [
    'source_authorization_changed', 'device_reselection_required', 'progress_selection_mismatch', 'report_time_unknown',
    'future_report_time', 'no_matching_files', 'symlink_not_selected', 'previous_file_missing', 'source_location_changed',
    'extraction_pending',
  ].includes(code) ? { role: 'current_person', principal_id: context.binding.principal_id } : { role: 'component_maintainer' } });
  const finish = () => {
    Object.assign(result.coverage, explain(result.coverage.code));
    if (result.coverage.status === 'ready') result.coverage.handler = null;
    result.coverage.issues = result.coverage.issues.map(issue => ({ ...issue, ...explain(issue.code) }));
    return result;
  };
  const stop = (status, code) => { result.coverage.status = status; result.coverage.code = code; return finish(); };
  if (device_id !== context.device_id) return stop('permission_denied', 'device_reselection_required');
  if (progress && (progress.format !== next.format || progress.context_hash !== fingerprint)) return stop('permission_denied', 'progress_selection_mismatch');
  let authorizationUnknown = false;
  let locationChanged = false;
  let locationUnavailable = false;
  const allowed = async stage => {
    try { if (await lease({ ...context, stage }) !== true) return false; }
    catch { authorizationUnknown = true; return false; }
    for (const { root, canonical_root, optional } of roots) {
      try {
        if (await realpath(root) !== canonical_root) { locationChanged = true; return false; }
      } catch (error) {
        if (optional && error?.code === 'ENOENT') continue;
        locationUnavailable = true;
        return false;
      }
    }
    return true;
  };
  const authStop = () => locationChanged ? stop('permission_denied', 'source_location_changed')
    : locationUnavailable ? stop('unavailable', 'selected_location_unavailable')
    : stop(authorizationUnknown ? 'unknown' : 'permission_denied', authorizationUnknown ? 'authorization_unavailable' : 'source_authorization_changed');
  if (!await allowed('read')) return authStop();
  const adapter = registry.get(context.format);
  if (!adapter) return stop('unsupported', 'format_not_connected');
  const found = [];
  try {
    for (const entry of roots) {
      let paths;
      try { paths = await discover(entry.canonical_root, adapter.suffixes, result.coverage.issues, entry.canonical_root); }
      catch (error) { if (entry.optional && error?.code === 'ENOENT') continue; throw error; }
      found.push(...paths.map(path => ({ path, root: entry })));
    }
  } catch (error) { return error?.message === 'capture_location_changed' ? stop('permission_denied', 'source_location_changed') : stop('unavailable', 'selected_location_unavailable'); }
  result.coverage.discovered_files = found.length;
  if (!found.length) return stop('unknown', 'no_matching_files');
  const items = [];
  let newRecords = 0;
  const seenFiles = new Set();
  const names = new Set();
  // Entries taken up so far in this run. A second copy of one already resolved is skipped by the ledger; a second copy of
  // one still waiting is skipped here, and its own file stays unsettled so it is read again.
  const takenUp = new Set();
  const startsAt = Date.parse(context.history.from);
  for (const { path, root } of found) {
    // The first root keeps the identity earlier checkpoints already use; other roots are told apart by their own location.
    const fileId = root === roots[0] ? hash(relative(root.canonical_root, path))
      : hash(`${hash(root.canonical_root)}/${relative(root.canonical_root, path)}`);
    const logical = logicalName(path);
    seenFiles.add(fileId);
    // Only a file new to the checkpoint can stand for one that went missing: a sibling of the same name that was
    // already recorded is another file, whose own loss would otherwise be hidden by it.
    if (!Object.hasOwn(progress?.files ?? {}, fileId)) names.add(logical);
    const metadata = { file_id: fileId, bytes: 0, read_offset: 0, issues: [] };
    let parsed;
    let stat;
    // The file as it is on disk now, resolved inside its own selected root.
    const inspect = async () => {
      const actual = await selectedPath(path, root.canonical_root);
      const info = await lstat(actual);
      if (!info.isFile() || info.isSymbolicLink()) throw new Error('changed_location');
      return { actual, info };
    };
    try {
      // Metadata only, to tell whether the file needs opening at all; no permission check is spent on one that does not.
      const known = (await inspect()).info;
      const earlier = next.files[fileId];
      // A file is written before its mtime is set, so one last modified before the start date has no entry at or after it.
      // One read to the end last time, with nothing in it waiting, and unchanged since has nothing new either.
      if (known.mtimeMs < startsAt || (earlier?.settled === true && earlier.modified_at === known.mtime.toISOString()
        && earlier.disk_bytes === known.size)) {
        result.coverage.skipped_files += 1;
        continue;
      }
      if (!await allowed('read')) return authStop();
      // Resolved again after the last permission check, so a folder swapped meanwhile is not followed.
      const { actual, info } = await inspect();
      stat = info;
      metadata.modified_at = stat.mtime.toISOString();
      parsed = await adapter.parse(rows(actual, metadata, () => allowed('read')));
      if (!parsed || typeof parsed.recognized !== 'boolean' || !Array.isArray(parsed.records) || !Array.isArray(parsed.issues)
        || typeof metadata.content_version !== 'string' || parsed.records.some(entry => !entry || typeof entry.id !== 'string'
          || !entry.id.length || !['user', 'assistant', 'report'].includes(entry.role) || typeof entry.text !== 'string' || !entry.text.isWellFormed()
          || !Number.isSafeInteger(entry.line) || entry.line < 1 || (entry.reported_at !== null && typeof entry.reported_at !== 'string'))) {
        throw new Error('invalid_adapter_result');
      }
      parsed.issues = parsed.issues.map(issue => ({
        code: ['parse_failed', 'incomplete_turn', 'incomplete_tail', 'format_not_recognized'].includes(issue?.code) ? issue.code : 'parse_failed',
        ...(Number.isSafeInteger(issue?.line) && issue.line > 0 ? { line: issue.line } : {}),
      }));
    } catch (error) {
      if (error?.message === 'capture_authorization_changed') return authStop();
      if (error?.message === 'capture_location_changed') return stop('permission_denied', 'source_location_changed');
      result.coverage.issues.push({ code: error?.message === 'invalid_adapter_result' ? 'invalid_adapter_result' : 'read_failed', file_id: fileId });
      continue;
    }
    result.coverage.read_files += 1;
    result.coverage.read_bytes += metadata.bytes;
    for (const issue of parsed.issues) metadata.issues.push(issue);
    if (!parsed.recognized) metadata.issues.push({ code: 'format_not_recognized' });
    result.coverage.files.push(metadata);
    if (metadata.issues.length) {
      for (const issue of metadata.issues) result.coverage.issues.push({ ...issue, file_id: fileId });
      continue;
    }
    let waiting = false;
    for (const entry of parsed.records) {
      const itemId = `entry-${hash(`${context.format}:${entry.id}`)}`;
      const version = hash(JSON.stringify([entry.role, entry.text, entry.reported_at]));
      if (next.entries[itemId] === version) continue;
      const locator = `local-capture:${context.source_id}/${itemId}@${version}`;
      let reportedAt = null;
      try { reportedAt = utc(entry.reported_at); } catch { /* Missing source time is a coverage gap. */ }
      if (reportedAt !== null && (before(reportedAt, context.history.from) || (context.history.to && !before(reportedAt, context.history.to)))) continue;
      if (takenUp.has(locator)) { waiting = true; continue; }
      takenUp.add(locator);
      if (reportedAt === null) {
        result.coverage.issues.push({ code: 'report_time_unknown', file_id: fileId, line: entry.line });
        result.pending.push({ item_id: itemId, locator, reason: 'time_unknown', message: problems.time_unknown, handler: { role: 'current_person', principal_id: context.binding.principal_id } });
        waiting = true;
        continue;
      }
      if (before(checkedAt, reportedAt)) {
        result.coverage.issues.push({ code: 'future_report_time', file_id: fileId, line: entry.line });
        waiting = true;
        continue;
      }
      newRecords += 1;
      if (!await allowed('read')) return authStop();
      let body;
      try { body = resolve ? await resolve(Object.freeze({ role: entry.role, text: entry.text, reported_at: reportedAt, locator })) : { classification: 'unknown' }; }
      catch { result.coverage.issues.push({ code: 'extraction_failed', file_id: fileId, line: entry.line }); waiting = true; continue; }
      if (body === extractionPending) {
        result.coverage.issues.push({ code: 'extraction_pending', file_id: fileId, line: entry.line });
        result.pending.push({ item_id: itemId, item_version: version, file_id: fileId, locator, reason: 'extraction_pending', message: problems.extraction_pending, handler: { role: 'current_person', principal_id: context.binding.principal_id } });
        waiting = true;
        continue;
      }
      if (body === null) { next.entries[itemId] = version; continue; }
      try {
        body = itemBody(body);
        if (body.occurred_at && before(checkedAt, body.occurred_at)) throw new TypeError('A factual occurrence cannot be in the future.');
      }
      catch { result.coverage.issues.push({ code: 'invalid_increment', file_id: fileId, line: entry.line }); waiting = true; continue; }
      const reason = body.classification === 'unknown' ? 'semantic_unknown' : !body.target_ref ? 'target_unknown'
        : !body.occurred_at ? 'time_unknown' : !body.field_key ? 'field_unknown' : !body.quote ? 'source_incomplete' : null;
      if (reason) result.pending.push({ item_id: itemId, locator, reason, message: problems[reason], handler: { role: 'current_person', principal_id: context.binding.principal_id } });
      items.push({ item: { item_id: itemId, item_version: version, ...body, locator }, ready_at: reportedAt });
      next.entries[itemId] = version;
    }
    next.files[fileId] = { content_version: metadata.content_version, bytes: metadata.bytes,
      read_offset: metadata.read_offset, modified_at: metadata.modified_at, disk_bytes: stat.size, logical,
      ...(waiting ? {} : { settled: true }) };
  }
  // The content of every file now present, to recognise a file an older checkpoint recorded without a name.
  const versions = new Set([...seenFiles].map(id => next.files[id]?.content_version).filter(Boolean));
  for (const [fileId, earlier] of Object.entries(progress?.files ?? {})) {
    if (seenFiles.has(fileId)) continue;
    // Last modified before the start date: nothing in it was ever to be covered.
    if (Date.parse(earlier.modified_at) < startsAt) { delete next.files[fileId]; continue; }
    // Compressed in place or moved into an archive: the same file is read under its new name or place.
    if (earlier.logical ? names.has(earlier.logical) : versions.has(earlier.content_version)) {
      delete next.files[fileId];
      result.coverage.moved_files.push(fileId);
      continue;
    }
    result.coverage.issues.push({ code: 'previous_file_missing', file_id: fileId });
  }
  const snapshotVersion = hash(JSON.stringify(Object.entries(next.files).map(([id, v]) => [id, v.content_version]).sort()));
  for (let at = 0; at < items.length; at += 50) {
    const ready = items.slice(at, at + 50);
    const group = ready.map(entry => entry.item);
    const sourceReadyAt = ready.map(entry => entry.ready_at).reduce((left, right) => before(left, right) ? right : left);
    result.batches.push({ selection_id: context.selection_id, selection_version: context.selection_version, increment: {
      format: 'world-source-increment/0.1', source_id: context.source_id, origin_scope_id: context.binding.scope_id,
      snapshot_version: snapshotVersion, batch_id: `batch-${hash(JSON.stringify(group))}`, source_ready_at: sourceReadyAt, items: group,
    } });
  }
  if (result.coverage.issues.length) return stop('partial', 'coverage_incomplete');
  if (items.length) result.coverage.code = 'increment_ready';
  else if (newRecords) result.coverage.code = 'no_business_increment';
  return finish();
}

export async function deliver(plan, { authorize, receive }) {
  const context = sourceContext(plan.context);
  if (typeof authorize !== 'function' || typeof receive !== 'function') throw new TypeError('Current transfer authorization and a durable receiver are required.');
  const lease = bounded(authorize);
  const batches = plan.batches.map(batch => batchCopy(batch, context));
  const progress = progressCopy(plan.draft_progress);
  if (!['ready', 'partial'].includes(plan.coverage.status)) return { status: 'blocked', accepted_batches: 0, progress: null };
  let accepted = 0;
  const allowed = async () => {
    try { return await lease({ ...context, stage: 'transfer' }) === true ? 'allowed' : 'permission_denied'; }
    catch { return 'unknown'; }
  };
  for (const batch of batches) {
    const permission = await allowed();
    if (permission !== 'allowed') return { status: permission, accepted_batches: accepted, progress: null };
    let receipt;
    try { receipt = await receive(batch); }
    catch { return { status: 'unknown', accepted_batches: accepted, progress: null }; }
    if (receipt?.accepted !== true) return { status: 'unknown', accepted_batches: accepted, progress: null };
    accepted += 1;
  }
  const permission = await allowed();
  if (permission !== 'allowed') return { status: permission, accepted_batches: accepted, progress: null };
  return { status: plan.coverage.status === 'partial' ? 'accepted_with_gaps' : 'accepted', accepted_batches: accepted,
    progress: { format: 'world-capture-progress/0.1', context_hash: plan.draft_progress.context_hash, ...progress } };
}
