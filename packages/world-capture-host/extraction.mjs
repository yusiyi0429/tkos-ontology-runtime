import { createHash, randomBytes, randomUUID, timingSafeEqual } from 'node:crypto';
import { createServer } from 'node:http';
import { readFile, rename, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { capture, extractionPending, itemBody } from '@tkos/world-capture';
import { renameOver } from '@tkos/world-capture/checkpoint';

const STATE = 'world-capture-extraction/0.1';
const CHANNEL = 'world-capture-agent-channel/0.1';
export const channelFiles = ['agent-channel.json', 'agent-channel.header'];
const queueName = selectionId => `extraction-${selectionId}.json`;
const key = (id, version) => `${id}@${version}`;
const identity = locator => {
  const match = /\/(entry-[0-9a-f]{64})@([0-9a-f]{64})$/.exec(locator);
  return match ? { item_id: match[1], item_version: match[2] } : null;
};
const deliveredCount = progress => Object.keys(progress?.entries ?? {}).length;
// When the entries an earlier queue was waiting on were first seen, by locator. A locator names its source, so only the
// same source's entries are kept; another kind of session or device carries nothing over.
const firstSeen = (saved, sourceId) => Object.fromEntries([...Object.entries(saved.first_seen ?? {}),
  ...saved.pending.map(entry => [entry.locator, entry.first_observed_at])]
  .filter(([locator, at]) => at && locator.startsWith(`local-capture:${sourceId}/`)));
const sourceHash = source => createHash('sha256').update(JSON.stringify([source.source_id, source.device_id, source.format,
  source.selection_id, source.selection_version, source.binding, source.history, source.canonical_root])).digest('hex');

async function replace(file, value) {
  const temporary = `${file}.${randomUUID()}.tmp`;
  try {
    await writeFile(temporary, value, { flag: 'wx', mode: 0o600 });
    await renameOver(temporary, file);
  } finally {
    try { await unlink(temporary); } catch (error) { if (error.code !== 'ENOENT') throw error; }
  }
}

// Mechanical checks on top of the library's SourceItem contract; meaning stays with the original Agent.
const transcriptShape = /^\s*(?:user|assistant|human|system|ai|用户|助手)\s*[:：]/gim;
const localPath = /(?:^|[\s"'`(=:：])(?:\/Users\/|\/home\/|\/private\/|\/var\/folders\/|~\/|[A-Za-z]:\\)/;
const criterionLead = /^【([^】]+)】/;
function inspect(result, original, now, targets) {
  if (result === null) return null;
  let body;
  try { body = itemBody(result); } catch { return 'invalid_increment'; }
  if (body.occurred_at && Date.parse(body.occurred_at) > Date.parse(now)) return 'invalid_increment';
  if (!body.occurred_at) return 'occurred_at_missing';
  const criteria = body.target_ref && targets.get(body.target_ref.split('@')[0]);
  if (!criteria) return 'target_not_selected';
  const lead = Array.isArray(body.value) ? body.value[0] : body.value;
  if (criteria.length && !criteria.includes(criterionLead.exec(lead ?? '')?.[1])) return 'criterion_unlinked';
  const texts = [body.quote, body.field_key, ...(Array.isArray(body.value) ? body.value : [body.value])].filter(v => typeof v === 'string');
  const whole = original.trim();
  if (texts.some(text => (text.match(transcriptShape) ?? []).length >= 2 || (whole.length > 500 && text.includes(whole)))) return 'conversation_copy';
  if (texts.some(text => localPath.test(text))) return 'local_path';
  return body;
}

// Pending entries keep only locators and versions; original text is re-read from the selected source on demand.
export class AgentExtraction {
  static async open(directory, source) {
    const extraction = new AgentExtraction(join(directory, queueName(source.selection_id)), source,
      join(directory, `source-${source.selection_id}.json`));
    try {
      const saved = JSON.parse(await readFile(extraction.file, 'utf8'));
      // A queue made under other settings sends nothing; its results stay with the choice they were made under, but an
      // entry still waiting keeps the time it was first seen.
      if (saved.format === STATE && saved.source_hash === extraction.state.source_hash) extraction.state = saved;
      else if (saved.format === STATE) extraction.state.first_seen = firstSeen(saved, source.source_id);
    } catch (error) { if (error.code !== 'ENOENT') throw error; }
    extraction.delivered = deliveredCount(await extraction.progress().catch(() => null));
    return extraction;
  }

  // A changed or revoked selection cannot send its old queue; its checkpoint keeps any original plan.
  static async discard(directory, selectionId) {
    if (!selectionId) return;
    try { await unlink(join(directory, queueName(selectionId))); } catch (error) { if (error.code !== 'ENOENT') throw error; }
  }

  // The person confirmed again in the window: the new selection's queue starts from the old one, which open() reduces to
  // the times its entries were first seen.
  static async handOver(directory, from, to) {
    if (!from) return;
    try { await rename(join(directory, queueName(from)), join(directory, queueName(to))); }
    catch (error) { if (error.code !== 'ENOENT') throw error; }
  }

  constructor(file, source, checkpoint) {
    this.file = file;
    this.source = source;
    this.checkpoint = checkpoint;
    this.state = { format: STATE, source_hash: sourceHash(source), source_format: source.format, pending: [], results: [] };
    this.writing = Promise.resolve();
    this.observed_at = null;
    this.seen = new Map();
    this.delivered = 0;
  }

  save() {
    this.writing = this.writing.then(() => replace(this.file, JSON.stringify(this.state)));
    return this.writing;
  }

  result(id, version) { return this.state.results.find(entry => entry.item_id === id && entry.item_version === version); }

  begin(observed_at) { this.observed_at = observed_at; this.seen = new Map(); }

  resolve(entry) {
    const exact = identity(entry.locator);
    const stored = exact && this.result(exact.item_id, exact.item_version);
    if (stored) return structuredClone(stored.result);
    this.seen.set(entry.locator, entry.reported_at);
    return extractionPending;
  }

  // Only files read to the end replace their entries; a stopped run or a skipped file keeps the previous queue.
  async settle(result) {
    const coverage = result?.coverage;
    if (!Array.isArray(result?.pending) || !['ready', 'partial'].includes(coverage?.status)) return;
    // A file compressed in place or moved into the archive is read under its new name, so its old entry is replaced too.
    const replaced = new Set([...coverage.files.filter(file => !file.issues.length).map(file => file.file_id),
      ...coverage.issues.filter(issue => issue.code === 'previous_file_missing').map(issue => issue.file_id),
      ...(coverage.moved_files ?? [])]);
    const previous = new Map(this.state.pending.map(entry => [key(entry.item_id, entry.item_version), entry]));
    const carried = this.state.first_seen ?? {};
    const fresh = result.pending.filter(entry => entry.reason === 'extraction_pending').map(entry => {
      const known = previous.get(key(entry.item_id, entry.item_version));
      // A renamed or archived file keeps the entry's identity and waiting time under its current file.
      return known ? { ...known, file_id: entry.file_id } : { item_id: entry.item_id, item_version: entry.item_version, file_id: entry.file_id, locator: entry.locator,
        reported_at: this.seen.get(entry.locator) ?? null, first_observed_at: carried[entry.locator] ?? this.observed_at };
    });
    for (const entry of fresh) delete carried[entry.locator];
    const current = new Set(fresh.map(entry => key(entry.item_id, entry.item_version)));
    this.state.pending = [...this.state.pending.filter(entry => !replaced.has(entry.file_id)
      && !current.has(key(entry.item_id, entry.item_version))), ...fresh];
    const waiting = new Map(this.state.pending.map(entry => [entry.item_id, entry.item_version]));
    if (result.progress) this.delivered = deliveredCount(result.progress);
    this.state.results = this.state.results.filter(entry => result.progress?.entries?.[entry.item_id] !== entry.item_version
      && (!waiting.has(entry.item_id) || waiting.get(entry.item_id) === entry.item_version));
    await this.save();
  }

  waiting() { return this.state.pending.filter(entry => !this.result(entry.item_id, entry.item_version)); }

  view() {
    const waiting = this.waiting();
    const observed = waiting.map(entry => entry.first_observed_at).filter(Boolean).sort();
    return { pending: waiting.length, submitted: this.state.results.length, delivered: this.delivered, since: observed[0] ?? null,
      latest: observed.at(-1) ?? null, source_format: this.state.source_format };
  }

  async progress() {
    try {
      const saved = JSON.parse(await readFile(this.checkpoint, 'utf8'));
      return saved.format === 'world-source-run-checkpoint/0.1' ? saved.progress : null;
    } catch (error) { if (error.code === 'ENOENT') return null; throw error; }
  }

  // Reads the selected source again; nothing collected here is persisted.
  // Acknowledged progress skips delivered entries, so authorization checks scale with files and pending entries only.
  async originals(authorize) {
    const wanted = new Set(this.waiting().map(entry => entry.locator));
    const found = new Map();
    if (!wanted.size) return found;
    const plan = await capture({ source: this.source, device_id: this.source.device_id, authorize, observed_at: new Date().toISOString(),
      progress: await this.progress(),
      resolve: entry => {
        if (wanted.has(entry.locator)) found.set(entry.locator, { role: entry.role, text: entry.text, reported_at: entry.reported_at });
        return extractionPending;
      } });
    // A stopped re-read is not unfinished source text; report why it stopped.
    if (!['ready', 'partial'].includes(plan.coverage.status)) {
      throw Object.assign(new Error('source_stopped'), { status: plan.coverage.status === 'permission_denied' ? 403 : 503, code: plan.coverage.code });
    }
    return found;
  }

  async submit(results, authorize, targets) {
    const originals = await this.originals(authorize);
    const known = await targets(results.flatMap(entry => typeof entry?.result?.target_ref === 'string' ? [entry.result.target_ref.split('@')[0]] : []));
    const accepted = [];
    const rejected = [];
    for (const entry of results) {
      const exact = { item_id: entry?.item_id, item_version: entry?.item_version };
      const waiting = this.state.pending.find(item => item.item_id === exact.item_id && item.item_version === exact.item_version);
      const original = waiting && originals.get(waiting.locator);
      const outcome = this.result(exact.item_id, exact.item_version) ? 'already_extracted' : !original ? 'not_pending'
        : !entry || !Object.hasOwn(entry, 'result') || Object.keys(entry).some(field => !['item_id', 'item_version', 'result'].includes(field))
          ? 'invalid_increment' : inspect(entry.result, original.text, new Date().toISOString(), known);
      if (typeof outcome === 'string') rejected.push({ ...exact, code: outcome });
      else {
        this.state.results.push({ ...exact, result: outcome, submitted_at: new Date().toISOString() });
        accepted.push(exact);
      }
    }
    if (accepted.length) await this.save();
    return { accepted, rejected };
  }
}

function reply(response, status, body) {
  response.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  response.end(JSON.stringify(body));
}

async function body(request) {
  let size = 0;
  const chunks = [];
  for await (const chunk of request) {
    size += chunk.length;
    if (size > 262144) throw new Error('too_large');
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

// Loopback only, authenticated by a per-start random key kept in the component's private directory.
export async function openChannel({ directory, host }) {
  const secret = randomBytes(32).toString('base64url');
  const expected = Buffer.from(`Bearer ${secret}`);
  let port;
  const server = createServer(async (request, response) => {
    try {
      const presented = Buffer.from(request.headers.authorization ?? '');
      if (presented.length !== expected.length || !timingSafeEqual(presented, expected)) return reply(response, 401, { code: 'unauthorized' });
      if (request.headers.origin !== undefined || request.headers.host !== `127.0.0.1:${port}`) return reply(response, 403, { code: 'browser_request_refused' });
      const url = new URL(request.url, `http://127.0.0.1:${port}`);
      const route = `${request.method} ${url.pathname}`;
      const extraction = host.extraction;
      if (!host.enabled || !extraction) return reply(response, 409, { code: 'capture_not_running' });
      const authorize = context => host.authorizeNow(context);
      if (route === 'GET /v1/status') return reply(response, 200, { status: host.status, ...extraction.view(), auto: host.rounds?.view() ?? null });
      const input = request.method === 'POST' ? await body(request) : null;
      // The plugin's Agent hook: whether a background round is due now, and how the one it started ended.
      if (route === 'POST /v1/auto/claim') return reply(response, 200, await host.autoClaim(input?.trigger));
      if (route === 'POST /v1/auto/finish') return reply(response, 200, { recorded: await host.rounds.finish(input ?? {}) });
      const format = route === 'GET /v1/pending' ? url.searchParams.get('format') : input?.format;
      if (!['GET /v1/pending', 'POST /v1/results'].includes(route)) return reply(response, 404, { code: 'not_found' });
      if (format !== host.source.format) return reply(response, 403, { code: 'format_not_owned' });
      if (!await authorize({ ...host.source, stage: 'read' })) return reply(response, 403, { code: 'source_authorization_changed' });
      if (route === 'GET /v1/pending') {
        const limit = Math.min(Math.max(Number.parseInt(url.searchParams.get('limit') ?? '10', 10) || 10, 1), 20);
        const originals = await extraction.originals(authorize);
        const items = extraction.waiting().filter(entry => originals.has(entry.locator)).slice(0, limit)
          .map(({ item_id, item_version, locator }) => ({ item_id, item_version, locator, ...originals.get(locator) }));
        const waiting = extraction.waiting();
        const targets = items.length ? await host.targetRefs(items) : [];
        return reply(response, 200, { format, source_id: host.source.source_id, pending: waiting.length,
          waiting_for_source: waiting.filter(entry => !originals.has(entry.locator)).length,
          time_zone: host.selection?.choice.history?.time_zone ?? null, targets, items });
      }
      if (!Array.isArray(input.results) || !input.results.length || input.results.length > 20
        || Object.keys(input).some(field => !['format', 'results'].includes(field))) return reply(response, 422, { code: 'invalid_request' });
      const outcome = await extraction.submit(input.results, authorize, ids => host.targetCriteria(ids));
      await host.rounds?.accepted(outcome.accepted.length);
      if (outcome.accepted.length) void host.run('manual_retry');
      return reply(response, 200, { ...outcome, delivery: outcome.accepted.length ? 'scheduled' : 'none' });
    } catch (error) {
      if (response.headersSent) return;
      if (['source_stopped', 'target_unavailable'].includes(error?.message)) reply(response, error.status, { code: error.code });
      else reply(response, 400, { code: 'request_failed' });
    }
  });
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve); });
  port = server.address().port;
  const [descriptor, header] = channelFiles.map(name => join(directory, name));
  await replace(header, `Authorization: Bearer ${secret}\n`);
  await replace(descriptor, JSON.stringify({ format: CHANNEL, base_url: `http://127.0.0.1:${port}`, header_file: header,
    source_format: host.source.format }));
  return {
    async close() {
      await new Promise(resolve => { server.close(() => resolve()); server.closeAllConnections(); });
      for (const file of [descriptor, header]) {
        try { await unlink(file); } catch (error) { if (error.code !== 'ENOENT') throw error; }
      }
    },
  };
}
