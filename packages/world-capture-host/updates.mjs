// Electron/Squirrel owns package installation and signing checks. Source state is never an update target.
export class Updates {
  constructor({ updater, feed, host, internalTrial = false, onChange = () => {} }) {
    this.updater = updater;
    this.feed = internalTrial ? null : feed;
    this.host = host;
    this.onChange = onChange;
    this.installing = null;
    this.resumeCapture = false;
    this.status = internalTrial ? 'manual' : feed ? 'idle' : 'not_configured';
    for (const [event, status] of Object.entries({ 'checking-for-update': 'checking', 'update-available': 'downloading',
      'update-not-available': 'current', 'update-downloaded': 'ready', error: 'failed' })) {
      updater.on(event, () => {
        if (internalTrial) return;
        this.status = status;
        if (event === 'error' && !this.installing) void this.resume();
        onChange(this.view());
      });
    }
  }
  view() {
    return { status: this.status, message: {
      manual: '内部试用版。更新请退出后安装或替换新版；保留原账号、来源选择和处理进度。',
      not_configured: '此版本尚未接通签名更新。当前版本与来源进度保持原样。', idle: '可检查产品更新。',
      checking: '正在检查更新。', downloading: '正在准备更新，当前版本继续运行。', current: '当前已是可用版本。',
      ready: '更新已就绪，可重启安装。', busy: '已安排更新，正在完成本次处理，随后自动重启安装。',
      installing: '正在重启安装更新，原配置和来源进度保留。',
      failed: '更新未完成。当前版本与来源进度已保留，可稍后重试。',
    }[this.status] };
  }
  check() {
    if (!this.feed || ['checking', 'downloading', 'ready', 'busy', 'installing'].includes(this.status)) return this.view();
    try {
      const url = new URL(this.feed);
      if (url.protocol !== 'https:' || url.username || url.password) throw new TypeError('Use a product-owned HTTPS update feed.');
      this.updater.setFeedURL({ url: url.href });
      this.status = 'checking';
      this.updater.checkForUpdates();
    } catch { this.status = 'failed'; }
    return this.view();
  }
  async install() {
    if (this.installing || this.status !== 'ready') return this.view();
    const busy = Boolean(this.host.busy);
    this.resumeCapture = this.host.enabled;
    this.status = busy ? 'busy' : 'installing';
    this.installing = (async () => {
      try {
        // Drain the request without revoking its live authorization; block new runs meanwhile.
        await this.host.stop({ finishCurrent: true });
        if (this.status !== 'failed') {
          this.status = 'installing';
          this.updater.quitAndInstall();
        }
      } catch { this.status = 'failed'; }
      finally {
        this.installing = null;
        if (this.status === 'failed') await this.resume();
        this.onChange(this.view());
      }
    })();
    if (!busy) await this.installing;
    return this.view();
  }
  async resume() {
    if (!this.resumeCapture) return;
    this.resumeCapture = false;
    // start() rechecks current login and source authorization before reading anything.
    try { await this.host.start(); } catch { /* The capture view retains its own recovery state. */ }
    this.onChange(this.view());
  }
}
