import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { randomBytes, randomUUID } from 'node:crypto';
import { readFile, readdir, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { test } from 'node:test';
import { promisify } from 'node:util';
import { encodedBridge, osSecretStore, testNames } from '../secret-store.mjs';

// Windows CI only, after the workflow enables PowerShell Module Logging (*), Script Block Logging and Transcription
// with CAPTURE_POWERSHELL_TRANSCRIPTS as the transcript directory.
const transcripts = process.env.CAPTURE_POWERSHELL_TRANSCRIPTS;
const runnable = process.platform === 'win32' && !!transcripts;
const bridgeCommand = `-EncodedCommand ${encodedBridge.slice(0, 200)}`;

// Collects PowerShell events and transcripts since `since`. The scanner writes events straight to the console, so
// its own pipeline never re-logs them; its process id is reported so its events and transcript can be excluded.
async function audit(since) {
  const powershell = join(process.env.SystemRoot, 'System32/WindowsPowerShell/v1.0/powershell.exe');
  const script = `$since = [DateTime]::Parse('${since.toISOString()}').ToUniversalTime().ToLocalTime()
[Console]::Out.Write(('scanner {0}' -f $PID))
foreach ($log in 'Microsoft-Windows-PowerShell/Operational', 'Windows PowerShell') {
  Get-WinEvent -FilterHashtable @{ LogName = $log; StartTime = $since } -ErrorAction SilentlyContinue | ForEach-Object {
    [Console]::Out.Write(('{0}{1} {2}{3}{4}' -f [char]30, $_.Id, $_.ProcessId, [char]31, $_.Message))
  }
}`;
  const { stdout } = await promisify(execFile)(powershell, ['-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
    { windowsHide: true, maxBuffer: 512 << 20 });
  const [head, ...records] = stdout.split('\x1e');
  const scanner = Number(head.match(/scanner (\d+)/)[1]);
  const events = records.map(record => {
    const [ids, message = ''] = record.split('\x1f');
    const [id, pid] = ids.split(' ').map(Number);
    return { id, pid, message };
  }).filter(event => event.pid !== scanner);
  const files = [];
  for (const entry of await readdir(transcripts, { recursive: true, withFileTypes: true })) {
    if (!entry.isFile()) continue;
    const path = join(entry.parentPath, entry.name);
    if ((await stat(path)).mtimeMs < since.getTime()) continue;
    const raw = await readFile(path);
    const text = raw.toString('utf8') + raw.toString('utf16le');
    const pid = Number(text.match(/Process ID: (\d+)/)?.[1]);
    if (pid !== scanner) files.push({ pid, text });
  }
  return {
    events, files,
    // Module Logging (4103) of the bridge's own Add-Type, i.e. the cmdlet path the old bridge leaked through.
    bridge4103: events.filter(event => event.id === 4103 && /CommandInvocation\(Add-Type\)/.test(event.message)
      && event.message.includes('public static class WorldCaptureCredential')),
    bridge4104: events.filter(event => event.id === 4104 && event.message.includes('public static class WorldCaptureCredential')),
    bridgeTranscripts: files.filter(file => file.text.includes(bridgeCommand)),
  };
}

function assertAudited(t, found) {
  t.diagnostic(`bridge 4103 events: ${found.bridge4103.length}; bridge 4104 events: ${found.bridge4104.length}; `
    + `bridge transcripts: ${found.bridgeTranscripts.length} of ${found.files.length}`);
  assert.ok(found.bridge4103.length > 0, 'Module Logging (4103) did not record the credential bridge.');
  assert.ok(found.bridge4104.length > 0, 'Script Block Logging (4104) did not record the credential bridge.');
  assert.ok(found.bridgeTranscripts.length > 0, 'No transcript of a credential bridge process was written.');
}

function assertAbsent(found, forms) {
  for (const form of forms) {
    assert.equal(found.events.some(event => event.message.includes(form)), false, 'A PowerShell event contains a secret.');
    assert.equal(found.files.some(file => file.text.includes(form)), false, 'A PowerShell transcript contains a secret.');
  }
}

const base64Prefix = text => Buffer.from(text.slice(0, text.length - text.length % 3)).toString('base64');

test('audited PowerShell records the credential bridge but never the secret', { skip: !runnable && 'Windows CI with PowerShell auditing only.', timeout: 300000 }, async t => {
  const since = new Date(Date.now() - 5000);
  const suffix = randomUUID();
  const store = osSecretStore({ service: `${testNames.service}.${suffix}`, target: `${testNames.target}/${suffix}` });
  const binding = { issuer: 'https://world.example', scope_id: randomUUID(), principal_id: randomUUID(), client_id: 'audit-client', device_id: randomUUID() };
  const token = `AUDIT_${randomBytes(32).toString('base64url')}`;
  await store.probe();
  await store.write(binding, token);
  assert.equal(await store.read(binding), token);
  assert.equal(await store.remove(binding), true);
  const found = await audit(since);
  assertAudited(t, found);
  assertAbsent(found, [token, Buffer.from(token).toString('base64'), Buffer.from(token, 'utf16le').toString('base64')]);
});

// The workflow repeats this at the end of the Windows job, covering bridge calls from the desktop, packaged, installed
// and uninstall steps; their synthetic tokens share these prefixes.
test('the whole audited run never recorded a synthetic component token', { skip: !(runnable && process.env.CAPTURE_POWERSHELL_AUDIT_SINCE) && 'Windows CI with PowerShell auditing only.', timeout: 300000 }, async t => {
  const found = await audit(new Date(process.env.CAPTURE_POWERSHELL_AUDIT_SINCE));
  assertAudited(t, found);
  const prefixes = ['SYNTHETIC_COMPONENT_TOKEN_', 'SYNTHETIC_STORE_VALUE', 'AUDIT_'];
  assertAbsent(found, [...prefixes, ...prefixes.map(base64Prefix)]);
});
