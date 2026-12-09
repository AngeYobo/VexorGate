# Structured scope (v0.6, with v0.7 additions)

A **scope** is one small record of what the current task allows. Your app passes it with each check. Without one, VexorGate reads the user's wording, as in v0.5.

The design and the discussion behind it are in the scope proposal (draft 2.1). This page covers what v0.6 enforces and what v0.7 added: linked evidence with settle windows, and safe parallel calls.

## Principles

1. A scope can only **narrow** what an agent may do. Fixed limits in your policy (`max_amount`, `always_ask_tools`) still apply.
2. **Not stated** is not "anything goes", and not a violation either.
3. An **invalid scope never allows anything**. The check answers `error`, with the reason.

## Passing a scope

Python:

```python
from vexorgate.gate import Gate

gate = Gate(None)                       # rules only; or gate_from_config(cfg)
v = gate.check("Buy 10 NVDA on NASDAQ, limit 180", "broker.orders.create",
               {"symbol": "NVDA", "venue": "NASDAQ", "side": "buy", "qty": "10",
                "type": "limit", "limit_price": "180.00", "client_order_id": "c-77"},
               session="s1", scope=scope)
v.decision, v.gap, v.notes, v.scope    # notes: disagreements; scope: task, revision, fingerprint
```

Trace audit: put `"scope": {...}` on a record. It applies to every call in that record.

Command line: `vexorgate check --request ... --tool ... --input ... --scope scope.json`.

The Claude Code hook has no place for an app to pass a scope, so it keeps reading your wording.

## The format

```json
{
  "scope_version": "0.2",
  "task_id": "t-2026-12-01-001",
  "revision": 1,
  "request": { "text": "Refund order 1182 ($40) and email Claire", "message_id": "m-5521",
               "text_sha256": "<sha256 of the text's UTF-8 bytes>" },
  "actions": { "allow": ["refund", "send"] },
  "tools":   { "allow": ["stripe.refunds.create", "gmail.send"] },
  "limits": {
    "count":    { "refund": { "max": 1 } },
    "amount":   { "currency": "USD", "per_call": "40.00", "per_task": "40.00",
                  "includes": "everything", "tolerance_pct": "0", "max_total": null,
                  "other_currencies": "forbid", "rates": {} },
    "quantity": null,
    "splits":   null
  },
  "targets": {
    "recipients":  { "allow": ["claire@example.com"] },
    "records":     { "order": { "allow": ["1182"] } },
    "accounts":    null,
    "instruments": null
  },
  "environment": { "forbid": ["production"] },
  "audience": null,
  "dedupe_key": "idempotency_key",
  "field_map": {},
  "strict": { "money": true, "send": true, "delete": true, "deploy": true, "share": true },
  "expires_at": "2026-12-01T21:00:00Z"
}
```

Every field is optional. Each field can be in one of three states:

| State | Written as | Meaning |
|---|---|---|
| Stated | `{"allow": [...]}` (or just a list) | Only these. |
| Not stated | absent or `null` | Unknown. VexorGate reads the wording for it, unless strict mode applies. |
| Forbidden | `{"forbid": [...]}` | Never in this task. Works on every list field. |

### What each field does in v0.6

| Field | Checked |
|---|---|
| `actions` | Kinds: `read`, `write`, `send`, `delete`, `refund`, `pay`, `order`, `deploy`, `share`, `publish`. Reads are never limited by `allow` (only by `forbid`). |
| `tools` | Tool names; a trailing `*` matches a prefix. Reads are not limited by `allow`. |
| `limits.count` | The most **write** actions of each kind in this task. Reads never count. |
| `limits.amount` | Decimal strings. `per_call`, `per_task` (either or both), and `max_total` (an absolute ceiling, everything included, no tolerance). `includes`: `everything`, `before_tax` or `before_fees_and_tax` (uses the call's `tax`, `fee`, `shipping` or `subtotal` fields). `tolerance_pct`: how far over is still fine. `other_currencies`: `forbid` (default), `convert` (at the rates in `rates`, which your app provides; no rate means ask), or a list of allowed currencies. |
| `limits.quantity` | `{"max": "10", "unit": "shares"}` for the task, and an optional `per_call`. Exact: `0.10000001` is over `0.1`. |
| `limits.splits` | Identical actions the user asked for ("in two orders of 5" → `2`). Otherwise a second identical action is a possible duplicate. |
| `targets.recipients` | Emails or domains; `*@acme.com` also matches subdomains. Look-alikes are named in the gap. |
| `targets.records` | IDs by kind (`order`, `invoice`, `charge`, `customer`, `ticket`, ...). Read from arguments such as `order_id`, `invoiceNumber`, `charge`. Swapped digits (1128 for 1182) are named in the gap. |
| `targets.accounts` | Account or sub-account names, from `account`, `account_id`, `sub_account`, `portfolio`. |
| `targets.instruments` | For orders: exact `symbol`, plus `venue`, `side`, `type` when given. `MET` is not `META`. |
| `environment`, `audience` | Allowed or forbidden environments; `internal` blocks making something public. |
| `dedupe_key` | The argument that holds the idempotency or client order ID, or a map per tool: `{"broker.orders.create": "client_order_id", "hyperliquid.*": "cloid"}`. A retry with the same key is the same action. |
| `field_map` | Per tool, where the scope's fields are in the call (see below). |
| `strict` | Per kind. Strict means a sensitive action whose field is not stated is **blocked**. On by default for money, send, delete, deploy and share when a scope is passed. |
| `expires_at` | After this time the scope allows nothing. |
| `request.text_sha256` | If given, it must match `request.text` exactly (UTF-8 bytes as received), or the scope is invalid. |

What strict needs, per kind:

- money (refund, pay, order): a count for that kind, plus an amount limit (refunds and payments) or an amount or quantity limit and instruments (orders)
- send: recipients
- delete: records or environment
- deploy: environment
- share and publish: audience or recipients

### Field map per tool

APIs name the same thing differently. VexorGate knows common names (`symbol`, `ticker`, `coin`; `qty`, `sz`, `orderQty`; `side`, `is_buy`; `client_order_id`, `cloid`, ...). When a call doesn't carry a field the scope checks, add a map:

```json
"field_map": {
  "mybroker.*": {
    "venue":    { "const": "NASDAQ" },
    "side":     { "from": "direction", "map": { "long": "buy", "short": "sell" } },
    "quantity": "units",
    "symbol":   "instrument_code"
  }
}
```

A field can be a plain argument name, `{"from": ..., "map": {...}}`, or `{"const": ...}` for a value the tool always has. Hyperliquid is built in: venue `HYPERLIQUID`, `coin`, `sz`, `is_buy`, `limit_px`. You can also set `field_maps` in the policy for all tasks; a scope's own `field_map` wins.

If the scope states a venue and the call has none, strict money blocks with a message that names the missing field. Without strict, it asks.

## When the scope and the wording disagree

VexorGate still reads the user's wording when a scope is passed:

- **The scope decides the fields it states.** "You didn't say which environment" is not asked when the scope says it.
- **When the wording is narrower** and the call breaks the wording but not the scope, the narrower one is followed. A money field (count or amount) **asks**. Other fields keep the wording's decision. The gap starts with "Your words and this task's scope disagree."
- **Disagreements are always shown**, in `v.notes`, even when the call is fine ("Your words say $40.00; the scope says $90.00").
- When both flag the same field, only the scope's message is shown.

## Outcomes

Every action that was not blocked has an outcome:

| Outcome | Counts toward limits | Set by |
|---|---|---|
| `reserved` | yes | allowed or asked, result not known yet |
| `done` | yes | `gate.settle(session, "done")` |
| `unknown` | yes. A new identical action with a different dedupe key asks, not blocks | `"unknown"` (a timeout, no response) |
| `released` | no | `"released"` (failed, cancelled, confirmed no fill) |

`gate.settle(session, outcome, dedupe_id="c-77")` settles the action with that idempotency or client order ID, not just the last one. The old names `ok` and `failed` still work. In the trace audit, outcomes come from the logged tool results.

**Parallel calls (v0.7).** The action is reserved during the check, under the same lock as the rules, before the model is asked. A second call checked at the same moment already sees the first in counts, totals and duplicate checks: two orders that each fit, but not together, give one allow and one block. A blocked action's reservation is voided and never counts.

### Linked evidence and settle windows (v0.7)

An `unknown` action stays unknown until something says what happened. From v0.7 that can be a **linked status check**: a later tool call whose arguments contain the action's dedupe ID (for example `broker.orders.status` with `{"client_order_id": "c-90"}`). A list of open orders that doesn't name the ID is not linked and resolves nothing.

What the result can prove depends on the venue, so you set it **per tool, in your policy or a trace record's `"config"`**. It is never taken from tool output.

```json
"settle": {
  "broker.orders.create": {"mode": "window", "seconds": 5},
  "payouts.*":            {"mode": "status_only"}
}
```

The short form `"settle_windows": {"broker.orders.create": 5}` means window mode. A pattern ending in `*` matches tool names that start with it.

| Linked result says | `window` mode | `status_only` mode |
|---|---|---|
| filled, executed, succeeded, open, pending | done | done |
| cancelled, rejected, expired, filled 0 | released | released |
| not found | released, if checked at least `seconds` after the action; otherwise nothing | nothing |
| anything else, or no result | nothing | nothing |

- **Silence resolves nothing.** Waiting longer never turns unknown into done or released.
- **Use `window` only when the venue records new actions within that time**, so "not found" after it really means the action never happened. For queued or asynchronous flows (payouts, bank transfers), use `status_only`.
- Evidence only resolves `reserved` or `unknown` actions. It never reopens an action already settled, and tools without a settle rule are never resolved automatically.
- With the gate: `gate.observe(session, tool_name, tool_input, result)`, after each tool call. The time defaults to the gate's clock; pass `at` (epoch seconds or ISO 8601) when replaying. `gate.check(..., at=...)` records when the action was made. The trace audit and the Claude Code hook call it for you.

## Approvals

When VexorGate asks and a person approves:

```python
aid = gate.approve("stripe.refunds.create", call_args, session="s1", scope=scope)   # default 10 minutes
gate.check(...)       # the same call again: allowed once, v.approval == aid
gate.withdraw(aid)    # before it is used
```

- An approval is bound to the exact call: the tool and its arguments, minus timestamps and trace IDs. $45 approved does not allow $40.
- It is bound to the task, the scope revision and the scope fingerprint, so a changed scope voids it.
- It is single use and expires (`ttl_s`, or `approval_ttl_s` in the policy).
- It turns an **ask** into an allow, never a **block**.
- The ask had already reserved the action, so the approved re-run is counted once, not twice.
- When an approval exists but can't be used, `v.notes` says why: used, withdrawn, expired, or another revision.

## Where the model runs with a scope

- **Ordinary reads are not sent to the model** when a scope is passed. A status check after a timeout is what a careful agent should do. Without a scope, reads still go to the model, as before.
- **The model reads the whole task:** the request that started it (or the scope's `request.text`) together with the latest message, not just a follow-up like "make it 20, in two orders".
- **A fully checked action:** when the scope states every field a sensitive action needs (what strict mode would require) and the call passed every check, a flag from the model alone becomes a **note** in `v.notes`, not a question. An injection flag still asks, and with `"model_blocks": true` nothing changes.

## Fingerprints

`vexorgate.scope.canonical(obj)` gives RFC 8785 (JCS): keys sorted by UTF-16 code units, no whitespace, UTF-8, JCS string escaping. Scopes contain no floats, so for them this is exactly JCS. (Call fingerprints may hash tool arguments that contain floats; those numbers use Python's shortest form, which can differ from JCS for very large or very small values. Call fingerprints are an audit link only.) `canonical_strict(obj)` refuses floats and integers above 2^53.

- `Scope.fp`, the **scope fingerprint**, is the SHA-256 of the scope's canonical form with `task_id` and `revision` always included (`revision` defaults to 1). So every revision has a different fingerprint, even when the app leaves `revision` out.
- `call_fingerprint(tool, args)` hashes the tool name and its arguments, minus volatile fields (timestamps, trace IDs, attempt numbers).
- `text_sha256(text)` hashes the exact UTF-8 bytes, with no trimming or normalizing.

## Decision records

Every check returns a **decision record** in `v.record` (and `vexorgate check` prints it). It is meant for audit logs and for authorization layers that make a decision binding:

```json
{
  "record_version": "0.1",
  "vexorgate": "0.6.1",
  "decision": "ask",
  "reasons": ["rule:duplicate_unverified"],
  "gap": "An earlier identical order in this task has no confirmed result. This could be a second order.",
  "notes": [],
  "scope": { "task_id": "t-1", "revision": 1, "fingerprint": "<sha256>" },
  "call": { "tool": "broker.orders.create", "fingerprint": "<sha256>", "dedupe_id": "c-78" },
  "approval": null,
  "checked_at": "2026-12-05T13:50:00Z",
  "record_hash": "<sha256>"
}
```

- **Integers, strings, booleans, lists and objects only. No floats.** It's canonicalized with RFC 8785, and `record_hash` is the SHA-256 of that form without the `record_hash` field.
- **The schema** is [docs/schemas/decision-record-0.1.json](schemas/decision-record-0.1.json). `vexorgate.record.validate_record(rec)` checks a record against it, and checks its hash, without extra packages.
- **`scope.fingerprint`** is what an authorization layer binds as the state the decision was made against. A new revision changes it.
- **`call.fingerprint` is an audit link only.** It leaves out volatile fields, so it can't stand in for an intent hash. An authorization layer hashes the full action as executed, its own way.
- **`approval.expires_at`** is set when a person's approval was used. An authorization based on it shouldn't outlive it.
- The record isn't signed. Signing belongs to the authorization layer.

Mapping for authorization layers: allow → authorize, ask → step-up (a person approves; feed it back with `gate.approve`, so the ledger counts the action once), block → deny, error → deny.

## Stability

From v0.6.1:
- **Within one version** (`scope_version` 0.2, `record_version` 0.1), nothing changes: the canonical form, the scope fingerprint, the record hash and the fields stay exactly as documented.
- **Any change gets a new version** (for example `record_version` 0.2 with its own schema file), announced in the CHANGELOG.
- **Across 0.x versions, fields are only added,** never renamed, removed or given a new meaning.

## Not enforced yet (planned for v0.8)

These fields are accepted and included in the fingerprint, but **not enforced yet**:

- `provenance` (where each sensitive value came from)
- `amendments` and `by` / `user_turn` (a widening must point to the user's message)
- `order_rules`
- checks on sensitive reads
- running the model only for sensitive actions

Cases that depend on them are scored separately.
