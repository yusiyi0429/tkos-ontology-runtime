export const fieldKeys = { Mission: 'record/progress', Task: 'state/current_state' };

const criterionKinds = new Set(['outcome', 'acceptance_criterion', 'milestone', 'plan_item']);

const EVIDENCE = 'world-source-evidence/0.1';
const REPORT_LAG = 24 * 60 * 60 * 1000;
const KEPT = 40;
// Every target's recorded facts travel with each batch of up to 20 originals inside one Bash output, so they share one budget.
const RECORDED_CHARS = 20000;
const limits = { criterion: 600, capture: 1500, daily: 4000, other: 1500, snapshot: 1500 };

const clip = (text, max) => text.length > max ? [...text].slice(0, max).join('') : text;
const instant = value => { const at = Date.parse(value); return Number.isFinite(at) ? at : null; };

export function criteriaOf(object) {
  return (object.business?.blocks ?? []).flatMap(block => (block.components ?? [])
    .filter(item => criterionKinds.has(item.type) && typeof item.id === 'string' && item.id && typeof item.text === 'string' && item.text.trim())
    .map(item => ({ id: item.id, kind: item.type, text: clip(item.text, limits.criterion) })));
}

export function recordedSince(items, now = Date.now()) {
  const reported = items.map(item => instant(item.reported_at)).filter(at => at !== null);
  return new Date((reported.length ? Math.min(...reported) : now) - REPORT_LAG).toISOString();
}

function worded(text) {
  if (text.startsWith('【日进展')) return { source: 'daily', text: clip(text, limits.daily) };
  let content = null;
  if (text.startsWith('{')) { try { content = JSON.parse(text); } catch {} }
  if (content?.format !== EVIDENCE) return { source: 'other', text: clip(text, limits.other) };
  const value = Array.isArray(content.value) ? content.value.filter(part => typeof part === 'string').join('；') : content.value;
  return typeof value === 'string' && value.trim() ? { source: 'capture', text: clip(value, limits.capture) } : null;
}

export function recordedOf(object, events, since) {
  if (!Array.isArray(events)) throw new TypeError('World answered the events read with something other than a list.');
  const floor = instant(since);
  const found = [];
  for (const event of events) {
    const text = event.content?.text;
    const at = instant(event.occurred_at);
    if (event.withdrawn_by?.length || typeof text !== 'string' || !text.trim() || at === null || at < floor) continue;
    const fact = worded(text);
    if (fact) found.push({ at, source: fact.source, text: fact.text });
  }
  const progress = object.records?.latest_state?.blocks?.find(block => block.id === 'progress');
  for (const component of progress?.components ?? []) {
    for (const entry of component.attributes?.entries ?? []) {
      const at = instant(entry?.at);
      if (at === null || at < floor || typeof entry.text !== 'string' || !entry.text.trim()) continue;
      found.push({ at, source: 'snapshot', text: clip(entry.text, limits.snapshot) });
    }
  }
  return found.sort((a, b) => a.at - b.at).slice(-KEPT)
    .map(({ at, source, text }) => ({ occurred_at: new Date(at).toISOString(), source, text }));
}

export function withinRecordedBudget(targets) {
  const facts = targets.flatMap(target => target.recorded ?? []).sort((a, b) => Date.parse(a.occurred_at) - Date.parse(b.occurred_at));
  let total = facts.reduce((sum, fact) => sum + fact.text.length, 0);
  const dropped = new Set();
  for (const fact of facts) {
    if (total <= RECORDED_CHARS) break;
    dropped.add(fact);
    total -= fact.text.length;
  }
  return targets.map(target => target.recorded ? { ...target, recorded: target.recorded.filter(fact => !dropped.has(fact)) } : target);
}
