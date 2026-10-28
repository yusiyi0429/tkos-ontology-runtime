// Electron/Squirrel owns installation, signing checks and rollback. Source state is never an update target.
export class Updates {
  constructor({ updater, feed, host, onChange = () => {} }) {
    this.updater = updater;
    this.feed = feed;
    this.host = host;
    this.onChange = onChange;
    this.status = feed ? 'idle' : 'not_configured';
    for (const [event, status] of Object.entries({ 'checking-for-update': 'checking', 'update-available': 'downloading',
      'update-not-available': 'current', 'update-downloaded': 'ready', error: 'failed' })) {
      updater.on(event, () => { this.status = status; onChange(this.view()); });
    }
  }
  view() {
    return { status: this.status, message: {
      not_configured: '此版本尚未接通签名更新。当前版本与来源进度保持原样。', idle: '可检查产品更新。',
      checking: '正在检查更新。', downloading: '正在准备更新，当前版本继续运行。', current: '当前已是可用版本。',
      ready: '更新已就绪，可停止采集后重启安装。', busy: '正在完成本次处理，完成后可重启安装更新。',
      failed: '更新未完成。当前版本与来源进度已保留，可稍后重试。',
    }[this.status] };
  }
  check() {
    if (!this.feed || ['checking', 'downloading'].includes(this.status)) return this.view();
    const url = new URL(this.feed);
    if (url.protocol !== 'https:' || url.username || url.password) throw new TypeError('Use a product-owned HTTPS update feed.');
    try {
      this.updater.setFeedURL({ url: url.href });
      this.status = 'checking';
      this.updater.checkForUpdates();
    } catch { this.status = 'failed'; }
    return this.view();
  }
  async install() {
    if (!['ready', 'busy'].includes(this.status)) return this.view();
    if (this.host.busy) { this.status = 'busy'; return this.view(); }
    await this.host.stop();
    try { this.updater.quitAndInstall(); }
    catch { this.status = 'failed'; }
    return this.view();
  }
}
