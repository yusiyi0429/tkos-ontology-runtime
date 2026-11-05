import { createHash } from 'node:crypto';

export const hash = value => createHash('sha256').update(value).digest('hex');
export const identifier = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:/@+~-]{0,199}$/.test(value);
const uuid = value => typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);

export function utc(value) {
  const match = typeof value === 'string' && value.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-](\d{2}):(\d{2}))$/);
  if (!match) throw new TypeError('An explicit timestamp with timezone is required.');
  const [, year, month, day, hour, minute, second, fraction, , offsetHour, offsetMinute] = match;
  const leap = Number(year) % 4 === 0 && (Number(year) % 100 !== 0 || Number(year) % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (Number(year) < 1 || Number(month) < 1 || Number(month) > 12 || Number(day) < 1 || Number(day) > days[Number(month) - 1]
    || Number(hour) > 23 || Number(minute) > 59 || Number(second) > 59 || Number(offsetHour ?? 0) > 23 || Number(offsetMinute ?? 0) > 59
    || !Number.isFinite(Date.parse(value))) throw new TypeError('Invalid timestamp calendar fields.');
  return `${new Date(value).toISOString().slice(0, 19)}.${fraction ?? '000'}Z`;
}

export function before(left, right) {
  if (left.slice(0, 19) !== right.slice(0, 19)) return left.slice(0, 19) < right.slice(0, 19);
  const a = left.slice(20, -1);
  const b = right.slice(20, -1);
  const width = Math.max(a.length, b.length);
  return a.padEnd(width, '0') < b.padEnd(width, '0');
}

export function sourceContext(source) {
  if (!source || !identifier(source.source_id) || !identifier(source.device_id) || !identifier(source.format)
    || !uuid(source.selection_id) || !Number.isSafeInteger(source.selection_version) || source.selection_version < 1
    || !uuid(source.binding?.scope_id) || !uuid(source.binding?.principal_id)) throw new TypeError('Invalid local source selection.');
  const history = { from: utc(source.history?.from), to: source.history?.to === null ? null : utc(source.history?.to) };
  if (history.to && !before(history.from, history.to)) throw new TypeError('The selected historical interval must be ordered.');
  return { source_id: source.source_id, device_id: source.device_id, format: source.format,
    selection_id: source.selection_id, selection_version: source.selection_version,
    binding: { scope_id: source.binding.scope_id, principal_id: source.binding.principal_id }, history };
}

export function progressCopy(value) {
  if (!value) return { entries: {}, files: {} };
  const hex = /^[0-9a-f]{64}$/;
  if (value.format !== 'world-capture-progress/0.1' || !hex.test(value.context_hash)
    || !value.entries || typeof value.entries !== 'object' || Array.isArray(value.entries)
    || !value.files || typeof value.files !== 'object' || Array.isArray(value.files)
    || Object.keys(value).some(k => !['format', 'context_hash', 'entries', 'files'].includes(k))
    || Object.entries(value.entries).some(([k, v]) => !/^entry-[0-9a-f]{64}$/.test(k) || typeof v !== 'string' || !hex.test(v))
    || Object.entries(value.files).some(([k, v]) => !hex.test(k) || !v || typeof v !== 'object'
      || Object.keys(v).some(f => !['content_version', 'bytes', 'read_offset', 'modified_at', 'disk_bytes', 'logical', 'settled'].includes(f))
      || !hex.test(v.content_version) || !Number.isSafeInteger(v.bytes) || !Number.isSafeInteger(v.read_offset)
      || v.bytes < 0 || v.read_offset < 0 || v.read_offset > v.bytes || typeof v.modified_at !== 'string'
      // Added after the first checkpoints were written; an older checkpoint simply lacks them.
      || (Object.hasOwn(v, 'disk_bytes') && (!Number.isSafeInteger(v.disk_bytes) || v.disk_bytes < 0))
      || (Object.hasOwn(v, 'logical') && !hex.test(v.logical)) || (Object.hasOwn(v, 'settled') && v.settled !== true))) {
    throw new TypeError('Invalid metadata-only source progress.');
  }
  for (const file of Object.values(value.files)) utc(file.modified_at);
  return structuredClone({ entries: value.entries, files: value.files });
}

export function batchCopy(batch, context) {
  const inc = batch?.increment;
  if (!batch || Object.keys(batch).some(k => !['selection_id', 'selection_version', 'increment'].includes(k))
    || batch.selection_id !== context.selection_id || batch.selection_version !== context.selection_version
    || !inc || Object.keys(inc).some(k => !['format', 'source_id', 'origin_scope_id', 'snapshot_version', 'batch_id', 'source_ready_at', 'items'].includes(k))
    || inc.format !== 'world-source-increment/0.1' || inc.source_id !== context.source_id
    || inc.origin_scope_id !== context.binding.scope_id || !identifier(inc.snapshot_version) || !identifier(inc.batch_id)
    || !Array.isArray(inc.items) || inc.items.length > 50) throw new TypeError('Invalid selected source batch.');
  const items = inc.items.map(item => {
    const { item_id, item_version, locator, ...body } = item;
    if (!identifier(item_id) || !identifier(item_version) || typeof locator !== 'string' || locator.length > 500
      || !/^local-capture:[A-Za-z0-9._:/@%+~#?&=,-]+$/.test(locator)) throw new TypeError('Invalid source item identity.');
    return { item_id, item_version, ...itemBody(body), locator };
  });
  return { selection_id: batch.selection_id, selection_version: batch.selection_version,
    increment: { ...inc, source_ready_at: utc(inc.source_ready_at), items } };
}

function link(value) {
  const url = new URL(value);
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || !url.hostname
    || !/^[\x21-\x7e]+$/.test(value) || [...url.searchParams.keys()].some(key =>
      /^(access_token|refresh_token|token|authorization|password|secret|signature|sig|key)$/i.test(key) || /^x-amz-/i.test(key))) {
    throw new TypeError('Use canonical links without credentials.');
  }
}

const itemFields = new Set(['classification', 'target_ref', 'field_key', 'value', 'quote', 'occurred_at', 'links', 'source_event_ref', 'constraint']);
export function itemBody(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).some(key => !itemFields.has(key))
    || !['fact', 'decision', 'suggestion', 'question', 'unknown'].includes(value.classification)) {
    throw new TypeError('Return a bounded source item, not a conversation or action request.');
  }
  const out = { classification: value.classification };
  for (const key of ['target_ref', 'field_key', 'quote', 'source_event_ref', 'constraint']) {
    if (value[key] != null) out[key] = value[key];
  }
  if (out.target_ref != null && (typeof out.target_ref !== 'string' || !uuid(out.target_ref.split('@')[0])
    || !/^[^@]+@[1-9][0-9]*$/.test(out.target_ref))) throw new TypeError('Invalid target reference.');
  if (out.source_event_ref != null && (typeof out.source_event_ref !== 'string' || !out.source_event_ref.startsWith('event:')
    || !uuid(out.source_event_ref.slice(6)))) throw new TypeError('Invalid source event reference.');
  for (const [key, max] of [['field_key', 300], ['quote', 2000]]) {
    if (out[key] != null && (typeof out[key] !== 'string' || !out[key].length || out[key].length > max)) throw new TypeError('Invalid bounded source field.');
  }
  if (out.constraint != null && !['none', 'upstream_blocked', 'pending_contract_unverified'].includes(out.constraint)) throw new TypeError('Invalid source constraint.');
  if (value.value != null) {
    if (typeof value.value === 'string' && value.value.length <= 4000) out.value = value.value;
    else if (Array.isArray(value.value) && value.value.length <= 50 && value.value.every(v => typeof v === 'string' && v.length <= 2048)) {
      out.value = [...value.value];
      for (const v of out.value) if (/^https?:\/\//.test(v)) link(v);
    } else throw new TypeError('Invalid bounded source value.');
  }
  if (value.occurred_at != null) out.occurred_at = utc(value.occurred_at);
  if (value.links != null) {
    if (!Array.isArray(value.links) || value.links.length > 20 || value.links.some(v => typeof v !== 'string' || v.length > 2048)) throw new TypeError('Invalid source links.');
    for (const v of value.links) link(v);
    out.links = [...value.links];
  }
  if (/\bbearer\s+[a-z0-9._~+/=-]{8,}|\b(?:sk|pk|rk)-[a-z0-9_-]{16,}|\b(?:password|secret|api[_-]?key|token)\s*[:=]\s*[^\s]{6,}/i.test(JSON.stringify(out))) {
    throw new TypeError('Credential-like content must stay outside source increments.');
  }
  return out;
}
