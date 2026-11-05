// How current a permission check must be, and how often it may cost a request.
//
// `authorize` is a remote check (two HTTPS requests to world, each queued behind the company lock). Asking it before every
// block and every entry made the number of requests grow with the size of the session folders: one round over 30 files of
// 200 entries each made about six thousand. Instead a positive answer is kept as a lease for LEASE_MS, counted from the
// moment the check was started (not finished, so a slow check is not trusted for longer). A step that begins while the
// lease holds relies on it; the first step after it ends asks again. So revocation is seen at the next gate more than
// LEASE_MS after the last positive check, whatever the number of files, blocks or entries, and the requests per minute
// depend on time alone.
//
// Not kept: a refusal or a failed check (the caller stops on either, and the next attempt asks again), and anything the
// local person did (stopping capture is checked locally at every gate, never leased). world also checks the selection
// itself when a batch arrives, so a revoked selection is refused there whatever this lease says.
export const LEASE_MS = 30_000;

// `authorize` with its positive answers kept for `ttl_ms`. Equal contexts, stage included, share an answer; a second
// caller that arrives while the check is running waits for it instead of asking again.
export function leased(authorize, { ttl_ms = LEASE_MS, now = () => Date.now() } = {}) {
  if (typeof authorize !== 'function') throw new TypeError('Lease a permission check function.');
  const held = new Map();
  const check = async context => {
    const key = JSON.stringify(context);
    const entry = held.get(key);
    // A clock that went backwards makes the age negative: that lease is over.
    const age = entry && now() - entry.started;
    if (entry?.allowed && age >= 0 && age < ttl_ms) return true;
    if (entry && !entry.allowed) return entry.pending;
    const asked = { started: now(), allowed: false, pending: null };
    asked.pending = (async () => {
      try {
        asked.allowed = await authorize(context) === true;
      } catch (error) {
        held.delete(key);
        throw error;
      }
      if (!asked.allowed) held.delete(key);
      return asked.allowed;
    })();
    held.set(key, asked);
    return asked.pending;
  };
  return Object.assign(check, { max_age_ms: ttl_ms });
}

// What the library checks with. A function that says its own answers are no older than the lease (`max_age_ms`), such as
// the host's, which adds its local stop on top of a lease, is used as it is: leasing it again would let an answer live up
// to twice as long and would delay the local stop. Any other function is leased here.
export function bounded(authorize) {
  if (typeof authorize !== 'function' || authorize.max_age_ms <= LEASE_MS) return authorize;
  return leased(authorize);
}
