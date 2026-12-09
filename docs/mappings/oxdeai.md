# Mapping: VexorGate decision records to OxDeAI AuthorizationV1

Status: maintained by the OxDeAI project. VexorGate guarantees only the fields
of decision record 0.1. Written against VexorGate v0.6.1
(`docs/schemas/decision-record-0.1.json`) and OxDeAI AuthorizationV1
(SPEC.md §4, v1.2, at oxdeai/oxdeai e288167).

## Roles

| | VexorGate | OxDeAI |
|---|---|---|
| Reads the task and the call | yes | no |
| Decides allow / ask / block | yes | no |
| Signs a decision | no | yes (PDP) |
| Enforces before execution | no | yes (PEP) |
| Counts actions and outcomes | yes (ledger) | no |

VexorGate decides. OxDeAI makes the decision binding and verifiable without
trusting VexorGate's logs. Neither depends on the other: this mapping only
defines how a decision record becomes an authorization.

## Flow

1. The app sends the call and the task scope to VexorGate.
2. VexorGate returns a decision record (`v.record`).
3. The OxDeAI PDP validates the record, including `record_hash`, then maps the
   decision (below). In Python, `vexorgate.record.validate_record()` does both.
   Elsewhere, the same check is: validate against
   `docs/schemas/decision-record-0.1.json`, then recompute `record_hash` as the
   SHA-256 of the RFC 8785 form of the record without the `record_hash` field.
4. On `allow`, the PDP issues an `AuthorizationV1` bound to the exact action and
   to the scope the decision was made under.
5. The PEP verifies the authorization at the execution boundary (SPEC.md §4,
   relying-party obligations 1 to 11), then executes, or not.

## Decision mapping

| VexorGate `decision` | OxDeAI | Notes |
|---|---|---|
| `allow` | issue `AuthorizationV1`, `decision: "ALLOW"` | |
| `ask` | no authorization yet (step-up) | a person approves; see Step-up |
| `block` | deny: no `ALLOW` artifact is issued | an approval never turns a block into an allow, on either side |
| `error` | deny | fail closed, on either side |

`AuthorizationV1.decision` is `ALLOW` or `DENY` only. `ask` is not a decision
value: it is the absence of an authorization until a step-up completes.

## Field mapping

| AuthorizationV1 | Source |
|---|---|
| `intent_hash` | computed by OxDeAI from the **full action as executed**, with OxDeAI canonicalization-v1. Not taken from VexorGate. |
| `state_hash` | hash of the PDP state snapshot. The snapshot includes the VexorGate scope binding: `scope.task_id`, `scope.revision`, `scope.fingerprint`. See State binding. |
| `policy_id` | the OxDeAI policy that accepts VexorGate decisions for this audience |
| `issued_at` | PDP time at issuance |
| `expiry` | see Freshness |
| `auth_id` | fresh, unique per artifact |
| `issuer`, `audience`, `alg`, `kid`, `signature` | OxDeAI, unchanged |

Not mapped into the artifact:

- `call.fingerprint`: an audit link only. It leaves out volatile fields, so it
  cannot stand in for `intent_hash`.
- `record_hash`: kept in the PDP audit log next to `auth_id`, so any
  authorization can be traced back to the exact decision record.
- `reasons`, `gap`, `notes`: shown to people and logged, never bound.

## State binding

`state_hash` is the hash of the policy state snapshot the authorization was
granted against (SPEC.md §4). For this integration the snapshot contains the
scope binding from the record:

```json
{ "vexorgate_scope": { "task_id": "t-1182", "revision": 2, "fingerprint": "<sha256>" } }
```

At the boundary, the PEP rebuilds the same snapshot from the scope currently in
force and compares hashes. A new scope revision changes `fingerprint` (the
fingerprint always covers `task_id` and `revision`), so an authorization issued
under an earlier revision no longer matches and is denied. No separate revision
ordering is needed.

If the record's `scope` is `null` (no scope passed), the snapshot carries
`"vexorgate_scope": null`. A policy MAY refuse to authorize money actions
without a scope.

## Intent binding

`intent_hash` covers the action exactly as it will run, including the dedupe
field (`client_order_id`, `cloid`, `idempotency_key`). Any change to the action
between the decision and execution (another amount, another symbol, another ID)
fails obligation 5 and is denied.

The PDP should also check that the action it hashes is the one VexorGate
checked: same `call.tool`, same `call.dedupe_id`. A mismatch is an error, not
an allow.

## Freshness

`expiry` is the earliest of:

- the OxDeAI policy's maximum lifetime for this action type
- `approval.expires_at`, when the decision used an approval
- the scope's `expires_at`, when set

Decision record 0.1 does not carry the scope's `expires_at`, only `scope.task_id`,
`scope.revision` and `scope.fingerprint`. The PDP takes `expires_at` from the scope
the app holds, the same scope whose fingerprint appears in the record.

An authorization never outlives the approval or the scope it came from.

## Replay

`auth_id` is single use and consumed atomically by the PEP before execution
(obligation 8). The dedupe ID is not a nonce for the authorization, but since it
is part of the action, it is covered by `intent_hash`.

## Step-up

On `ask`:

1. The person approves in the app (or in the OxDeAI step-up flow).
2. The approval is fed back to VexorGate with `gate.approve`, so its ledger
   counts the action once.
3. The call is checked again. The new record has `decision: "allow"` and
   `approval.expires_at` set.
4. OxDeAI issues the authorization from that record, with `expiry` bounded by
   `approval.expires_at`.

OxDeAI never issues an authorization from an `ask` record directly.

## Outcomes

Consuming an `auth_id` spends the entitlement. It does not prove the action ran.
Outcome tracking (reserved, done, unknown, released) stays in VexorGate's ledger.
A retry after an unknown outcome needs a new decision and a new authorization:
a same-ID retry is allowed by VexorGate as the same action, a new-ID order asks.

## Boundary checklist

Before execution, the PEP verifies:

1. SPEC.md §4 obligations 1 to 11 on the `AuthorizationV1`.
2. The scope snapshot rebuilt from the scope in force hashes to `state_hash`.
3. `expiry` has not passed (covers approval and scope expiry, see Freshness).

Any failure, or any ambiguity, denies.

## Versions

| Component | Version | Stability |
|---|---|---|
| VexorGate decision record | `record_version` 0.1 | no change within 0.1 (VexorGate stability promise) |
| VexorGate scope | `scope_version` 0.2 | no change to canonical form or fingerprint within 0.2 |
| OxDeAI AuthorizationV1 | v1.2 (SPEC.md §4, e288167) | per OxDeAI spec |

A new `record_version` or `scope_version` needs a review of this mapping.

## Open points

- Snapshot field name (`vexorgate_scope`) and its exact canonical form on the
  OxDeAI side.
- Whether OxDeAI issues an explicit `DENY` artifact for `block` and `error`, or
  simply issues nothing. Both deny; an explicit `DENY` gives a signed audit trail.
- A joint TLA+ model of the boundary (VexorGate ledger and approvals, OxDeAI
  `auth_id` consumption and `state_hash` check), once this mapping settles.
