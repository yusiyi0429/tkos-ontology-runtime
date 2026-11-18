// 召回的波动：同一判断跑了几轮，每轮已知该记的条目抓到几条，每条在几轮里被抓到。
// 本人判定不算的条目（excluded.json）已经从已知该记的里剔掉。
// 一条算抓到：它自己交了非 null，或者 equivalents.json 里人工认定说同一件事的条目交了。只打数字和条目 id 前缀。
// 只算覆盖了全部相关批的轮（全量两轮，加上 rejudge.mjs --with-items 跑的轮）。
//
//   node experiments/world_capture_judge/recall.mjs [--data <评测集目录>] [--model sonnet]
import { readdir, readFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { loadEquivalents, loadExpected, worldChecks } from './expected.mjs';
import { batches } from './rejudge.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const { values: opt } = parseArgs({ options: {
  data: { type: 'string', default: resolve(here, '../../artifacts/capture-screen-eval-20261118') },
  model: { type: 'string', default: 'sonnet' },
} });
const lines = async name => (await readFile(join(opt.data, name), 'utf8')).split('\n').filter(Boolean).map(l => JSON.parse(l));
const items = await lines('items.jsonl');
const targets = JSON.parse(await readFile(join(opt.data, 'targets.json'), 'utf8')).targets;
const { expected } = await loadExpected(opt.data, targets);
const equivalents = await loadEquivalents(opt.data);
const { problems } = worldChecks(targets);
const short = key => key.slice(6, 18);

const watched = new Set([...expected.keys(), ...[...equivalents.values()].flat()]);
const needed = new Set(batches(items).filter(b => b.entries.some(e => e.judge && watched.has(e.item.key))).map(b => b.batch_id));
const pattern = new RegExp(`^rejudge-judge-${opt.model}(-.+)?\\.jsonl$`);
const runs = [];
for (const name of (await readdir(opt.data)).filter(n => pattern.test(n)).sort()) {
  const rows = [...new Map((await lines(name)).filter(r => !r.error).map(r => [r.batch_id, r])).values()];
  if (![...needed].every(id => rows.some(r => r.batch_id === id))) continue;
  runs.push({ name, result: new Map(rows.flatMap(r => r.results.map(x => [x.item, x.result]))) });
}

const hit = (run, key) => [key, ...(equivalents.get(key) ?? [])].map(k => run.result.get(k)).find(Boolean) ?? null;
const perRun = runs.map(run => {
  const hits = [...expected.keys()].map(key => hit(run, key));
  return { name: run.name, caught: hits.filter(Boolean).length, valid: hits.filter(r => r && !problems(r).length).length };
});
const stats = list => {
  const s = [...list].sort((a, b) => a - b);
  return `平均 ${(s.reduce((a, b) => a + b, 0) / s.length).toFixed(1)}，中位 ${s[Math.floor((s.length - 1) / 2)]}${s.length % 2 ? '' : `–${s[s.length / 2]}`}，最少 ${s[0]}，最多 ${s.at(-1)}`;
};
console.log(`${runs.length} 轮覆盖了全部 ${needed.size} 个相关批；已知该记的 ${expected.size} 条，人工认定同一件事的 ${equivalents.size} 组`);
for (const r of perRun) console.log(`  ${r.name}\t抓到 ${r.caught}，world 收得下 ${r.valid}`);
const full = expected.size;
console.log(`抓到：${stats(perRun.map(r => r.caught))}；抓满 ${full} 条的有 ${perRun.filter(r => r.caught === full).length}/${runs.length} 轮`);
console.log(`world 收得下：${stats(perRun.map(r => r.valid))}；抓满 ${full} 条的有 ${perRun.filter(r => r.valid === full).length}/${runs.length} 轮`);
console.log('逐条在几轮里被抓到：');
for (const [key, e] of expected) {
  const n = runs.filter(run => hit(run, key)).length;
  console.log(`  ${short(key)} ${e.from}\t${e.criterion}\t${n}/${runs.length}`);
}
