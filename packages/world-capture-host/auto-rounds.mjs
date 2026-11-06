import { randomUUID } from 'node:crypto';
import { readFile, rename, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

const FORMAT = 'world-capture-auto-rounds/0.1';
// A round costs at least ~15k uncached tokens, so one runs only when the oldest pending entry has waited this long or
// the Agent session is ending; the lease keeps two sessions from starting rounds for the same queue.
export const WAIT = 30 * 60 * 1000;
export const LEASE = 15 * 60 * 1000;
// Rounds start at least this far apart, session end included. Each consecutive round that handed nothing back (it
// failed, or what is pending cannot be extracted yet) doubles the gap, up to MAX_GAP.
export const GAP = 30 * 60 * 1000;
export const MAX_GAP = 4 * 60 * 60 * 1000;
const KEEP = 200;
const triggers = ['session_start', 'stop', 'session_end'];
const count = value => Number.isSafeInteger(value) && value >= 0 ? value : null;

// Background extraction rounds the plugin's Agent hook asked for: when each ran, how many results it handed back and
// what it cost. Metadata only; no source text or Agent output is kept.
export class AutoRounds {
  static async open(directory) {
    const rounds = new AutoRounds(join(directory, 'auto-rounds.json'));
    try {
      const saved = JSON.parse(await readFile(rounds.file, 'utf8'));
      if (saved.format === FORMAT && Array.isArray(saved.rounds)) rounds.rounds = saved.rounds;
      if (saved.format === FORMAT && typeof saved.last_claim_at === 'string') rounds.lastClaimAt = saved.last_claim_at;
    } catch (error) { if (error.code !== 'ENOENT') throw error; }
    return rounds;
  }

  constructor(file) {
    this.file = file;
    this.rounds = [];
    // When the plugin's hook last asked, whatever the answer: shows whether the hook runs in this person's Agent at all.
    this.lastClaimAt = null;
    this.writing = Promise.resolve();
  }

  save() {
    const value = JSON.stringify({ format: FORMAT, rounds: this.rounds.slice(-KEEP), last_claim_at: this.lastClaimAt });
    this.writing = this.writing.then(async () => {
      const temporary = `${this.file}.${randomUUID()}.tmp`;
      try {
        await writeFile(temporary, value, { flag: 'wx', mode: 0o600 });
        await rename(temporary, this.file);
      } finally {
        try { await unlink(temporary); } catch (error) { if (error.code !== 'ENOENT') throw error; }
      }
    });
    return this.writing;
  }

  active(now = Date.now()) {
    return this.rounds.find(round => !round.finished_at && Date.parse(round.started_at) + LEASE > now) ?? null;
  }

  // The gap before the next round may start: GAP after a productive round, doubled per unproductive one since.
  gap(now = Date.now()) {
    let unproductive = 0;
    for (let index = this.rounds.length - 1; index >= 0 && this.unproductive(this.rounds[index], now); index -= 1) unproductive += 1;
    return Math.min(GAP * 2 ** unproductive, MAX_GAP);
  }

  // Failed, handed nothing back, or never reported back within its lease.
  unproductive(round, now) {
    return round.finished_at ? round.exit_code !== 0 || round.accepted === 0 : Date.parse(round.started_at) + LEASE <= now;
  }

  async claim(trigger, pending, now = Date.now()) {
    if (!triggers.includes(trigger)) return { run: false, reason: 'invalid_trigger' };
    this.lastClaimAt = new Date(now).toISOString();
    const answer = await this.decide(trigger, pending, now);
    if (!answer.run) await this.save();
    return answer;
  }

  async decide(trigger, pending, now) {
    if (!pending?.pending) return { run: false, reason: 'nothing_pending' };
    if (this.active(now)) return { run: false, reason: 'round_running' };
    const last = this.rounds.at(-1);
    if (last && Date.parse(last.started_at) + this.gap(now) > now) return { run: false, reason: 'too_soon' };
    const waited = pending.since ? now - Date.parse(pending.since) : 0;
    if (trigger !== 'session_end' && waited < WAIT) return { run: false, reason: 'not_due' };
    const round = { round_id: randomUUID(), trigger, started_at: new Date(now).toISOString(), finished_at: null,
      pending_at_start: pending.pending, accepted: 0, exit_code: null, usage: null };
    this.rounds.push(round);
    await this.save();
    return { run: true, round_id: round.round_id };
  }

  // Results handed back while a round holds the lease are counted as that round's.
  async accepted(number, now = Date.now()) {
    const round = this.active(now);
    if (!round || !number) return;
    round.accepted += number;
    await this.save();
  }

  async finish({ round_id, exit_code, usage }) {
    const round = this.rounds.find(entry => entry.round_id === round_id);
    if (!round || round.finished_at) return false;
    round.finished_at = new Date().toISOString();
    round.exit_code = Number.isInteger(exit_code) ? exit_code : null;
    round.usage = usage && typeof usage === 'object' ? { input_tokens: count(usage.input_tokens),
      cached_input_tokens: count(usage.cached_input_tokens), output_tokens: count(usage.output_tokens) } : null;
    await this.save();
    return true;
  }

  view(now = Date.now()) {
    const today = new Date(now).toDateString();
    const todays = this.rounds.filter(round => new Date(round.started_at).toDateString() === today);
    const sum = field => todays.reduce((total, round) => total + (round.usage?.[field] ?? 0), 0);
    const last = this.rounds.at(-1) ?? null;
    // A round that exited with an error, or never reported back within its lease, did not do its job.
    const failed = !!last && (last.finished_at ? last.exit_code !== 0 : Date.parse(last.started_at) + LEASE <= now);
    return { running: !!this.active(now), last, failed, last_claim_at: this.lastClaimAt,
      today: { rounds: todays.length, accepted: todays.reduce((total, round) => total + round.accepted, 0),
        input_tokens: sum('input_tokens'), cached_input_tokens: sum('cached_input_tokens'), output_tokens: sum('output_tokens') } };
  }
}
