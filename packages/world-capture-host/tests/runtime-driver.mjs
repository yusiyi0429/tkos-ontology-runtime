import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { CaptureHost } from '../host.mjs';
import { runtimeConnection } from '../connection.mjs';

// Plays the original Agent against the real local channel; it reads only the channel files, never the world token.
async function playAgent(host, input) {
  const descriptor = JSON.parse(await readFile(join(input.directory, 'agent-channel.json'), 'utf8'));
  const header = (await readFile(descriptor.header_file, 'utf8')).trim();
  const call = async (path, body) => {
    const response = await fetch(descriptor.base_url + path, { method: body ? 'POST' : 'GET',
      headers: { Authorization: header.slice('Authorization: '.length), ...(body ? { 'Content-Type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}), signal: AbortSignal.timeout(15000) });
    return response.json();
  };
  const format = descriptor.source_format;
  const listed = await call(`/v1/pending?format=${encodeURIComponent(format)}`);
  const results = input.agent === 'resubmit' ? input.resubmit.map(entry => ({ ...entry, result: input.item }))
    : listed.items.map(item => ({ item_id: item.item_id, item_version: item.item_version, result: item.role === 'assistant' ? input.item : null }));
  const submitted = await call('/v1/results', { format, results });
  const deadline = Date.now() + 15000;
  while (host.busy || (submitted.accepted.length && host.view().extraction.submitted)) {
    if (Date.now() > deadline) throw new Error('The host did not finish the extraction delivery.');
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  await host.busy;
  return { channel_has_token: header.includes(input.token) || JSON.stringify(descriptor).includes(input.token),
    listed: listed.items.map(({ item_id, item_version, role }) => ({ item_id, item_version, role })),
    accepted: submitted.accepted, rejected: submitted.rejected.map(entry => entry.code) };
}

try {
  let raw = '';
  for await (const chunk of process.stdin) raw += chunk;
  const input = JSON.parse(raw);
  if (!/^http:\/\/127\.0\.0\.1:[0-9]+$/.test(input.origin)) throw new Error('Use the isolated Runtime.');
  const connection = runtimeConnection({ origin: input.origin, credential: async () => input.token,
    resolve: input.semantic === false ? null : entry => entry.role === 'assistant' ? input.item : null });
  if (input.fault === 'exit_after_source_commit') {
    const receive = connection.receive;
    connection.receive = async batch => { await receive(batch); process.exit(74); };
  }
  const host = await CaptureHost.open({ directory: input.directory, version: '0.1.0', connection,
    locations: [{ format: 'codex-rollout-jsonl/1', path: input.root }] });
  if (input.window) {
    // The first-run window: list the person's tasks, ask world for the suggested date, then confirm in the window.
    await host.refresh();
    const { targets } = await host.setupOptions();
    const suggested = await host.suggest({ format: 'codex-rollout-jsonl/1', workdays: input.window.workdays, time_zone: input.window.time_zone });
    const view = await host.setup({ format: 'codex-rollout-jsonl/1', root: null, task_ids: input.window.task_ids,
      start_date: input.window.start_date ?? suggested.start_date, time_zone: input.window.time_zone, workdays: input.window.workdays });
    await host.busy;
    const final = host.view();
    await host.stop();
    process.stdout.write(JSON.stringify({ targets, suggested, status: view.status, final: final.status, enabled: final.enabled,
      selection_id: final.selection_id, extraction: final.extraction }));
    process.exit(0);
  }
  if (!input.resume) {
    await host.chooseLocation(input.root, 'codex-rollout-jsonl/1');
    await host.chooseSelection(input.selection_id);
  }
  await host.start();
  const agent = input.agent && host.enabled ? await playAgent(host, input) : null;
  const view = host.view();
  await host.stop();
  process.stdout.write(JSON.stringify({ status: view.status, enabled: view.enabled, device_id: view.device_id,
    observed_at: view.observed_at, selection_id: view.selection_id, extraction: view.extraction, agent }));
} catch { process.stderr.write('Isolated component run failed.\n'); process.exitCode = 1; }
