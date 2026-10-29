import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import { WorldAccount } from '../account.mjs';
import { runtimeConnection } from '../connection.mjs';
import { CaptureHost } from '../host.mjs';

// Driven by tests/test_world_capture_login_db.py against an isolated Runtime. The component token stays in this
// process (test memory store); stdout carries only statuses and identifiers. After the first line (the setup), each
// line is a command: connect, check or disconnect; each answers one JSON line.
const lines = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const next = async () => (await lines.next()).value;
const emit = value => process.stdout.write(JSON.stringify(value) + '\n');
const unescape = value => value.replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');

try {
  const input = JSON.parse(await next());
  if (!/^http:\/\/127\.0\.0\.1:[0-9]+$/.test(input.origin)) throw new Error('Use the isolated Runtime.');
  // Stands in for the member's browser on the Runtime's real login page.
  const browser = async url => {
    const authorize = await fetch(url, { redirect: 'manual' });
    const login = new URL(authorize.headers.get('location'), url);
    const form = await fetch(login, { redirect: 'manual' });
    const cookie = form.headers.getSetCookie().map(value => value.split(';')[0]).join('; ');
    const hidden = Object.fromEntries([...(await form.text()).matchAll(/<input type="hidden" name="([^"]+)" value="([^"]*)">/g)]
      .map(([, name, value]) => [name, unescape(value)]));
    const answer = await fetch(new URL('/oauth/login', url), { method: 'POST', redirect: 'manual',
      headers: { Cookie: cookie, 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ ...hidden, email: input.email, password: input.password }) });
    await fetch(answer.headers.get('location'));
  };
  const items = new Map();
  const store = { available: async () => true, probe: async () => true, write: async (b, v) => { items.set(JSON.stringify(b), v); },
    read: async b => items.get(JSON.stringify(b)) ?? null, remove: async b => items.delete(JSON.stringify(b)) };
  let account;
  const connection = runtimeConnection({ origin: input.origin, credential: () => account.credential(),
    onLoginRequired: () => account.loginRequired() });
  const host = await CaptureHost.open({ directory: input.directory, version: '0.1.0', connection });
  account = await WorldAccount.open({ directory: input.directory, origin: input.origin, device_id: host.settings.device_id,
    store, namespace: 'test' });
  const saved = async () => Object.keys(JSON.parse(await readFile(join(input.directory, 'account.json'), 'utf8'))).sort();
  for (let command = await next(); command; command = await next()) {
    if (command === 'connect') {
      const connected = await account.connect({ open: browser, timeout: 30000 });
      const first = await host.refresh();
      emit({ account: connected.status, failure: connected.failure, host: first.status, device_id: host.settings.device_id,
        principal_id: first.person?.principal_id ?? null, scope_id: first.person?.scope_id ?? null, stored: items.size,
        expires_at: connected.expires_at, issued_to: connected.issued_to, client_id: connected.client_id });
    } else if (command === 'check') {
      const second = await host.refresh();
      for (let waited = 0; items.size && waited < 5000; waited += 20) await new Promise(resolve => setTimeout(resolve, 20));
      emit({ account: account.view().status, host: second.status, stored: items.size });
    } else if (command === 'disconnect') {
      await host.stop();
      const view = await account.disconnect();
      emit({ account: view.status, stored: items.size, revocation: view.revocation, client_id: view.client_id, saved: await saved() });
    } else throw new Error('Unknown command.');
  }
  account.close();
  await host.stop();
} catch { emit({ error: 'driver_failed' }); process.exitCode = 1; }
