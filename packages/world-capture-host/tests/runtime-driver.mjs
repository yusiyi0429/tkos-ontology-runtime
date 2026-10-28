import { CaptureHost } from '../host.mjs';
import { runtimeConnection } from '../connection.mjs';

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
  const host = await CaptureHost.open({ directory: input.directory, version: '0.1.0', connection });
  if (!input.resume) {
    await host.chooseLocation(input.root, 'codex-rollout-jsonl/1');
    await host.chooseSelection(input.selection_id);
  }
  await host.start();
  const view = host.view();
  await host.stop();
  process.stdout.write(JSON.stringify({ status: view.status, enabled: view.enabled, device_id: view.device_id,
    observed_at: view.observed_at, selection_id: view.selection_id }));
} catch { process.stderr.write('Isolated component run failed.\n'); process.exitCode = 1; }
