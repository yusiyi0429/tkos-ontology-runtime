// Test-only caller of the same capture/deliver APIs; no alternate import protocol.
import { capture, deliver, selectedHistoryMatches } from '../index.mjs';

async function main() {
  let input = '';
  process.stdin.setEncoding('utf8');
  for await (const chunk of process.stdin) input += chunk;
  const payload = JSON.parse(input);
  const origin = process.env.WORLD_CAPTURE_TEST_URL;
  const token = process.env.WORLD_CAPTURE_TEST_TOKEN;
  if (!/^http:\/\/127\.0\.0\.1:[0-9]+$/.test(origin) || !token) throw new Error('An isolated Runtime is required.');
  const json = async (path, body) => {
    const response = await fetch(`${origin}${path}`, { method: body ? 'POST' : 'GET',
      headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}), signal: AbortSignal.timeout(15000) });
    if (!response.ok) {
      const error = new Error('The isolated Runtime refused this request.');
      error.status = response.status;
      throw error;
    }
    return response.json();
  };
  const authorize = async context => {
    try {
      const who = await json('/v1/whoami');
      const { selection } = await json(`/v1/world-app/sources/${context.selection_id}`);
      return who.principal.principal_id === context.binding.principal_id && who.scope.scope_id === context.binding.scope_id
        && (context.stage === 'read' || who.credential.access_level === 'full') && selection.status === 'active'
        && selection.version === context.selection_version && selection.binding.principal_id === context.binding.principal_id
        && selection.binding.scope_id === context.binding.scope_id && selection.choice.source.source_id === context.source_id
        && Boolean(selection.choice.read_evidence && selection.choice.transfer_evidence) && selectedHistoryMatches(context, selection);
    } catch (error) {
      if ([401, 403, 404].includes(error.status)) return false;
      throw error;
    }
  };
  if (payload.mode === 'capture') {
    return capture({ source: payload.source, device_id: payload.source.device_id, authorize,
      observed_at: new Date().toISOString(), progress: payload.progress ?? null,
      resolve: entry => entry.role === 'assistant' ? payload.items_by_reported_at?.[entry.reported_at] ?? payload.item : null });
  }
  if (payload.mode !== 'deliver') throw new Error('Unknown test operation.');
  return deliver(payload.plan, { authorize, receive: async ({ selection_id, ...body }) => {
    const result = await json(`/v1/world-app/sources/${selection_id}/imports`, body);
    if (!Array.isArray(result.imports) || result.imports.length !== body.increment.items.length) return { accepted: false };
    for (const item of body.increment.items) {
      const reported = result.imports.find(row => row.source_item_id === item.item_id && row.source_version === item.item_version);
      if (!reported) return { accepted: false };
      // Durable acceptance is independently read through the actual public API.
      // Pending counts as received, while its business action remains unexecuted.
      const { import: stored } = await json(`/v1/world-app/sources/imports/${reported.import_id}/result`);
      if (stored.import_id !== reported.import_id || stored.selection_id !== selection_id || stored.selection_version !== body.selection_version
        || stored.source_item_id !== item.item_id || stored.source_version !== item.item_version
        || stored.source.source_id !== body.increment.source_id || stored.binding.scope_id !== payload.plan.context.binding.scope_id
        || stored.binding.principal_id !== payload.plan.context.binding.principal_id) return { accepted: false };
    }
    return { accepted: true };
  } });
}

try { process.stdout.write(JSON.stringify(await main())); }
catch { process.stderr.write('Isolated capture Runtime operation failed.\n'); process.exitCode = 1; }
