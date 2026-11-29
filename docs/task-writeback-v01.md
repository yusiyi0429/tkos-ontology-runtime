# Task writeback application interface 0.1

This is the Runtime and personal-client interface for the reviewed
meeting-to-Task proposal dated 2026-10-26. Chat owns interpretation and private
repair tracking; Tianshu owns the authenticated workbench and personal MCP.
Their integration is delivered in separate dependent PRs. Runtime tests alone
do not accept those clients or the real three-person pilot.
The pilot remains the existing three-person collaboration chain. It does not
enable personal daily capture, scheduled scans, new identities or all-company
rollout.

## Interface and test seams

| Application endpoint | Behavior |
| --- | --- |
| `POST /v1/task-writeback/prepare` | Read one Task, source event and state in one authenticated transaction; return a review card and exact command. Read-only credentials can prepare cards. |
| `POST /v1/task-writeback/actions` | Submit one fingerprint-bound Task component change, dependency addition or state delta through existing world actions; independently read back after commit. |
| `GET /v1/task-writeback/tasks/{task_id}` | Read current Task, governance status, state, consistent baseline and source-time coverage. |
| `GET /v1/task-writeback/tasks/{task_id}?max_age_hours=24` | Also return `quality` findings and editable field choices. The explicit cadence applies to execution facts. Omit it to keep freshness unknown. |
| `POST /v1/task-writeback/verify` | Read-only proof for `{command, receipt_id?, expected_command?}`. Match the actual submitted request hash, optionally bind it to the original prepared field change, then read current fields and source status. |

There is one mutation endpoint and no business-gate operation. These are
application interfaces outside the frozen world Agent face.

The observable interfaces follow the reviewed proposal:

1. Prepare a field-change card from an authorized source and a current Task
   read projection. Observe the old and proposed values, exact target, source,
   unresolved reason and required human decision. The model's classification
   never grants authority.
2. Apply one specifically confirmed operation through the existing governed
   action path, then independently read back the field and business status.
   Observe current authorization, conflict, idempotency and partial results.
3. Read the Task again with its actual state and source-derived freshness.
   Unknown coverage or fact time is not an assertion of absence or freshness.

Tests use these interfaces, rather than private implementation methods or an
independent database side channel as the outcome oracle. Infrastructure tests
use the isolated acceptance stack, randomized scopes and proper application
and migration roles.

## Ownership

Meeting interpretation, source-version tracking, change-card presentation and
pending-item persistence belong to the meeting intake application. Runtime
prepares exact Task deltas and offers a controlled execution adapter over the
existing world actions. World remains the only authoritative business record;
pending cards and execution bookkeeping are not a second business fact store.

The existing Tianshu service-write whitelist excludes Task. The TK instance is
explicitly read-only. This feature must not remove either restriction or use
a different instance/credential as a fallback. Task changes go to a properly
authorized person using their own client, or an independently valid delegated
path supported by the existing action. A meeting-record confirmation does not
confirm any Task mutation. There is no whole-meeting approval operation.

## Frozen contract

The application interface is named `tkos.task-writeback/0.1`, separate from
`tkos.world/0.3`. It does not add fields/actions to the frozen world models,
registry, profile or MCP Agent face. Its only business effects are existing
world actions, admitted by the existing authorization and lifecycle code.

Preparation can be read-only. Actual execution requires current write access
and the correct actor/role for the underlying action. An Agent cannot change
a Task merely because object revision exists on the Agent face. Claims or
source summaries are not identities; no personal credential is persisted in a
job or passed to another participant. An AuthContext is never reused across
transactions.

## State consistency

Current snapshot replacement does not implicitly inherit missing blocks, and
creating a snapshot does not change its Task's object version. Therefore an
object-version check alone cannot protect a composed snapshot.

The execution adapter must compare its explicitly captured state baseline in
the same authenticated, scope-fenced transaction as the underlying action.
That scope fence is also used by existing writers; a local worker mutex is
insufficient. The original action path without this application adapter keeps
its existing semantics. A successful identical replay must return its prior
receipt without failing on the state changed by its own earlier commit.

The baseline contains the business reference, Task object version, latest
snapshot ID (explicitly null if absent) and related-event count. It is checked
under the same scope authorization fence as the underlying action. Baseline
and source metadata bind the receipt request digest, including on replay.

State delta blocks are composed with the immutable baseline snapshot. Omitted
blocks/components and untouched attributes survive; references and material
links are retained. Provided `text` explicitly replaces that text field. The
intake must compose/review its meaning: Runtime cannot decide which sentences
remain true. Deletion or implicit clearing is not offered here.

Unchanged components, attributes, references and still-valid state blocks are
preserved. Suggestions stay pending decisions. Missing/ambiguous targets stay
visible rather than being guessed, dropped or created. Late or corrected
sources cannot silently overwrite a later decision. A changed proposal has a
new approval binding and cannot reuse an old request under the old key.

Readback is after commit using a newly authenticated read. Committed but
unverified, written but awaiting a governance confirmation, superseded,
unresolved and failed are separate outcomes. None implies Task completion.

The apply response distinguishes `written_verified`,
`written_awaiting_governance`, `written_unconfirmed_state`,
`written_source_superseded`, `written_but_superseded` and
`committed_unverified`. It includes the current business confirmation state
and rechecks whether the source has since been corrected or withdrawn, even
on idempotent replay. A field match alone is not a fresh accepted decision.

Field references establish a latest source time, not when every attribute was
verified. `freshness` returns individual event times, correction/withdrawal
links and `source_linked` or `unknown` coverage. Snapshot `as_of` is composition
time. There is no default freshness threshold or inference that missing
blockers means no blockers.

The deterministic `task-quality/0.1` report distinguishes missing content,
unknown evidence, stale execution facts, corrected/withdrawn sources and
pending governance or unincorporated sources. Stable definitions and plans do
not expire merely because they are old. Referencing an active correction can
resolve the older source conflict on that field; it does not refresh unrelated
content. A materials-only snapshot does not establish progress. Findings are
review prompts, not truth scores or declarations that a Task is invalid.

`verify` never replays a human action under the reader's identity. It accepts
read-only credentials and returns the actual receipt actor. If the caller lost
the response, omitting `receipt_id` finds the exact request hash in the current
authorized scope. No match returns `recorded:false` plus `stale_baseline`; it
does not prove no request is in flight. The client retains the same command
unless its baseline/source has become unusable. State proof composes the same
immutable baseline as execution. All ordinary current read permissions apply.

The personal application submit/verify responses include `verification_command`,
the exact execution command after binding the person's dialogue confirmation.
A client reporting that command may include its original `expected_command`:
verification requires identical source, baseline and full business effect;
the actual key, reason and receipt hash remain exact. Re-preparing a state delta
may regenerate only its adapter-owned composition `as_of`; comparison recognizes
the adapter's exact title/type/source/declaration pattern, where the title is
the current Chinese one or the English one used before the rename. Actual receipt hashing
and independent snapshot readback retain the real time. Custom snapshot dates,
periods and dates inside business fields are never normalized. Ordinary Source
state results also return their exact raw `verification_command`. A Source-created new
component may use its recorded mapped ID. Migration 0053 stores only a digest
bound to the actual receipt, atomically with the authorized write. The proof is
created under the writing person's current identity and cannot represent an
existing-component overwrite. A different authorized reader can compare that
proof only after the ordinary target, receipt and request-hash checks. Personal
Source/work-item rows keep their existing RLS; no mapping digest or private
source material is returned. The original CLI path needs no mapping proof.

## Personal-client use

`world-task-writeback` is packaged separately from the `world` Agent face.
It reads the person's existing credential at runtime. One private file retains
one candidate, exact operation, confirmation text, submission state and receipt,
including after a lost response. No credential is included in that file.

One input item looks like this (synthetic IDs):

```json
{
  "task_id": "10000000-0000-4000-8000-000000000001",
  "source": {
    "event_ref": "event:10000000-0000-4000-8000-000000000002",
    "conclusion_id": "decision-3",
    "source_version": "meeting-card:example@2",
    "classification": "decision",
    "quote": "This activity finishes on Friday.",
    "locator": "section-3 / turn-0012..turn-0014"
  },
  "change": {
    "kind": "component",
    "block_id": "plan",
    "component_id": "activity-1",
    "changes": {"attributes": {"finish_date": "2026-10-30"}}
  }
}
```

The event must already be recorded in this scope and reference the Task. Its
actual occurrence time comes from world. The event and its original content
and links are returned for review. `source_version`, quote and locator are
intake labels to check against that evidence; they do not independently verify
an external document version or grant authority. Generated audit timestamps
cannot substitute for recorded source evidence. Missing/incorrect sources
are explicit refusals, never a credential or instance fallback.

Supported deltas:

- `component`: change one existing component's `text` and/or `attributes`.
  Optional `create_type` explicitly proposes a new component at the stated ID;
  missing targets without creation intent stay unresolved.
- `depends_on`: `add` versioned Task references, retaining existing relations.
- `state`: one of `current_state`, `progress`, `blockers`, `materials`, with a
  `value` containing text, references, materials and/or explicit component IDs.

```sh
world-task-writeback prepare conclusion.json --save private-change.json
world-task-writeback apply private-change.json --approve <full-approval_digest> --confirmed "the person's exact confirmation"
world-task-writeback read <task-id>
```

For a Chat/Tianshu handoff package:

```sh
world-task-writeback import handoff.json --save private-change.json
world-task-writeback apply private-change.json --approve <full-approval_digest> --confirmed "the person's exact confirmation"
```

Import accepts `world-task-writeback-handoff/0.1`, checks the current personal
scope and uses the person's configured API and credential. It does not trust
an API URL from the file, execute the card, or overwrite another saved request.
An existing identical file retains its receipts. Source recording remains a
separate individually reviewed `world_record_event` operation; its receipt
must be verified before preparing a field command.

The fingerprint identifies the operation; it does not grant authority or
constitute a human decision. `--confirmed` requires a human principal and full
credential, followed by current server-side authority checks. An ordinary fact
state card can instead use `--record-fact` within existing lawful recording
authority. Suggestions and questions never compile to executable commands.
Definition/plan/standard changes need the right person; existing governance
confirmations remain separately pending after field readback.

Run a saved operation again to retry exactly. Changed proposals or stale
baselines require new cards/files and specific confirmation. Separate files
retain partial outcomes across Tasks; no whole-meeting or cross-Task atomic
commit is claimed. Keep business records outside the source repository.

## Measurement and pilot

The proposed five-minute preparation and one-minute post-confirmation targets
are not existing performance facts. Source-ready, card-ready, specific-action
confirmation, committed and verified timestamps must be distinct, with machine
and human waiting time separated. Reimporting old evidence does not refresh
the facts it describes. No schedule is created by this design.

The first real-material run prepares a reviewable conclusion/field list. Live
world changes and any deployment require their actual concrete authorization;
isolated acceptance or read-only replay is not a live business gate.

On 2026-10-26 the user confirmed that first meeting material is not available
yet. The real-material pilot and five-workday observation await that input.
No production deployment, business write, role change or schedule is included
in this local implementation delivery. TK's read-only setting and Tianshu's
Task service-write restriction remain in place.
