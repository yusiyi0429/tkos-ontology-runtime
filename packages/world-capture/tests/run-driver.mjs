// Real HTTP boundary of runSource; all business processing remains in Runtime.
import { randomUUID } from 'node:crypto';
import { runSource } from '../orchestration.mjs';
import { runStoredSource } from '../checkpoint.mjs';

async function main() {
  let raw = '';
  for await (const chunk of process.stdin) raw += chunk;
  const input = JSON.parse(raw);
  const origin = process.env.WORLD_CAPTURE_TEST_URL;
  const token = process.env.WORLD_CAPTURE_TEST_TOKEN;
  if (!/^http:\/\/127\.0\.0\.1:[0-9]+$/.test(origin) || !token) throw new Error('Use only the isolated Runtime.');
  const json = async (path, body) => {
    const response = await fetch(origin + path, { method: body ? 'POST' : 'GET',
      headers: { Authorization: `Bearer ${token}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}), signal: AbortSignal.timeout(15000) });
    if (!response.ok) throw new Error('The isolated Runtime refused this request.');
    return response.json();
  };
  const authorize = async context => {
    const { selection } = await json(`/v1/world-app/sources/${context.selection_id}`);
    return selection.status === 'active' && selection.version === context.selection_version
      && selection.binding.scope_id === context.binding.scope_id && selection.binding.principal_id === context.binding.principal_id;
  };
  const execute = input.state_path ? runStoredSource : runSource;
  return execute({ source: input.source, device_id: input.source.device_id, observed_at: new Date().toISOString(),
    ...(input.state_path ? { state_path: input.state_path } : {}),
    trigger: input.trigger, request_key: `source-run:${randomUUID()}`, progress: input.progress ?? null, authorize,
    resolve: entry => entry.role === 'assistant' ? input.item : null }, {
    receive: async ({ selection_id, ...body }) => {
      const result = await json(`/v1/world-app/sources/${selection_id}/imports`, body);
      if (input.fault === 'exit_after_source_commit') process.exit(74);
      const ids = [];
      for (const imported of result.imports) {
        const { import: stored } = await json(`/v1/world-app/sources/imports/${imported.import_id}/result`);
        if (stored.selection_id !== selection_id || stored.selection_version !== body.selection_version) return { accepted: false };
        ids.push(stored.import_id);
      }
      return { accepted: result.imports.length === body.increment.items.length, import_ids: ids };
    },
    report: (selection_id, body) => json(`/v1/world-app/sources/${selection_id}/runs`, body),
  });
}

try { process.stdout.write(JSON.stringify(await main())); }
catch { process.stderr.write('Isolated source run failed.\n'); process.exitCode = 1; }
