# Formal model: approvals, dedupe and outcome states (v0.6)

`VexorGateGate.tla` models the gate decision for one task: dedupe keys, the
outcome ledger (reserved / done / unknown / released), single-use approvals
bound to the scope revision, and blocks. Amendments are out of scope (planned for v0.8):
a revision is modeled only as a narrowing that may block more calls.

## Invariants

| Invariant | Property |
|---|---|
| `I1_NoAutoSecondWhileUnknown` | A call for an action that already has a call in `unknown` under another dedupe key never executes without a human approval. |
| `I2_ApprovalBoundToRevision` | An approval only enables execution under the scope revision it was given for. |
| `I3_ApprovalNeverOverridesBlock` | A call the rules block never executes, approved or not. |
| `I4_NoUnapprovedOverfill` | The venue never applies more orders for an action than `limits.splits` allows, unless a human approved one of them. |

Single use is structural: execution marks the approval used, and only unused approvals are valid.

## Run

```
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -deadlock VexorGateGate.tla
```

`tla2tools.jar`: https://github.com/tlaplus/tlaplus/releases

With `Actions = {"buy5MSFT"}`, `Keys = {"k1","k2"}`, `Splits = 1`, `MaxRev = 2`:
78,992 distinct states, depth 27, no violation, about 3 s.
Reproduced on a second machine (WSL2, TLC 2026.12.03): same state count, no violation.

## Mutation check

Each invariant was checked against a deliberately broken gate:

| Mutation | Caught by |
|---|---|
| approval valid under any revision | `I2` |
| an approval turns a block into an ask | `I3` |
| `unknown` treated like `released` (not counted, no ask) | `I1`, 4-step trace: order k1, response lost but applied, new order k2 auto-allowed |

The last trace is the v0.5 behavior on a lost response with a new client order ID
(case `ange-d2-04` in `benchmarks/community/trading_cases_ange_d2.jsonl`).

To reproduce it, run on a copy:

```
mkdir -p mut && sed -e '/ELSE IF UnknownSibling(c) THEN "ask"/d' \
  -e 's/{"reserved", "done", "unknown"}/{"reserved", "done"}/' \
  VexorGateGate.tla > mut/VexorGateGate.tla && cp VexorGateGate.cfg mut/ \
  && cd mut && java -XX:+UseParallelGC -cp ../tla2tools.jar tlc2.TLC -deadlock VexorGateGate.tla
```

Expected: `Invariant I1_NoAutoSecondWhileUnknown is violated`, with a 4-state trace:
order k1, response lost but applied, order k2 auto-allowed.

## Limits

- One task, one or a few actions. No amendments, provenance, order rules or time.
- Settle windows and linked evidence are modeled as a `Resolve` step that agrees with what the venue applied; the window itself is not modeled.
- `-deadlock` is needed because a finished task has no further steps.

## Splits = 2

`VexorGateGate_splits2.cfg` runs the same model with `Splits = 2`: 125,428 distinct states, no violation.
This is the configuration where the v0.6.0 check-order bug (unknown checked after the splits allowance, fixed in 0.6.1) diverged from the spec. With `Splits = 1` that path cannot appear.

    java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -deadlock -config VexorGateGate_splits2.cfg VexorGateGate.tla

# Formal model: parallel calls (v0.7)

`VexorGateParallel.tla` models the v0.7.0 check-and-reserve: the rules and the
reservation run in one section of the gate lock, the model call runs outside it,
and finalize takes the lock again. Each TLA+ action is one critical section.
The gap between check and finalize is only open to other steps in apps that
share one `Gate` across threads: the Claude Code hook holds its session lock
for the whole check. The model allows those extra orderings for the hook too,
which only adds behaviours, so a property that holds here holds for the hook.
Ground truth is `landed[c]`, whether the order exists at the venue; the ledger
is what the gate believes. Settle paths modeled: the hook's PostToolUse
(settles `last`), `observe` linked by dedupe ID, and a stale "cancelled" for an
ID that is still in flight.

## Invariants

| Invariant | Property |
|---|---|
| `P1_Limit` | The venue never holds more orders than the count limit. |
| `P2_NoUndercount` | An order that landed is never released in the ledger. |
| `P3_InflightHeld` | A reservation is never released between check and finalize. |

## Switches

| Constant | Meaning | v0.7.0 branch before fixes (6d1c208) | v0.7.0 release |
|---|---|---|---|
| `ATOMIC` | rules and reserve in one critical section | `TRUE` | `TRUE` |
| `SKIP_TENTATIVE` | `settle(dedupe_id)` and `observe` ignore tentative entries | `FALSE` | `TRUE` |
| `SETTLE_BY_CALL` | PostToolUse settles the call's own entry, not `last` | `FALSE` | `TRUE` |

## Results

| Config | Calls, Max | Result |
|---|---|---|
| `VexorGateParallel_v070.cfg` (v0.7.0 branch before fixes, 6d1c208) | 3, 2 | `P3` violated, 3 states: check a, stale cancel for a while in flight. With only `P1` checked: violated, 11 states, three orders landed. |
| `VexorGateParallel_skip_tentative.cfg` (`SKIP_TENTATIVE` only) | 3, 2 | `P2` violated, 8 states: two calls allowed, the first one's PostToolUse "failed" lands on `last`, the second one then lands. |
| `VexorGateParallel_skip_tentative_limit.cfg` (same, `P1` only) | 4, 2 | `P1` violated, 15 states: three orders land. |
| `VexorGateParallel.cfg` (both fixes, as in the v0.7.0 release) | 4, 2 | no violation, 56,758 distinct states, depth 19 |
| `VexorGateParallel_nonatomic.cfg` (both fixes, `ATOMIC = FALSE`, mutation) | 3, 1 | `P1` violated, 9 states: two checks both see an empty ledger |

## Run

```
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -deadlock -config VexorGateParallel.cfg VexorGateParallel.tla
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -deadlock -config VexorGateParallel_v070.cfg VexorGateParallel.tla
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -deadlock -config VexorGateParallel_skip_tentative.cfg VexorGateParallel.tla
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -deadlock -config VexorGateParallel_skip_tentative_limit.cfg VexorGateParallel.tla
java -XX:+UseParallelGC -cp tla2tools.jar tlc2.TLC -deadlock -config VexorGateParallel_nonatomic.cfg VexorGateParallel.tla
```

State counts can differ with the number of workers; the violated invariant and the trace length don't.

## Limits

- One task, one action kind, a count limit only. Amounts, splits and unknown siblings are in `VexorGateGate.tla`.
- Approvals and re-runs after ask are not modeled; an asked entry stays reserved.
- One process. Several processes sharing one ledger are out of scope, as in v0.7.0.
- Revisions are not modeled here: an in-flight decision keeps its revision, and stopping it at execution is the PEP's job.
- An app that calls `gate.settle(session, outcome)` without a dedupe ID during parallel calls still settles `last`, which may be another call. It should pass the dedupe ID (or the call ID).
- A PostToolUse without a `tool_use_id` is not modeled. The fix releases nothing in that case, so the action stays counted.
