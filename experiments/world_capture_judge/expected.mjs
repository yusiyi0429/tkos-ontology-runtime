// 评测集里的对照答案，report.mjs 和 recall.mjs 共用。
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';

const json = async (data, name) => JSON.parse(await readFile(join(data, name), 'utf8'));

// 已知该记的：现有判断写入的 7 条、11/17 抽检补记的 2 条、独立重判（verdict-a）认为该记的 3 条，再剔掉本人判定不算的。拿不准的另列。
export async function loadExpected(data, targets) {
  const expected = new Map();
  for (const p of await json(data, 'positives.json')) expected.set(`${p.item_id}@${p.item_version}`, { from: 'written', criterion: p.criterion, target: p.target });
  for (const m of await json(data, 'known-misses.json')) expected.set(`${m.item_id}@${m.item_version}`, { from: 'miss-1117', criterion: m.criterion, target: m.target });
  const unsure = new Map();
  for (const name of ['verdict-a.json', 'verdict-b.json', 'verdict-c.json']) {
    for (const v of await json(data, name)) {
      // 重判记的是「目标名 criteria id」，拆成目标和 id。
      if (v.verdict === 'record') {
        const title = v.criterion.split(/\s+/).slice(0, -1).join(' ');
        expected.set(v.key, { from: name.slice(0, 9), criterion: v.criterion.split(/\s+/).at(-1),
          target: targets.find(t => t.title === title)?.ref.split('@')[0] ?? null });
      }
      if (v.verdict === 'unsure') unsure.set(v.key, { from: name.slice(0, 9) });
    }
  }
  // 本人判定不算该记的（本机 excluded.json，没有就是空），从对照答案里剔掉。
  for (const e of await optional(data, 'excluded.json')) expected.delete(e.item);
  return { expected, unsure };
}

const optional = async (data, name) => {
  try { return await json(data, name); }
  catch (error) { if (error.code === 'ENOENT') return []; throw error; }
};

// 人工认定「说的是同一件事」的条目（本机 equivalents.json，没有就是空）：已知该记的那条没交、这些条目交了，也算抓到。
export async function loadEquivalents(data) {
  try { return new Map((await json(data, 'equivalents.json')).map(e => [e.item, e.same_as])); }
  catch (error) { if (error.code === 'ENOENT') return new Map(); throw error; }
}

// world 接收时校验里的三项：目标在所选范围、value 以该目标的 【criteria id】 开头、occurred_at 带时区。
// 整段对话、本机路径、字段越界那三项不在这里查。
export function worldChecks(targets) {
  const criteriaOf = new Map(targets.map(t => [t.ref, new Set(t.criteria.map(c => c.id))]));
  const criterionOf = r => (/^【([^】]+)】/.exec(typeof r?.value === 'string' ? r.value : '') ?? [])[1] ?? null;
  const problems = r => [
    ...(criteriaOf.has(r.target_ref) ? [] : ['target_not_selected']),
    ...(criteriaOf.get(r.target_ref)?.has(criterionOf(r)) ? [] : ['criterion_unlinked']),
    ...(typeof r.occurred_at === 'string' && /(Z|[+-]\d{2}:\d{2})$/.test(r.occurred_at) && !Number.isNaN(Date.parse(r.occurred_at)) ? [] : ['occurred_at_missing']),
  ];
  return { criterionOf, problems };
}
