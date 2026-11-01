const $ = id => document.getElementById(id);
const labels = { not_connected:'未连接', source_required:'待选择来源', awaiting_extraction:'待提炼', login_required:'需重新登录',
  permission_denied:'授权已变化', connection_unavailable:'连接中断', source_location_changed:'需重新选择', stopped:'已停止',
  ready:'已就绪', running:'正在处理', accepted:'正在采集', gap:'覆盖有缺口' };
const date = (value, timeZone) => value ? new Date(value).toLocaleString('zh-CN', { hour12:false, ...(timeZone ? { timeZone } : {}) }) : '尚无覆盖回执';

function render(state) {
  $('version').textContent = `v${state.version}`;
  $('message').textContent = state.message;
  if (state.startup_failed) {
    for (const button of document.querySelectorAll('button')) button.disabled = true;
    $('status').textContent = '设置需恢复';
    return;
  }
  $('status').textContent = labels[state.status] ?? '需处理';
  $('status').classList.toggle('active', state.enabled);
  $('person').textContent = state.person?.person ?? '尚未连接';
  $('company').textContent = state.person?.company ?? '连接后核对';
  $('device').textContent = state.device_id;
  const account = state.account;
  $('world-origin').hidden = !account.test;
  $('world-origin').textContent = account.test ? `测试 world：${account.origin}` : '';
  $('account-message').textContent = account.message;
  $('expires').textContent = account.expires_at ? date(account.expires_at) : '未连接';
  $('connect').textContent = account.status === 'login_required' ? '重新连接 world' : '连接 world';
  $('connect').hidden = ['connecting', 'connected'].includes(account.status);
  $('connect').disabled = !['disconnected', 'login_required', 'failed'].includes(account.status);
  $('cancel-connect').hidden = account.status !== 'connecting';
  $('disconnect').hidden = !account.stored;
  $('revocation').hidden = !account.revocation;
  $('revocation').textContent = account.revocation;
  $('format').value = state.source_format;
  $('format').disabled = state.enabled;
  $('location').textContent = state.location ?? '尚未选择目录';
  $('folder').disabled = state.enabled;
  $('selection').replaceChildren(...[new Option(state.choices.length ? '选择已确认的来源' : '连接后选择获准来源', ''),
    ...state.choices.map(item => new Option(item.title, item.id))]);
  $('selection').value = state.selection_id ?? '';
  $('selection').disabled = state.enabled || !state.location || !state.choices.length;
  $('history').textContent = state.history ? `${date(state.history.start_at, state.history.time_zone)} → ${state.history.end_at ? date(state.history.end_at, state.history.time_zone) : '持续增量'} (${state.history.time_zone})` : '尚未确认';
  $('start').disabled = state.enabled || !state.can_start;
  $('stop').disabled = !state.enabled;
  $('cutoff').textContent = date(state.observed_at);
  $('coverage-state').textContent = state.enabled ? '仅证明回执时点' : '未在采集';
  const pending = state.extraction;
  $('extraction').textContent = !pending ? '提炼由在线 Agent 完成；启用后在此显示待提炼数量。'
    : pending.pending || pending.submitted ? `待原来源 Agent 提炼 ${pending.pending} 项${pending.since ? `（最早自 ${date(pending.since)}）` : ''}`
      + `${pending.submitted ? `，已交回待送出 ${pending.submitted} 项` : ''}；处理完成前覆盖不完整。` : '没有待提炼的变化。';
  $('conditions').textContent = state.background;
  $('update-message').textContent = state.updates.message;
  $('check-update').disabled = ['manual','not_configured','checking','downloading','ready','busy','installing'].includes(state.updates.status);
  $('install-update').hidden = !['ready','busy'].includes(state.updates.status);
}

async function action(work) {
  try { render(await work()); }
  catch { $('message').textContent = '这项操作未完成，原设置与进度已保留。请重试或联系维护方。'; }
}
$('connect').onclick = () => action(window.worldCapture.connect);
$('cancel-connect').onclick = () => action(window.worldCapture.cancelConnect);
$('disconnect').onclick = () => action(window.worldCapture.disconnect);
$('folder').onclick = () => action(() => window.worldCapture.chooseFolder($('format').value));
$('selection').onchange = () => action(() => window.worldCapture.chooseSelection($('selection').value));
$('start').onclick = () => action(window.worldCapture.start);
$('stop').onclick = () => action(window.worldCapture.stop);
$('check-update').onclick = () => action(window.worldCapture.checkUpdate);
$('install-update').onclick = () => action(window.worldCapture.installUpdate);
window.worldCapture.onChange(() => action(window.worldCapture.state));
await action(window.worldCapture.state);
