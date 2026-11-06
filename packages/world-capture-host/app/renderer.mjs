const $ = id => document.getElementById(id);
const api = window.worldCapture;
const weekdays = ['一', '二', '三', '四', '五', '六', '日'];
const extractCommand = { 'codex-rollout-jsonl/1': '$world-source-extract', 'claude-session-jsonl/1': '/world:world-source-extract' };
// Pending extraction is normal for a while; past this the person is asked to open the original Agent.
const EXTRACTION_WAIT = 30 * 60 * 1000;
const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
const day = value => { const date = new Date(value); return `${date.getMonth() + 1}/${date.getDate()}`; };
const clock = value => {
  const date = new Date(value);
  const time = date.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false });
  return date.toDateString() === new Date().toDateString() ? time : `${day(value)} ${time}`;
};

let state = null;
// What the person is choosing in the window; nothing here is sent until they confirm.
const draft = { editing: false, format: null, root: null, kept: null, picked: null, targets: [], targetsState: 'unread',
  selected: new Set(), workdays: null, suggested: null, start_date: null, mode: 'reuse', problem: null };

function setupNeeded() {
  if (draft.editing) return true;
  const account = state.account.status;
  return !(['connected', 'login_required', 'connecting'].includes(account) && state.selection_id && state.location);
}

// Collected = delivered + waiting for the Agent + handed back and waiting to be sent. Delivered also counts the entries
// the Agent judged to need no write, which is why the person cannot expect that many records in world.
function backlog(extraction) {
  if (!extraction) return null;
  const { delivered, pending, submitted } = extraction;
  return `已采到 ${delivered + pending + submitted} 条 · 待整理 ${pending} · 已送出 ${delivered}（含判为无需写入的）`;
}

// The one status line: green is normal, orange needs the person, grey is stopped. Only one button, for the one thing to do.
function line() {
  const account = state.account.status;
  const label = state.source_label;
  if (account === 'connecting') return { tone: 'grey', title: '正在等待浏览器登录', detail: '在浏览器里完成登录后自动接着采。', action: ['取消登录', api.cancelConnect] };
  if (account === 'login_required' || state.status === 'login_required') {
    return { tone: 'orange', title: '采集已暂停：登录到期', detail: '重新登录后自动接着采，不会漏。', action: ['重新连接', api.connect] };
  }
  if (account !== 'connected') return { tone: 'grey', title: '未连接 world', detail: state.account.message, action: ['连接 world', api.connect] };
  if (state.status === 'source_location_changed') {
    return { tone: 'orange', title: '采集已暂停：来源位置变了', detail: `找不到原来的 ${label} 会话文件夹，或它换了位置。`, action: ['重新选择', editSetup] };
  }
  if (state.status === 'permission_denied') {
    return { tone: 'orange', title: '采集已暂停：授权变了', detail: '来源授权或你的角色有变化。在 Agent 里问「world 同步情况」核对。' };
  }
  if (state.capture_enabled && state.status === 'connection_unavailable') {
    return { tone: 'orange', title: '连接中断，正在自动重试', detail: '原进度已保留。', action: ['立即重试', api.retry] };
  }
  if (state.capture_enabled && state.status === 'gap' && state.gap === 'no_matching_files') {
    return { tone: 'orange', title: `还没有找到 ${label} 会话`, detail: `在 ${label} 里工作一次后，点重试或等它自动接着采。`, action: ['重试', api.retry] };
  }
  if (state.capture_enabled && state.status === 'gap') {
    return { tone: 'orange', title: '这次采集没有完整送达', detail: '原进度已保留，可以再试一次。', action: ['重试', api.retry] };
  }
  const pending = state.extraction;
  const waiting = state.enabled && pending?.pending ? pending.pending : 0;
  // While background rounds can handle it, waiting extraction is normal and stays green; the person is asked only when
  // extraction is manual here (off, or not this Agent or system) or the last background round failed.
  const automatic = state.auto_extract && state.auto_supported && !state.auto?.failed && !state.auto_silent;
  if (waiting && !automatic && pending.since && Date.now() - Date.parse(pending.since) > EXTRACTION_WAIT) {
    const command = extractCommand[state.source_format];
    return { tone: 'orange', title: `${waiting} 条进展等整理超过 30 分钟`,
      detail: (state.auto_extract && state.auto_silent ? `${label} 里的自动整理没有运行，可能需要更新或信任 world 插件。`
        : state.auto_extract && state.auto?.failed ? '上次后台整理没有完成。' : '')
        + (command ? `打开 ${label}，输入 ${command}。` : `打开 ${label}，调用 world-source-extract。`),
      action: command ? ['复制指令', api.copyExtract] : null };
  }
  if (state.enabled) {
    const parts = [state.observed_at ? `最近一次 ${clock(state.observed_at)}` : '正在第一次检查', label,
      `记到 ${state.targets} 个任务`, state.history ? `从 ${day(state.history.start_at)} 起` : null,
      waiting && automatic ? `等下次用 ${label} 时整理` : null];
    return { tone: 'green', title: '正在采集', detail: parts.filter(Boolean).join(' · '), backlog: backlog(pending) };
  }
  if (state.capture_enabled) return { tone: 'grey', title: '正在恢复采集', detail: '先核对登录和来源授权。' };
  return { tone: 'grey', title: '采集已停止', detail: '原来源和进度都保留。', action: ['开始采集', api.start] };
}

function renderDaily() {
  const current = line();
  $('line').className = `line tone-${current.tone}`;
  $('line-title').textContent = current.title;
  $('line-detail').textContent = current.detail ?? '';
  $('line-backlog').hidden = !current.backlog;
  $('line-backlog').textContent = current.backlog ?? '';
  $('line-action').hidden = !current.action;
  if (current.action) {
    $('line-action').textContent = current.action[0];
    $('line-action').onclick = () => run(current.action[1]);
  }
  const unread = archiveUnread();
  $('archive-hint').hidden = !unread;
  $('archive-hint').textContent = unread ? `现在只读 ${state.archive_hint.reads} 文件夹，不含 ${unread}。要连 ${unread} 里的会话一起读，请点「修改」，在第 3 步选「在这里重新选」并确认。` : '';
  $('source-value').textContent = state.source_label;
  $('targets-value').textContent = `${state.targets} 个`;
  $('open-at-login').checked = state.open_at_login;
  $('account-value').textContent = state.person ? `${state.person.person} · ${state.person.company}` : '未连接';
  $('disconnect').hidden = !state.account.stored;
  $('stop').hidden = !state.capture_enabled;
}

function renderDetails() {
  $('version').textContent = `v${state.version}`;
  $('update-message').textContent = state.updates.message;
  $('check-update').disabled = ['manual', 'not_configured', 'checking', 'downloading', 'ready', 'busy', 'installing'].includes(state.updates.status);
  $('install-update').hidden = !['ready', 'busy'].includes(state.updates.status);
  if (state.startup_failed) return;
  $('device').textContent = state.device_id;
  $('expires').textContent = state.account.expires_at ? new Date(state.account.expires_at).toLocaleString('zh-CN', { hour12: false }) : '未连接';
  $('source-id').textContent = state.source_id ?? '—';
  $('location').textContent = [state.location, ...(state.also_locations ?? [])].filter(Boolean).join('\n') || '—';
  for (const id of ['world-origin', 'world-origin-label']) $(id).hidden = !state.account.test;
  $('world-origin').textContent = state.account.test ? state.account.origin : '';
  $('auto-extract').checked = state.auto_extract;
  const auto = state.auto;
  $('auto-last').textContent = !state.auto_extract ? '已关闭：待提炼需要在 Agent 里手动整理。'
    : auto?.running ? '正在后台整理…'
      : auto?.last ? `最近一次 ${clock(auto.last.started_at)}，交回 ${auto.last.accepted} 条；今天 ${auto.today.rounds} 轮` : '还没有运行过。';
  $('revocation').hidden = !state.account.revocation;
  $('revocation').textContent = state.account.revocation;
}

// What step 3 can keep instead of a new confirmation: the choice this window confirmed on this device for this kind of
// session, when only the folder changes. The host binds no other kind of choice, so a current one with its dates is it.
function reusable() {
  return draft.editing && state.selection_id && draft.format === state.source_format && state.history
    ? `沿用当前设置（从 ${day(state.history.start_at)} 起 · 记到 ${state.targets} 个任务）` : null;
}

// The folder names an earlier confirmation does not cover; the setting keeps reading the first folder meanwhile.
const archiveUnread = () => state.archive_hint?.not_read?.join('、') || null;

// Which folders a default location reads, as the window says them: both are named whether or not they exist yet, the
// same as in the confirmation, and the one that is missing says so.
function folderNote(item) {
  const names = item.folders.map(folder => folder.name);
  return `读取 ${names.join(' 和 ')} ${names.length > 1 ? '两个文件夹' : '文件夹'}里的会话，包括压缩过的（.jsonl.zst）。`
    + item.folders.filter(folder => !folder.found).map(folder => `${folder.name} 现在还没有，有了之后重启本组件才会一起读。`).join('');
}

// The sentence beside the confirm button says what that one click lets the component read. For Codex it is the clause
// the confirmation will carry, built by the host from the same folders, so the two cannot differ. A folder picked in
// 「其他位置…」 is read alone, whatever its path. Keeping the current setting asks for nothing new.
function consentText() {
  const item = state.locations.find(entry => entry.format === draft.format);
  if (reusable() && draft.mode === 'reuse') {
    return draft.root !== null ? '点确认：沿用原来的确认，只把读取的位置换成你选的这个文件夹，进展仍记到原来的任务。'
      : '点确认：沿用原来的确认，读取范围和任务都不变。';
  }
  if (draft.format !== 'codex-rollout-jsonl/1') return '点确认即本人同意：读取所选来源，进展记到这些任务。';
  const scope = (draft.root !== null ? state.picked_scope?.[draft.format] : item?.scope) ?? '';
  return `点确认即本人同意：读取本机 ${item?.label ?? 'Codex'} 会话${scope}，进展记到这些任务。`;
}

function renderSetup() {
  const account = state.account;
  const connected = account.status === 'connected' && !!state.person;
  $('num-connect').textContent = connected ? '✓' : '1';
  $('num-connect').classList.toggle('done', connected);
  $('setup-account').textContent = connected ? `${state.person.person} · ${state.person.company}` : account.status === 'connecting' ? '正在等待浏览器登录…' : '尚未连接';
  $('connect').hidden = connected || account.status === 'connecting';
  $('connect').disabled = !['disconnected', 'login_required', 'failed'].includes(account.status);
  $('connect').textContent = account.status === 'login_required' ? '重新连接' : '连接 world';
  $('cancel-connect').hidden = account.status !== 'connecting';
  const accountProblem = ['failed', 'not_configured', 'unavailable'].includes(account.status)
    || (account.status === 'disconnected' && account.removed) ? account.message
    : connected || account.status === 'connecting' || account.status === 'disconnected' ? null
      : ['permission_denied', 'connection_unavailable'].includes(state.status) ? state.message : null;
  $('account-problem').hidden = !accountProblem;
  $('account-problem').textContent = accountProblem ?? '';
  $('account-problem').classList.toggle('warn', account.status !== 'disconnected');
  for (const id of ['step-source', 'step-scope']) $(id).classList.toggle('muted', !connected);

  // Settings paused for reconfirmation keep their folder and format, so only step 3 is chosen again. The pause can
  // arrive after this step was first drawn (for example right after logging in), so it takes over the draft once.
  if (state.status === 'reconfirm_required' && state.location && draft.kept !== state.location) {
    Object.assign(draft, { kept: state.location, format: state.source_format, root: state.location_default ? null : state.location });
    if (draft.root !== null) {
      $('other-panel').hidden = false;
      $('other').setAttribute('aria-expanded', 'true');
      $('other-format').value = draft.format;
    }
  }
  if (!draft.format) draft.format = state.locations.find(item => item.found)?.format ?? state.source_format;
  const rows = state.locations.map(item => {
    const option = document.createElement('label');
    option.className = `option${item.found ? '' : ' missing'}`;
    const radio = Object.assign(document.createElement('input'), { type: 'radio', name: 'format', value: item.format,
      checked: draft.root === null && draft.format === item.format, disabled: !connected || !item.found });
    radio.onchange = () => { Object.assign(draft, { format: item.format, root: null, picked: null, suggested: null }); render(); suggest(); };
    const where = Object.assign(document.createElement('span'), { className: 'where', textContent: item.found ? '在默认位置找到' : '默认位置没找到' });
    option.append(radio, ` ${item.label}`, where);
    const row = Object.assign(document.createElement('div'), { className: 'location' });
    row.append(option);
    const note = item.found && item.folders ? folderNote(item) : null;
    if (note) row.append(Object.assign(document.createElement('p'), { className: 'note', textContent: note }));
    return row;
  });
  $('locations').replaceChildren(...rows);
  $('consent').textContent = consentText();
  const unread = archiveUnread();
  $('archive-hint-setup').hidden = !(unread && reusable() && draft.mode === 'reuse');
  $('archive-hint-setup').textContent = unread ? `沿用当前设置只读 ${state.archive_hint.reads} 文件夹，不含 ${unread}。要一起读，请选「在这里重新选」并确认。` : '';
  $('other').disabled = !connected;
  $('other-choose').disabled = !connected;
  // Why the location just picked cannot be used, shown where it was picked.
  $('other-path').hidden = draft.root === null && !draft.picked;
  $('other-path').textContent = draft.picked ?? (draft.root ? `已选：${draft.root}` : '');
  $('other-path').classList.toggle('warn', !!draft.picked);

  const reuse = reusable();
  $('reuse-choice').hidden = !reuse;
  if (reuse) $('reuse-choice-text').textContent = reuse;
  for (const radio of document.querySelectorAll('input[name="scope-mode"]')) radio.checked = radio.value === draft.mode;
  const reusing = !!reuse && draft.mode === 'reuse';
  $('scope-new').hidden = reusing;
  const targets = draft.targets;
  const read = draft.targetsState === 'read';
  const none = connected && read && !targets.length;
  $('targets-summary').textContent = !connected ? '连接后列出你负责的、还没关闭的任务'
    : draft.targetsState === 'failed' ? '暂时读不到你负责的任务'
      : !read ? '正在读取你负责的任务…'
        : none ? '你还没有负责的、没关闭的 Task 或 Mission'
          : `你负责的 ${targets.length} 个未关闭任务，已选 ${draft.selected.size} 个`;
  $('targets-toggle').hidden = !(read && targets.length);
  $('targets-reload').hidden = !(none || (connected && draft.targetsState === 'failed'));
  $('targets-empty').hidden = !none;
  $('targets').replaceChildren(...targets.map(item => {
    const box = Object.assign(document.createElement('input'), { type: 'checkbox', checked: draft.selected.has(item.id) });
    box.onchange = () => { if (box.checked) draft.selected.add(item.id); else draft.selected.delete(item.id); render(); };
    const entry = document.createElement('li');
    const text = document.createElement('label');
    text.append(box, Object.assign(document.createElement('span'), { className: 'type', textContent: item.type === 'Mission' ? 'Mission' : 'Task' }),
      Object.assign(document.createElement('span'), { textContent: item.title || '（无标题）' }),
      Object.assign(document.createElement('span'), { className: 'state', textContent: item.status_label }));
    entry.append(text);
    return entry;
  }));
  if (!draft.workdays) draft.workdays = new Set(state.workdays ?? []);
  $('workdays').replaceChildren(...weekdays.map((name, index) => {
    const button = Object.assign(document.createElement('button'), { type: 'button', textContent: name, disabled: !connected });
    button.setAttribute('aria-pressed', String(draft.workdays.has(index + 1)));
    button.setAttribute('aria-label', `周${name}`);
    button.onclick = () => {
      if (draft.workdays.has(index + 1)) draft.workdays.delete(index + 1); else draft.workdays.add(index + 1);
      draft.suggested = null;
      render();
      suggest();
    };
    return button;
  }));
  $('start-date').disabled = !connected || !draft.workdays.size;
  if (draft.start_date && $('start-date').value !== draft.start_date) $('start-date').value = draft.start_date;
  $('date-hint').textContent = !draft.workdays.size ? '先选你的工作日'
    : draft.start_date && draft.start_date === draft.suggested ? '最近 7 个工作日，可改' : draft.start_date ? '开始日期，可改' : '正在算建议日期…';
  $('company-line').textContent = connected ? `送到 ${state.person.company}，公司成员可见。` : '';

  const ready = connected && !state.busy && (reusing || (draft.selected.size > 0 && draft.workdays.size > 0 && !!draft.start_date))
    && (draft.root !== null || state.locations.some(item => item.format === draft.format && item.found));
  $('confirm').disabled = !ready;
  const problem = draft.problem
    ?? (['confirmation_unsupported', 'setup_refused', 'reconfirm_required', 'source_unsupported'].includes(state.status) ? state.message : null);
  $('setup-problem').hidden = !problem;
  $('setup-problem').textContent = problem ?? '';
  $('cancel-setup').hidden = !draft.editing;
  if (connected && draft.targetsState === 'unread') loadTargets();
}

function render(next) {
  if (next) state = next;
  if (!state) return;
  if (state.startup_failed) {
    $('startup').hidden = false;
    $('startup').textContent = state.message;
    $('setup').hidden = true;
    $('daily').hidden = true;
    return;
  }
  const setup = setupNeeded();
  $('setup').hidden = !setup;
  $('daily').hidden = setup;
  if (setup) renderSetup(); else renderDaily();
  renderDetails();
}

async function run(work) {
  draft.problem = null;
  try { render(await work()); }
  catch { draft.problem = '这项操作未完成，原设置与进度已保留。请重试。'; render(); }
}

// A failed read waits for the person's 「重新读取」 rather than asking world again on every render.
async function loadTargets() {
  draft.targetsState = 'loading';
  const options = await api.setupOptions().catch(() => null);
  if (Array.isArray(options?.targets)) {
    draft.targets = options.targets;
    // Every open Task and Mission the person is responsible for is selected by default; they may untick some.
    draft.selected = new Set(options.targets.map(item => item.id));
    draft.targetsState = 'read';
  } else {
    draft.targetsState = 'failed';
    if (options) state = options;
  }
  render();
}

let suggesting = 0;
async function suggest() {
  if (!draft.workdays?.size) { draft.start_date = null; return; }
  const ticket = ++suggesting;
  const result = await api.suggest({ format: draft.format, workdays: [...draft.workdays], time_zone: timeZone }).catch(() => null);
  if (ticket !== suggesting) return;
  if (result && 'start_date' in result) {
    draft.suggested = result.start_date;
    draft.start_date = result.start_date ?? draft.start_date;
  } else if (result) state = result;
  render();
}

function editSetup() {
  Object.assign(draft, { editing: true, format: state.source_format, root: null, mode: 'reuse', problem: null });
  render();
  if (draft.workdays?.size) suggest();
  return state;
}

$('connect').onclick = () => run(api.connect);
$('cancel-connect').onclick = () => run(api.cancelConnect);
$('other').onclick = () => {
  const open = $('other-panel').hidden;
  $('other-panel').hidden = !open;
  $('other').setAttribute('aria-expanded', String(open));
};
$('other-choose').onclick = async () => {
  const chosen = await api.chooseOther($('other-format').value).catch(() => null);
  if (chosen?.problem) { Object.assign(draft, { root: null, picked: chosen.problem }); render(); return; }
  if (!chosen?.path) return;
  Object.assign(draft, { format: chosen.format, root: chosen.path, picked: null, suggested: null });
  render();
  suggest();
};
$('targets-reload').onclick = () => { draft.targetsState = 'unread'; render(); };
$('targets-toggle').onclick = () => {
  const open = $('targets').hidden;
  $('targets').hidden = !open;
  $('targets-toggle').setAttribute('aria-expanded', String(open));
};
$('start-date').onchange = () => { draft.start_date = $('start-date').value || null; render(); };
for (const radio of document.querySelectorAll('input[name="scope-mode"]')) {
  radio.onchange = () => { draft.mode = radio.value; render(); if (draft.mode === 'new' && draft.workdays?.size) suggest(); };
}
$('confirm').onclick = () => run(async () => {
  const result = draft.mode === 'reuse' && reusable() ? await api.relocate({ root: draft.root })
    : await api.setup({ format: draft.format, root: draft.root, time_zone: timeZone, start_date: draft.start_date, workdays: [...draft.workdays],
      task_ids: draft.targets.filter(item => item.type === 'Task' && draft.selected.has(item.id)).map(item => item.id),
      mission_ids: draft.targets.filter(item => item.type === 'Mission' && draft.selected.has(item.id)).map(item => item.id) });
  if (result.selection_id && result.capture_enabled) draft.editing = false;
  return result;
});
$('cancel-setup').onclick = () => { draft.editing = false; draft.problem = null; render(); };
$('change-source').onclick = () => editSetup();
$('disconnect').onclick = () => run(api.disconnect);
$('stop').onclick = () => run(api.stop);
$('open-at-login').onchange = () => run(() => api.openAtLogin($('open-at-login').checked));
$('auto-extract').onchange = () => run(() => api.autoExtract($('auto-extract').checked));
$('check-update').onclick = () => run(api.checkUpdate);
$('install-update').onclick = () => run(api.installUpdate);
api.onChange(() => run(api.state));
await run(api.state);
