// 重构方案阶段 0：在本机评测集上用新判断（按会话分组、带前后文、不带工具）离线重判候选，或用小模型做粗筛对照。
// 只读：评测集目录的 items.jsonl、targets.json。只写：同一目录的 rejudge-<mode>-<model>.jsonl（含模型摘出的原文片段，0600）。
// 每批一行，按 batch_id 追加；重跑时跳过已经成功的批，中断后接着跑同一条命令即可。线上的后台轮、world、队列都不碰。
//
//   node experiments/world_capture_judge/rejudge.mjs [--mode judge|screen] [--model sonnet] [--data <评测集目录>]
//        [--batches N] [--concurrency 4] [--tag r2] [--batch <batch_id>] [--dry-run]
//        [--with-items <条目 id 前缀,…>]
//   --tag 另起一份结果文件，用来量同一判断两次跑的波动；--batch 只跑这一批，--with-items 只跑含这些候选的批，用来诊断和量召回的波动
import { spawn } from 'node:child_process';
import { appendFile, chmod, mkdtemp, readFile, rm } from 'node:fs/promises';
import { homedir, tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const here = dirname(fileURLToPath(import.meta.url));

// 和后台轮同一组上限（plugins/world-capture/hooks/round.jq 的 LIMITS、clipped）；候选数按方案改成 30。
export const LIMITS = { candidates: 30, batch_chars: 60000, item_chars: 8000, context_chars: 1500, around: 3 };
export const SUMMARY = 'This session is being continued from a previous conversation';
const JUDGED = new Set(['written', 'null_component', 'null_plugin']);
export const isCandidate = item => JUDGED.has(item.label) && item.role === 'assistant' && item.chars >= 300;

const clip = (text, limit, head, tail) => text.length <= limit ? text
  : `${text.slice(0, head)}\n[中间省略 ${text.length - head - tail} 字]\n${text.slice(-tail)}`;

// 一个会话按 (file, seq) 排好，切成若干批：每批最多 30 条候选、6 万字，前后各带 3 条前后文。
// 前后文里的条目（含相邻批的候选）只供阅读，不在这一批里判。续接摘要不进任何一批。
export function batches(items, limit = LIMITS.candidates) {
  const sessions = new Map();
  for (const item of items) {
    if (item.role === 'user' && item.text.startsWith(SUMMARY)) continue;
    if (!sessions.has(item.session)) sessions.set(item.session, []);
    sessions.get(item.session).push(item);
  }
  const out = [];
  for (const [session, list] of [...sessions].sort(([a], [b]) => a.localeCompare(b))) {
    list.sort((a, b) => a.file - b.file || a.seq - b.seq);
    const shown = list.map(item => isCandidate(item)
      ? clip(item.text, LIMITS.item_chars, 6000, 2000) : clip(item.text, LIMITS.context_chars, 1000, 500));
    const positions = list.flatMap((item, i) => isCandidate(item) ? [i] : []);
    let k = 0;
    while (k < positions.length) {
      const own = [positions[k]];
      let chars = shown[positions[k]].length;
      while (k + own.length < positions.length && own.length < limit) {
        const next = positions[k + own.length];
        const extra = shown.slice(own.at(-1) + 1, next + 1).reduce((s, t) => s + t.length, 0);
        if (chars + extra > LIMITS.batch_chars) break;
        own.push(next);
        chars += extra;
      }
      k += own.length;
      const from = Math.max(0, own[0] - LIMITS.around);
      const to = Math.min(list.length, own.at(-1) + LIMITS.around + 1);
      const mine = new Set(own);
      const entries = list.slice(from, to).map((item, j) => ({
        key: String(j + 1), item, judge: mine.has(from + j), text: shown[from + j] }));
      out.push({ batch_id: `${session}#${list[own[0]].file}.${list[own[0]].seq}`, session, entries });
    }
  }
  return out;
}

const section = (template, name) => {
  const start = template.indexOf(`<!-- ${name} -->`);
  if (start < 0) throw new Error(`提示词里没有 ${name} 段`);
  const body = template.slice(start + `<!-- ${name} -->`.length);
  const end = body.search(/\n<!-- [a-z-]+ -->/);
  return (end < 0 ? body : body.slice(0, end)).trim();
};
const fill = (text, values) => text.replace(/\{\{(\w+)\}\}/g, (_, name) => {
  if (!(name in values)) throw new Error(`提示词里的 {{${name}}} 没有值`);
  return values[name];
});

export function prompt(template, targets, batch, timeZone) {
  const items = batch.entries.map(({ key, item, judge, text }) =>
    ({ key, role: item.role, reported_at: item.reported_at, ...(judge ? { judge: true } : {}), text }));
  return fill(template, {
    time_zone: timeZone,
    targets: JSON.stringify(targets.map(t => ({ ref: t.ref, type: t.type, title: t.title, field_key: t.field_key ?? null,
      criteria: t.criteria, recorded: null })), null, 1),
    batch: JSON.stringify({ items }, null, 1),
  });
}

// 回复里取出那个 JSON 对象；模型偶尔包一层代码块，剥掉再解析。解析不了就整批记失败，下次重跑。
export function parseReply(text) {
  const body = text.trim().replace(/^```(?:json)?\s*/, '').replace(/\s*```$/, '');
  const value = JSON.parse(body);
  if (!value || !Array.isArray(value.results)) throw new Error('回复里没有 results 数组');
  return value.results;
}

function call(claude, model, input) {
  return new Promise(async (done) => {
    const cwd = await mkdtemp(join(tmpdir(), 'capture-judge-'));
    const started = Date.now();
    const child = spawn(claude, ['-p', '--no-session-persistence', '--setting-sources', '', '--tools', '',
      '--model', model, '--output-format', 'json'], { cwd, stdio: ['pipe', 'pipe', 'pipe'] });
    let stdout = '';
    let stderr = '';
    const timer = setTimeout(() => child.kill('SIGTERM'), 900e3);
    child.stdout.on('data', chunk => { stdout += chunk; });
    child.stderr.on('data', chunk => { stderr += chunk; });
    child.on('close', async (status) => {
      clearTimeout(timer);
      await rm(cwd, { recursive: true, force: true });
      done({ status, stdout, stderr: stderr.slice(-2000), seconds: (Date.now() - started) / 1000 });
    });
    child.stdin.end(input);
  });
}

const usageOf = r => {
  const u = r.usage ?? {};
  return { input: (u.input_tokens ?? 0) + (u.cache_creation_input_tokens ?? 0) + (u.cache_read_input_tokens ?? 0),
    output: u.output_tokens ?? 0, cost_usd: r.total_cost_usd ?? null, models: Object.keys(r.modelUsage ?? {}) };
};

async function main() {
  const { values: opt } = parseArgs({ options: {
    mode: { type: 'string', default: 'judge' },
    model: { type: 'string' },
    data: { type: 'string', default: resolve(here, '../../artifacts/capture-screen-eval-20261118') },
    batches: { type: 'string' },
    concurrency: { type: 'string', default: '4' },
    tag: { type: 'string' },
    batch: { type: 'string' },
    'with-items': { type: 'string' },
    'dry-run': { type: 'boolean', default: false },
  } });
  if (!['judge', 'screen'].includes(opt.mode)) throw new Error(`--mode 只能是 judge 或 screen：${opt.mode}`);
  const model = opt.model ?? (opt.mode === 'judge' ? 'sonnet' : 'haiku');
  const claude = process.env.WORLD_CAPTURE_CLAUDE || join(homedir(), '.local', 'bin', 'claude');

  const lines = async name => (await readFile(join(opt.data, name), 'utf8')).split('\n').filter(Boolean).map(l => JSON.parse(l));
  const items = await lines('items.jsonl');
  const targets = JSON.parse(await readFile(join(opt.data, 'targets.json'), 'utf8')).targets;
  const template = section(await readFile(join(here, 'judge-prompt.md'), 'utf8'), opt.mode);
  const stem = `rejudge-${opt.mode}-${model}${opt.tag ? `-${opt.tag}` : ''}.jsonl`;
  const out = join(opt.data, stem);
  const finished = new Set();
  try { for (const row of await lines(stem)) if (!row.error) finished.add(row.batch_id); }
  catch (error) { if (error.code !== 'ENOENT') throw error; }

  const all = batches(items);
  const wanted = opt['with-items']?.split(',').filter(Boolean);
  if (wanted && !wanted.length) throw new Error('--with-items 至少要一个条目 id 前缀');
  const todo = all.filter(b => !finished.has(b.batch_id) && (!opt.batch || b.batch_id === opt.batch)
    && (!wanted || b.entries.some(e => e.judge && wanted.some(w => e.item.item_id.slice(6).startsWith(w))))).slice(0, opt.batches ? Number(opt.batches) : undefined);
  const candidates = all.reduce((s, b) => s + b.entries.filter(e => e.judge).length, 0);
  console.error(`${all.length} 批、${candidates} 条候选；已完成 ${finished.size} 批，这次跑 ${todo.length} 批（${opt.mode}，${model}）`);
  if (opt['dry-run']) {
    const sizes = all.map(b => prompt(template, targets, b, '+08:00').length);
    console.error(`提示词字数：合计 ${sizes.reduce((a, b) => a + b, 0)}，最大 ${Math.max(...sizes)}，最小 ${Math.min(...sizes)}`);
    return;
  }

  let next = 0;
  const worker = async () => {
    while (next < todo.length) {
      const batch = todo[next++];
      const keys = new Map(batch.entries.filter(e => e.judge).map(e => [e.key, e.item.key]));
      const context = new Map(batch.entries.map(e => [e.key, e.item.key]));
      const reply = await call(claude, model, prompt(template, targets, batch, '+08:00'));
      const row = { batch_id: batch.batch_id, mode: opt.mode, model, at: new Date().toISOString(), seconds: reply.seconds,
        candidates: keys.size, context: batch.entries.length - keys.size };
      try {
        const result = JSON.parse(reply.stdout);
        Object.assign(row, { usage: usageOf(result) });
        if (result.is_error) throw new Error(`claude 返回 is_error：${String(result.result).slice(0, 300)}`);
        const answers = parseReply(result.result);
        // 结果按条目身份落盘；time_from 换成那一条的身份，回复里的批内编号不出这个函数。
        row.results = answers.filter(a => keys.has(String(a.key))).map(a => ({ item: keys.get(String(a.key)),
          ...(opt.mode === 'judge' ? { result: a.result ?? null, time_from: context.get(String(a.time_from)) ?? null } : { keep: a.keep === true }) }));
        row.unanswered = [...keys.keys()].filter(k => !answers.some(a => String(a.key) === k)).length;
        row.foreign = answers.filter(a => !keys.has(String(a.key))).length;
      } catch (error) {
        row.error = String(error.message ?? error).slice(0, 500);
        row.status = reply.status;
        row.stderr = reply.stderr.slice(-300);
      }
      await appendFile(out, JSON.stringify(row) + '\n', { mode: 0o600 });
      await chmod(out, 0o600);
      console.error(`${row.error ? '失败' : '完成'} ${batch.batch_id}：${keys.size} 条候选，${row.seconds.toFixed(0)} 秒，`
        + `输入 ${row.usage?.input ?? '?'} token${row.error ? `，${row.error}` : ''}`);
    }
  };
  await Promise.all(Array.from({ length: Number(opt.concurrency) }, worker));
}

if (process.argv[1] === fileURLToPath(import.meta.url)) await main();
