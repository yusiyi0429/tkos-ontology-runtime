import { readFile, rename, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { signIn } from './auth.mjs';
import { osSecretStore, productionNames, testNames } from './secret-store.mjs';

const FORMAT = 'world-capture-account/1';
const KEYS = ['format', 'namespace', 'issuer', 'client_id', 'issued_at', 'scope_id', 'principal_id', 'device_id',
  'access_level', 'expires_at', 'state'];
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
  await osSecretStore(storeNames(metadata.namespace)).remove(binding(metadata));
  await unlink(file);
  return true;
}

// The component's own world login: token in memory and in the exact OS target, non-secret metadata in account.json.
export class WorldAccount {
  static async open(options) {
    const account = new WorldAccount(options);
    account.metadata = await readMetadata(account.file);
    const foreign = account.metadata && (account.metadata.issuer !== account.origin || account.metadata.device_id !== account.device_id
      || account.metadata.namespace !== account.namespace);
    if (account.metadata?.state === 'login_required') {
      // A loss recorded before restart stays a loss; retry deleting the local secret.
      account.status = 'login_required';
      account.removal = 'pending';
      account.pending = account.forget(account.metadata).then(() => { account.removal = 'deleted'; },
        () => { account.removal = 'failed'; }).then(() => account.changed());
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
    this.metadata = null;
    this.token = null;
    this.status = null;
    this.failure = null;
    this.orphan = null;
    // Credentials this device no longer keeps but world still honours until they expire or are revoked.
    this.released = [];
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
      message += ` world 已为本次登录签出一枚服务端凭证（${credentialName(this.orphan)}），本机没有保存；请管理员吊销。`;
    }
    const named = [this.metadata, ...this.released].filter(Boolean)
      .filter((entry, index, all) => all.findIndex(other => other.client_id === entry.client_id) === index).map(credentialName).join('；');
    return { configured: !!this.origin, origin: this.origin, test: this.namespace === 'test', status, failure: this.failure,
      message, orphan: this.orphan, expires_at: status === 'connected' ? this.metadata.expires_at : null, issued_to,
      removed: this.removed, stored: !!this.metadata,
      revocation: `删除或替换本机凭证都不等于在 world 服务端吊销：world 尚未开放自助吊销，凭证在到期前仍然有效。${named ? `涉及的凭证：${named}。` : ''}如需立即收回，请管理员在控制面用 list-credentials 找到 issued_to 为 ${issued_to} 的凭证并执行 revoke-credential。` };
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
    this.login = new AbortController();
    const { signal } = this.login;
    this.changed();
    let issued = null;
    try {
      // Find an unusable store before world issues a credential this component could not keep.
      try { await this.store.probe(); } catch { throw Object.assign(new Error('store_unavailable'), { code: 'store_unavailable' }); }
      const result = await signIn({ origin: this.origin, device_id: this.device_id, open, timeout, signal })
        .catch(error => { if (error.client_id) issued = { client_id: error.client_id, issued_at: new Date().toISOString() }; throw error; });
      issued = { client_id: result.client_id, issued_at: new Date().toISOString() };
      const metadata = { format: FORMAT, namespace: this.namespace, issuer: result.issuer, client_id: result.client_id,
        issued_at: issued.issued_at, scope_id: result.identity.scope_id, principal_id: result.identity.principal_id,
        device_id: this.device_id, access_level: result.identity.access_level, expires_at: result.identity.expires_at };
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
      const previous = this.metadata;
      this.metadata = metadata;
      this.token = result.token;
      this.status = null;
      this.removal = null;
      if (previous && JSON.stringify(binding(previous)) !== JSON.stringify(binding(metadata))) {
        this.released.push(previous);
        await this.forget(previous).catch(() => {});
      }
      this.schedule();
    } catch (error) {
      this.failure = failures[error.code] ? error.code : 'authorization_failed';
      this.orphan = issued;
      if (issued) this.released.push(issued);
    } finally {
      this.login = null;
      this.changed();
    }
    return this.view();
  }

  cancel() { this.login?.abort(); }

  async save(metadata) {
    await writeFile(this.file + '.tmp', JSON.stringify(metadata), { mode: 0o600 });
    await rename(this.file + '.tmp', this.file);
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
    this.token = null;
    clearTimeout(this.timer);
    this.metadata = { ...this.metadata, state: 'login_required' };
    const metadata = this.metadata;
    this.pending = (async () => {
      await this.save(metadata).catch(() => {});
      try { await this.forget(metadata); this.removal = 'deleted'; } catch { this.removal = 'failed'; }
      this.changed();
    })();
    this.changed();
  }

  async forget(metadata) { await this.store.remove(binding(metadata)); }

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

  // The caller stops capture first; a login in progress is cancelled and awaited, then the exact target and the
  // metadata are removed.
  async disconnect() {
    this.cancel();
    await this.connecting;
    await this.pending;
    clearTimeout(this.timer);
    this.token = null;
    if (this.metadata) {
      try { await this.forget(this.metadata); }
      catch { this.failure = 'disconnect_failed'; this.changed(); return this.view(); }
    }
    await unlink(this.file).catch(error => { if (error.code !== 'ENOENT') throw error; });
    if (this.metadata) this.released.push(this.metadata);
    this.orphan = null;
    this.metadata = null;
    this.status = null;
    this.failure = null;
    this.removal = null;
    this.removed = true;
    this.changed();
    return this.view();
  }

  close() { this.cancel(); clearTimeout(this.timer); }
}
