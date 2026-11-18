// 阶段 0 的对照：已知该记的 12 条抓到几条、拿不准的 4 条怎么判、新报出了哪些、用量多少，以及小模型粗筛留下多少。
// 终端只打数字；逐条明细（含模型摘出的原文片段）写进评测集目录的 rejudge-report-<judge>.json（0600），给本人逐条判。
//
//   node experiments/world_capture_judge/report.mjs [--data <评测集目录>] [--judge sonnet|sonnet-r2] [--screen haiku]
import { readFile, writeFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { batches, isCandidate } from './rejudge.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const { values: opt } = parseArgs({ options: {
  data: { type: 'string', default: resolve(here, '../../artifacts/capture-screen-eval-20261118') },
  judge: { type: 'string', default: 'sonnet' },
  screen: { type: 'string', default: 'haiku' },
} });
const json = async name => JSON.parse(await readFile(join(opt.data, name), 'utf8'));
const lines = async name => {
  try { return (await readFile(join(opt.data, name), 'utf8')).split('\n').filter(Boolean).map(l => JSON.parse(l)); }
  catch (error) { if (error.code === 'ENOENT') return null; throw error; }
};
// 同一批跑过几次时取最后一次成功的。
const latest = rows => [...new Map((rows ?? []).filter(r => !r.error).map(r => [r.batch_id, r])).values()];

const items = await lines('items.jsonl');
const byKey = new Map(items.map(i => [i.key, i]));
const targets = (await json('targets.json')).targets;

// 已知该记的 12 条：现有判断写入的 7 条、11/17 抽检补记的 2 条、这次独立重判（verdict-a）认为该记的 3 条。
const expected = new Map();
for (const p of await json('positives.json')) expected.set(`${p.item_id}@${p.item_version}`, { from: 'written', criterion: p.criterion, target: p.target });
for (const m of await json('known-misses.json')) expected.set(`${m.item_id}@${m.item_version}`, { from: 'miss-1117', criterion: m.criterion, target: m.target });
const unsure = new Map();
for (const name of ['verdict-a.json', 'verdict-b.json', 'verdict-c.json']) {
  for (const v of await json(name)) {
    // 重判记的是「目标名 criteria id」，拆成目标和 id。
    if (v.verdict === 'record') {
      const title = v.criterion.split(/\s+/).slice(0, -1).join(' ');
      expected.set(v.key, { from: name.slice(0, 9), criterion: v.criterion.split(/\s+/).at(-1),
        target: targets.find(t => t.title === title)?.ref.split('@')[0] ?? null });
    }
    if (v.verdict === 'unsure') unsure.set(v.key, { from: name.slice(0, 9) });
  }
}

const judgeRows = latest(await lines(`rejudge-judge-${opt.judge}.jsonl`));
const allBatches = batches(items);
const result = new Map(judgeRows.flatMap(r => r.results.map(x => [x.item, x])));
const candidates = items.filter(isCandidate);

const sum = (rows, f) => rows.reduce((s, r) => s + (f(r) ?? 0), 0);
const day = i => new Date(Date.parse(i.reported_at) + 8 * 3600e3).toISOString().slice(0, 10);
const judged = items.filter(i => ['written', 'null_component', 'null_plugin'].includes(i.label));
const days = new Set(judged.map(day)).size;
const input = sum(judgeRows, r => r.usage?.input);
const allRows = await lines(`rejudge-judge-${opt.judge}.jsonl`) ?? [];
console.log(`判断（${opt.judge}）：${judgeRows.length}/${allBatches.length} 批完成，失败过 ${allRows.filter(r => r.error).length} 次；`
  + `候选 ${candidates.length} 条，答了 ${result.size} 条，漏答 ${sum(judgeRows, r => r.unanswered)} 条`);
console.log(`用量：输入 ${input} token，输出 ${sum(judgeRows, r => r.usage?.output)} token，`
  + `${sum(judgeRows, r => r.usage?.cost_usd).toFixed(2)} 美元；已判条目跨 ${days} 天，摊到每天输入约 ${Math.round(input / days)} token，`
  + `每 100 条已判条目约 ${Math.round(100 * input / judged.length)} token`);

// world 接收时校验里的三项：目标在所选范围、value 以该目标的 【criteria id】 开头、occurred_at 带时区。
// 整段对话、本机路径、字段越界那三项不在这里查。
const criteriaOf = new Map(targets.map(t => [t.ref, new Set(t.criteria.map(c => c.id))]));
const criterionOf = r => (/^【([^】]+)】/.exec(typeof r?.value === 'string' ? r.value : '') ?? [])[1] ?? null;
const problems = r => [
  ...(criteriaOf.has(r.target_ref) ? [] : ['target_not_selected']),
  ...(criteriaOf.get(r.target_ref)?.has(criterionOf(r)) ? [] : ['criterion_unlinked']),
  ...(typeof r.occurred_at === 'string' && /(Z|[+-]\d{2}:\d{2})$/.test(r.occurred_at) && !Number.isNaN(Date.parse(r.occurred_at)) ? [] : ['occurred_at_missing']),
];
const timeFrom = (key, x) => x.time_from == null ? 'none' : x.time_from === key ? 'self' : 'neighbor';
const short = key => byKey.get(key)?.item_id.slice(6, 18);

const expectedRows = [...expected].map(([key, e]) => {
  const x = result.get(key);
  const r = x?.result ?? null;
  // 没抓到时，看同一会话 10 分钟内有没有别的候选交了同一目标的同一条 criteria：判断按规则会把同一件事合到最能代表的那一条上。
  // 这是启发式，要逐条看 value 才能确认是同一件事；跨会话说同一件事的不在这里认。
  const me = byKey.get(key);
  const near = y => { const o = byKey.get(y.item); return o.session === me.session && Math.abs(Date.parse(o.reported_at) - Date.parse(me.reported_at)) <= 10 * 60e3; };
  const merged = r ? null : [...result.values()].find(y => y.result && y.item !== key && criterionOf(y.result) === e.criterion
    && (e.target == null || y.result.target_ref?.split('@')[0] === e.target) && near(y))?.item ?? null;
  return { key, id: short(key), from: e.from, expected_criterion: e.criterion, answered: Boolean(x), caught: Boolean(r),
    criterion: criterionOf(r), same_criterion: criterionOf(r) === e.criterion, merged_into: merged ? short(merged) : null,
    time_from: r ? timeFrom(key, x) : null, problems: r ? problems(r) : null, result: r };
});
const caught = expectedRows.filter(r => r.caught);
console.log(`已知该记的 ${expected.size} 条：抓到 ${caught.length}（criteria 一致 ${caught.filter(r => r.same_criterion).length}），`
  + `没抓到但同会话 10 分钟内合到了同一条 criteria 的 ${expectedRows.filter(r => !r.caught && r.merged_into).length}，没答 ${expectedRows.filter(r => !r.answered).length}`);
for (const r of expectedRows) console.log(`  ${r.id} ${r.from}\t期望 ${r.expected_criterion}\t${r.caught ? `交了 ${r.criterion}（时刻 ${r.time_from}${r.problems.length ? `，${r.problems.join('/')}` : ''}）` : r.merged_into ? `null，合到 ${r.merged_into}` : 'null'}`);

const unsureRows = [...unsure].map(([key, u]) => ({ key, id: short(key), from: u.from, caught: Boolean(result.get(key)?.result),
  criterion: criterionOf(result.get(key)?.result), result: result.get(key)?.result ?? null }));
console.log(`拿不准的 ${unsure.size} 条：交了 ${unsureRows.filter(r => r.caught).length} 条`
  + `（${unsureRows.filter(r => r.caught).map(r => `${r.id} ${r.criterion}`).join('，') || '无'}）`);

const fresh = [...result].filter(([key, x]) => x.result && !expected.has(key) && !unsure.has(key)).map(([key, x]) => ({
  key, id: short(key), label: byKey.get(key)?.label, reported_at: byKey.get(key)?.reported_at, criterion: criterionOf(x.result),
  target: targets.find(t => t.ref === x.result.target_ref)?.title ?? null, time_from: timeFrom(key, x), problems: problems(x.result),
  result: x.result }));
const tally = (list, f) => Object.entries(list.reduce((acc, r) => { acc[f(r)] = (acc[f(r)] ?? 0) + 1; return acc; }, {}))
  .sort((a, b) => b[1] - a[1]).map(([k, n]) => `${k} ${n}`).join('，');
const nonNull = [...result].filter(([, x]) => x.result);
console.log(`交了非 null 的共 ${nonNull.length} 条（占候选 ${(100 * nonNull.length / candidates.length).toFixed(1)}%）；新报出 ${fresh.length} 条`);
console.log(`  新报出按目标与 criteria：${tally(fresh, r => `${r.target ?? '目标对不上'}/${r.criterion}`) || '无'}`);
console.log(`  时刻取自：${tally(nonNull.map(([key, x]) => ({ t: timeFrom(key, x) })), r => r.t)}`);
console.log(`  过不了 world 校验的：${tally(nonNull.map(([, x]) => ({ p: problems(x.result).join('/') || 'ok' })), r => r.p)}`);

// 小模型粗筛：留下多少；已知该记的、拿不准的、判断交了非 null 的，各筛掉几条、没答几条。
const screenRows = latest(await lines(`rejudge-screen-${opt.screen}.jsonl`));
let screen = null;
if (screenRows.length) {
  const keep = new Map(screenRows.flatMap(r => r.results.map(x => [x.item, x.keep])));
  const kept = [...keep].filter(([, k]) => k).map(([key]) => key);
  const lost = keys => keys.filter(key => keep.get(key) === false).map(short);
  const silent = keys => keys.filter(key => !keep.has(key)).map(short);
  screen = { batches: screenRows.length, answered: keep.size, kept: kept.length,
    input: sum(screenRows, r => r.usage?.input), cost_usd: sum(screenRows, r => r.usage?.cost_usd),
    expected_lost: lost([...expected.keys()]), expected_unanswered: silent([...expected.keys()]),
    unsure_lost: lost([...unsure.keys()]), judged_nonnull_lost: lost(nonNull.map(([key]) => key)) };
  console.log(`粗筛（${opt.screen}）：${screenRows.length}/${allBatches.length} 批，答了 ${keep.size} 条，留下 ${kept.length} 条`
    + `（占候选 ${(100 * kept.length / candidates.length).toFixed(1)}%，没答的也算留下是 `
    + `${(100 * (kept.length + candidates.length - keep.size) / candidates.length).toFixed(1)}%）；输入 ${screen.input} token，${screen.cost_usd.toFixed(2)} 美元`);
  console.log(`  已知该记的 ${expected.size} 条：筛掉 ${screen.expected_lost.length} 条，没答 ${screen.expected_unanswered.length} 条`
    + `${screen.expected_unanswered.length ? `（${screen.expected_unanswered.join('，')}）` : ''}；`
    + `拿不准的筛掉 ${screen.unsure_lost.length} 条；判断交了非 null 的筛掉 ${screen.judged_nonnull_lost.length}/${nonNull.length} 条`);
}

await writeFile(join(opt.data, `rejudge-report-${opt.judge}.json`), JSON.stringify({ generated_at: new Date().toISOString(), judge: opt.judge,
  expected: expectedRows, unsure: unsureRows, fresh, screen }, null, 1) + '\n', { mode: 0o600 });
