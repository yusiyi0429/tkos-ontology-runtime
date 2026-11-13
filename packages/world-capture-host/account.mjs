import { readFile, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { renameOver } from '@tkos/world-capture/checkpoint';
import { revokeToken, signIn } from './auth.mjs';
import { osSecretStore, productionNames, testNames } from './secret-store.mjs';

const FORMAT = 'world-capture-account/1';
const KEYS = ['format', 'namespace', 'issuer', 'client_id', 'issued_at', 'scope_id', 'principal_id', 'device_id',
  'access_level', 'expires_at', 'state', 'unrevoked'];
const failures = {
  cancelled: '登录已取消，组件未启用。', timeout: '登录在 5 分钟内未完成，组件未启用。可重新连接。',
  browser_unavailable: '无法打开系统浏览器，组件未启用。',
  issuer_mismatch: '登录服务与配置的 world 不一致，已放弃本次登录。',
  registration_rejected: 'world 未接受本组件的登录登记，请稍后重试。', token_rejected: '登录未完成，请重新连接。',
  authorization_failed: '登录未完成，请重新连接。', store_unavailable: '本机安全存储不可用，未保存登录，组件未启用。',
  login_required: '登录后核对本人失败，组件未启用。', permission_denied: '当前账号没有可用权限，组件未启用。',
  connection_unavailable: '暂时无法连接或核对 world，组件未启用。请稍后重试。', disconnect_failed: '未能删除本机保存的凭证，请重试。',
};
const messages = {
  not_configured: '此版本尚未配置 world 地址，无法连接。',
  unavailable: '本机安全存储不可用，无法保存组件登录。',
  disconnected: '尚未连接。连接会打开系统浏览器登录 world，本组件单独领取自己的凭证，不使用 Agent 或其他客户端的登录。',
  connecting: '已在系统浏览器打开 world 登录页。完成后回到这里；取消或 5 分钟内未完成则不会启用。',
  connected: '已连接。凭证只保存在本机系统安全存储，到期后需要重新连接，不会自动续期。',
};
const lost = {
  pending: '组件登录已失效或到期，采集已暂停。请重新连接 world。',
  deleted: '组件登录已失效或到期，本机保存的凭证已删除，采集已暂停。请重新连接 world。',
  failed: '组件登录已失效或到期，采集已暂停。本机保存的凭证未能删除，请点“断开并删除本机凭证”重试。',
};

export const storeNames = namespace => namespace === 'test' ? testNames : productionNames;
const binding = metadata => ({ issuer: metadata.issuer, scope_id: metadata.scope_id, principal_id: metadata.principal_id,
  client_id: metadata.client_id, device_id: metadata.device_id });
const credentialName = entry => `client_id ${entry.client_id}（签发于 ${entry.issued_at}）`;
// Without scope_id the file only records this device's registered client (kept across disconnects for reuse).
const connectedLogin = value => value?.scope_id ? value : null;
// An unconfirmed revocation: non-secret identifiers only. The same credential is the same client and issue time.
const ENTRY = ['client_id', 'issued_at', 'scope_id', 'principal_id'];
const entryOf = value => Object.fromEntries(ENTRY.filter(key => typeof value?.[key] === 'string').map(key => [key, value[key]]));
const sameCredential = (a, b) => a.client_id === b.client_id && a.issued_at === b.issued_at;
// world signs 90-day access tokens; after that an unconfirmed revocation no longer matters.
const unexpired = entry => Date.now() - Date.parse(entry.issued_at) < 90 * 86400000;

async function readMetadata(file) {
  try {
    const value = JSON.parse(await readFile(file, 'utf8'));
    if (value.format !== FORMAT || Object.keys(value).some(key => !KEYS.includes(key))) return null;
    return value;
  } catch (error) { if (error.code === 'ENOENT') return null; throw error; }
}

// Uninstall path: delete this component's exact OS target without starting the UI.
export async function removeLocalLogin(directory) {
  const file = join(directory, 'account.json');
  const metadata = await readMetadata(file);
  if (!metadata) return false;
  if (connectedLogin(metadata)) await osSecretStore(storeNames(metadata.namespace)).remove(binding(metadata));
  await unlink(file);
  return true;
}

// The component's own world login: token in memory and in the exact OS target, non-secret metadata in account.json.
export class WorldAccount {
  static async open(options) {
    const account = new WorldAccount(options);
    const { unrevoked = [], ...saved } = await readMetadata(account.file) ?? {};
    account.unrevoked = Array.isArray(unrevoked) ? unrevoked.map(entryOf).filter(entry => entry.client_id && entry.issued_at && unexpired(entry)) : [];
    const own = saved.issuer === account.origin && saved.device_id === account.device_id && saved.namespace === account.namespace;
    if (own) account.client_id = saved.client_id;
    account.metadata = connectedLogin(saved);
    const foreign = account.metadata && !own;
    if (account.metadata?.state === 'login_required') {
      // A loss recorded before restart stays a loss; retry revoking and deleting a local secret that is still there.
      account.status = 'login_required';
      account.removal = 'pending';
      account.pending = account.release(account.metadata).then(() => { account.removal = 'deleted'; },
        () => { account.removal = 'failed'; }).then(() => account.record().catch(() => {})).then(() => account.changed());
    } else if (foreign) account.status = 'login_required';
    else if (account.metadata) account.schedule();
    account.storeAvailable = !!account.origin && await account.store.available();
    return account;
  }

  constructor({ directory, origin, device_id, store = null, namespace = 'production', onChange = () => {}, onExpired = () => {} }) {
    this.file = join(directory, 'account.json');
    this.origin = origin ? new URL(origin).origin : null;
    this.device_id = device_id;
    this.namespace = namespace;
    this.store = store ?? osSecretStore(storeNames(namespace));
    this.onChange = onChange;
    this.onExpired = onExpired;
    // This device's public client for the configured world, reused by every login.
    this.client_id = null;
    this.metadata = null;
    this.token = null;
    this.status = null;
    this.failure = null;
    this.orphan = null;
    // Credentials this device gave up whose revocation world did not confirm; they may work until they expire.
    // Kept in account.json until world confirms (a later revocation, or a new login of the same person and client).
    this.unrevoked = [];
    // Whether world confirmed revoking a credential this device gave up.
    this.revoked = false;
    this.removal = null;
    this.removed = false;
    this.connecting = null;
    this.pending = Promise.resolve();
  }

  view() {
    const status = !this.origin ? 'not_configured' : !this.storeAvailable ? 'unavailable' : this.login ? 'connecting'
      : this.failure ? 'failed' : this.status === 'login_required' ? 'login_required' : this.metadata ? 'connected' : 'disconnected';
    const issued_to = `world-local-capture/${this.device_id}`;
    let message = status === 'failed' ? failures[this.failure] ?? failures.authorization_failed
      : status === 'login_required' ? lost[this.removal ?? 'pending']
        : this.removed && status === 'disconnected' ? '已停止采集并删除本机保存的组件凭证。' : messages[status];
    if (status === 'failed' && this.orphan) {
      message += ` world 已为本次登录签出一枚服务端凭证（${credentialName(this.orphan)}），本机没有保存；服务端吊销未确认，凭证到期前可能仍有效，可请管理员吊销。`;
    }
    const unconfirmed = this.unrevoked.filter(unexpired).map(credentialName).join('；');
    const revocation = unconfirmed
      ? `服务端吊销未确认，凭证到期前可能仍有效，可请管理员吊销：${unconfirmed}。管理员在控制面用 list-credentials 找到 issued_to 为 ${issued_to} 的凭证，再执行 revoke-credential。`
      : status === 'connected' ? `断开或重新连接时，组件先请 world 在服务端吊销本机这枚凭证（${credentialName(this.metadata)}），再删除本机秘密。`
        : this.revoked ? '本机交还的凭证已在 world 服务端吊销。' : '';
    return { configured: !!this.origin, origin: this.origin, test: this.namespace === 'test', status, failure: this.failure,
      message, orphan: this.orphan, expires_at: status === 'connected' ? this.metadata.expires_at : null, issued_to,
      client_id: this.client_id, removed: this.removed, stored: !!this.metadata, revocation };
  }

  changed() { this.onChange(this.view()); }

  connect({ open, timeout }) {
    if (!this.origin || !this.storeAvailable || this.login) return Promise.resolve(this.view());
    this.connecting = this.attempt(open, timeout);
    return this.connecting;
  }

  async attempt(open, timeout) {
    this.failure = null;
    this.orphan = null;
    this.removed = false;
    this.revoked = false;
    this.login = new AbortController();
    const { signal } = this.login;
    this.changed();
    let issued = null;
    try {
      // Find an unusable store before world issues a credential this component could not keep.
      try { await this.store.probe(); } catch { throw Object.assign(new Error('store_unavailable'), { code: 'store_unavailable' }); }
      const result = await signIn({ origin: this.origin, device_id: this.device_id, client_id: this.client_id, open, timeout, signal,
        onClient: async client_id => {
          this.client_id = client_id;
          // With a login still stored, the file keeps that login's client until it is replaced below.
          if (!this.metadata) await this.persist();
        } })
        .catch(error => {
          if (error.client_id && error.revoked) this.revoked = true;
          else if (error.client_id) {
            issued = { client_id: error.client_id, issued_at: new Date().toISOString() };
            this.unconfirmed(issued);
          }
          throw error;
        });
      issued = { client_id: result.client_id, issued_at: new Date().toISOString(), token: result.token,
        scope_id: result.identity.scope_id, principal_id: result.identity.principal_id };
      const metadata = { format: FORMAT, namespace: this.namespace, issuer: result.issuer, client_id: result.client_id,
        issued_at: issued.issued_at, scope_id: result.identity.scope_id, principal_id: result.identity.principal_id,
        device_id: this.device_id, access_level: result.identity.access_level, expires_at: result.identity.expires_at };
      // The new login replaces the stored one: revoke the token this device held, then delete it (the same OS target
      // when the client and person are the same), before keeping the new one.
      await this.pending;
      if (this.metadata) {
        const previous = this.metadata;
        clearTimeout(this.timer);
        this.metadata = null;
        await this.release(previous, this.token).catch(() => {});
        this.token = null;
        this.status = null;
        this.removal = null;
      }
      // world already revoked this person's earlier credentials from the same client.
      this.unrevoked = this.unrevoked.filter(entry => !(entry.client_id === result.client_id
        && entry.scope_id === metadata.scope_id && entry.principal_id === metadata.principal_id));
      await this.persist();
      if (signal.aborted) throw Object.assign(new Error('cancelled'), { code: 'cancelled' });
      try {
        await this.store.write(binding(metadata), result.token);
        if (await this.store.read(binding(metadata)) !== result.token) throw new Error('read-back mismatch');
      } catch {
        await this.store.remove(binding(metadata)).catch(() => {});
        throw Object.assign(new Error('store_unavailable'), { code: 'store_unavailable' });
      }
      if (signal.aborted) {
        await this.store.remove(binding(metadata)).catch(() => {});
        throw Object.assign(new Error('cancelled'), { code: 'cancelled' });
      }
      await this.save(metadata);
      this.metadata = metadata;
      this.token = result.token;
      this.schedule();
    } catch (error) {
      this.failure = failures[error.code] ? error.code : 'authorization_failed';
      // A credential world issued but this device does not keep: revoke it now.
      if (issued?.token) {
        const { token, ...entry } = issued;
        if (await revokeToken({ origin: this.origin, client_id: entry.client_id, token })) { this.revoked = true; issued = null; }
        else { issued = entry; this.unconfirmed(entry); }
      }
      this.orphan = issued;
      await this.record().catch(() => {});
    } finally {
      this.login = null;
      this.changed();
    }
    return this.view();
  }

  cancel() { this.login?.abort(); }

  async save(metadata) {
    const value = this.unrevoked.length ? { ...metadata, unrevoked: this.unrevoked.map(entryOf) } : metadata;
    await writeFile(this.file + '.tmp', JSON.stringify(value), { mode: 0o600 });
    await renameOver(this.file + '.tmp', this.file);
  }

  // account.json without a stored login: the registered client and unconfirmed revocations, or nothing.
  async persist() {
    if (this.metadata) return;
    if (this.client_id || this.unrevoked.length) {
      await this.save({ format: FORMAT, namespace: this.namespace, issuer: this.origin, client_id: this.client_id, device_id: this.device_id });
    } else await unlink(this.file).catch(error => { if (error.code !== 'ENOENT') throw error; });
  }

  // Write account.json as things stand.
  async record() { if (this.metadata) await this.save(this.metadata); else await this.persist(); }

  unconfirmed(entry) {
    entry = entryOf(entry);
    if (!this.unrevoked.some(other => sameCredential(other, entry))) this.unrevoked.push(entry);
  }

  async credential() {
    if (!this.metadata) throw new Error('not_connected');
    if (this.status === 'login_required') throw new Error('login_required');
    if (Date.parse(this.metadata.expires_at) <= Date.now()) { this.loginRequired(); throw new Error('login_required'); }
    if (!this.token) {
      let stored;
      try { stored = await this.store.read(binding(this.metadata)); }
      catch { throw new Error('connection_unavailable'); }
      if (!stored) { this.loginRequired(); throw new Error('login_required'); }
      this.token = stored;
    }
    return this.token;
  }

  // 401 or expiry: stop using this credential, record the loss (status only) and delete the local secret.
  loginRequired() {
    if (!this.metadata || this.status === 'login_required') return;
    this.status = 'login_required';
    this.removal = 'pending';
    const token = this.token;
    this.token = null;
    clearTimeout(this.timer);
    this.metadata = { ...this.metadata, state: 'login_required' };
    const metadata = this.metadata;
    this.pending = (async () => {
      await this.save(metadata).catch(() => {});
      try { await this.release(metadata, token); this.removal = 'deleted'; } catch { this.removal = 'failed'; }
      if (this.metadata === metadata) await this.save(metadata).catch(() => {});
      this.changed();
    })();
    this.changed();
  }

  async forget(metadata) { await this.store.remove(binding(metadata)); }

  // Give up a stored login: ask world to revoke its token (best effort; a failed revocation is recorded, not fatal),
  // then delete the local secret. Throws only when the deletion fails.
  async release(metadata, token = null) {
    token ??= await this.store.read(binding(metadata)).catch(() => null);
    const entry = entryOf(metadata);
    if (token && await revokeToken({ origin: metadata.issuer, client_id: metadata.client_id, token })) {
      this.revoked = true;
      this.unrevoked = this.unrevoked.filter(other => !sameCredential(other, entry));
    // No token left after a recorded loss: its revocation was already tried (and is listed if it failed).
    } else if (token || metadata.state !== 'login_required') this.unconfirmed(entry);
    await this.forget(metadata);
  }

  schedule() {
    clearTimeout(this.timer);
    const remaining = Date.parse(this.metadata.expires_at) - Date.now();
    // setTimeout holds at most ~24.8 days; longer lifetimes re-arm.
    this.timer = setTimeout(() => {
      if (Date.parse(this.metadata?.expires_at) > Date.now()) { this.schedule(); return; }
      this.loginRequired();
      this.onExpired();
    }, Math.max(0, Math.min(remaining, 2 ** 31 - 1)));
  }

  // The caller stops capture first; a login in progress is cancelled and awaited, then world is asked to revoke the
  // stored token and the exact target is removed. account.json keeps only the registered client.
  async disconnect() {
    this.cancel();
    await this.connecting;
    await this.pending;
    clearTimeout(this.timer);
    if (this.metadata) {
      const unrevoked = [...this.unrevoked];
      try { await this.release(this.metadata, this.token); }
      catch {
        this.unrevoked = unrevoked;
        this.failure = 'disconnect_failed';
        this.changed();
        return this.view();
      }
    }
    this.token = null;
    this.metadata = null;
    await this.persist();
    this.orphan = null;
    this.status = null;
    this.failure = null;
    this.removal = null;
    this.removed = true;
    this.changed();
    return this.view();
  }

  close() { this.cancel(); clearTimeout(this.timer); }
}
