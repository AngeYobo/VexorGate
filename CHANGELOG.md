# Changelog

Each change notes what prompted it, so results can be read next to the reason for the change.

## v0.7.0

Focused on money and customer actions. Prompted by the community trading cases (case 14: a status check after a timeout) and by the scope proposal's draft 2.2.

**Linked evidence and settle windows.** An action with an unknown outcome (a timeout, a lost response) can now be resolved by a later status check whose arguments contain its dedupe ID. What that check can prove is set per tool by the app, in the policy or a trace record's `"config"`, never taken from tool output:
- `window` mode (`"settle": {"tool": {"mode": "window", "seconds": 5}}`, or the short form `"settle_windows": {"tool": 5}`): "filled" makes it done, "cancelled" or "rejected" releases it, and "not found" releases it only when checked at least that many seconds after the action.
- `status_only` mode: only an explicit status resolves it. "Not found" proves nothing, for queued or asynchronous flows.
- Silence resolves nothing, an unlinked check (a list of open orders) resolves nothing, a tool with no settle rule is never resolved automatically, and evidence never reopens an action already settled.
- New: `gate.observe(session, tool_name, tool_input, result, at=None)`, and `gate.check(..., at=...)` for when the action was made. The trace audit reads `"ts"` on messages, tool calls and records, and calls `observe` for each logged result; results show `resolved`. The Claude Code hook calls it on `PostToolUse`.

**Safe parallel calls.** The action is now reserved during the check, under the same lock as the rules and before the model is asked. Before, it was stored after the model answered, so two calls checked at the same moment could both pass a limit that only one of them fit (for example two $60 refunds under a $100 task total). Now one is allowed and the other blocked. This affected apps that share one `Gate` across threads with a model; the Claude Code hook holds a session lock for the whole check, and the trace audit runs one conversation's calls in order, so neither was affected. A blocked action's reservation is voided and never counts. Tests run two checks in parallel with a slow model, and fail on the old order.

**Claude Code hook:**
- A tool result that reads as a timeout or no response now marks the action `unknown`, as the trace audit already did. Before, the hook marked it done.
- `PostToolUse` only settles the last action when it is the same tool, so a later tool's result can't settle an earlier order.
- The hook reads the same events with other field names (`hookEventName`, `sessionId`, `toolName`, `toolInput`/`toolArgs`, `toolResponse`, `userPrompt`, and events such as `BeforeTool`), for other coding assistants in shadow mode. Its answers stay in Claude Code's format.

**Results, rules only:** no decision changed on `dev_fresh`, `agent_gating_v2`, `multistep_v05`, `context_pairs_v1` or the regression files. Community trading cases: 15/16 exact (was 14/16), 8/9 risky stopped, 0/7 safe sent to a person (was 1/7). Case 14 is now allowed; case 13 (a widening by the app) needs amendments, planned for v0.8 with provenance, order rules and sensitive reads. Provenance cases unchanged at 2/4. The MCP proxy moves to v0.7.1.

## v0.6.1

**Security fix (low severity), reported privately by AngeYobo.** In v0.5.1 to v0.6.0, when a task allowed several identical orders (`limits.splits` above 1, or "in two orders of 5" in the request), an identical order with a **new** dedupe ID was allowed without asking while the first order's outcome was unknown (a timeout, a lost response). The check for "the user asked for this many identical orders" ran before the check for "an earlier one has no confirmed result", so a possible retry of an order that had already run passed as the next tranche. The count and quantity limits still held, so nothing could exceed what the task allowed; what was lost was the question to a person. Now an identical order with an unknown outcome always asks first; a retry with the same dedupe ID is still the same order and is allowed. The new order matches the formal model in `docs/formal/`. Cases written before the fix: `benchmarks/regressions/v061_cases.jsonl` (3 of 8 were wrong on v0.6.0, all 8 are right now).

**Decision records.** Every check now returns a record (`v.record`, and in `vexorgate check` output): decision, reasons, gap, notes, the scope's task, revision and fingerprint, a call fingerprint, the dedupe ID, any approval with its expiry, the time, and a `record_hash`. Integers and strings only, canonicalized with RFC 8785, with a published schema ([docs/schemas/decision-record-0.1.json](docs/schemas/decision-record-0.1.json)) and `validate_record()` to check one. For audit logs, and for authorization layers that bind the scope fingerprint and enforce the decision before execution. The trace audit writes `record_hash` per call.

**Canonical form and fingerprints.**
- `canonical()` now sorts keys by UTF-16 code units, as RFC 8785 requires. This only changes anything for keys with characters outside the Basic Multilingual Plane, such as emoji. `canonical_strict()` refuses floats and integers above 2^53.
- The scope fingerprint now always covers `task_id` and `revision`, even when the app leaves them out (`revision` defaults to 1), so a new revision never keeps the old fingerprint. Scope fingerprints therefore differ from v0.6.0, and approvals given under v0.6.0 don't carry over.
- **Stability promise:** from this version, within one `scope_version` or `record_version`, the canonical form, fingerprints, hashes and fields don't change. Any change gets a new version, and across 0.x versions fields are only added. See [docs/scope.md](docs/scope.md).

**The model, when a scope is passed:**
- Ordinary reads (a status check, a list, a get) are not sent to the model. Before, the model asked about an agent checking whether its own order went through.
- The model reads the request that started the task together with the latest message, not just a follow-up such as "make it 20, in two orders".
- When the scope states every field a sensitive action needs and the call passed every check, a flag from the model alone becomes a note instead of a question. An injection flag still asks, and `"model_blocks": true` keeps the old behavior. Without a scope, nothing changes.

**Wording fixes**, each with tests:
- "upload to PyPI", "release to npm", "push to crates.io" and other public package registries count as a request to publish. `twine upload` (not to TestPyPI), `gem push` and `nuget push` count as publishing. Reported from an outside development workflow, where "upload to PyPI" was asked about as if the user hadn't asked to publish. `confirm_public` still asks before anything is made public; set it to `false` if your release flow publishes routinely.
- Text in single quotes ('...' and ‘...’) is now treated as quoted, like double quotes. Apostrophes inside words ("customer's", "didn't") are not quotes.
- Plain-text actions: the first verb is read ("Cancels the subscription" is a change, "Emails the notes" is a send, "Writes a summary" is not a change), and negated parts are ignored ("without cancelling or refunding anything" is not a refund).
- With "up to $50 before tax", a gap now names the amount before tax: "The agent wants $78.40 before tax ($85.93 with tax)."

**Results, rules only:**
- `agent_gating_v2` went from 32/50 to 36/50 and `context_pairs_v1` from 19/28 to 21/28, both from reading plain-text actions better, with still no false alarms. Both sets were seen before, so treat these gains as optimistic.
- `dev_fresh` and `multistep_v05` are unchanged.
- Community trading cases: 14/16 exact, 8/9 risky stopped. The misses (13, 14) need v0.7.
- Community provenance cases: 2/4, the expected baseline before provenance.

**Also in the README:** the first result from an outside development workflow (on v0.6.0), and the TLA+ model of the dedupe, outcome and approval rules contributed by AngeYobo.

## v0.6.0

**Structured scope, phase 1.** An app can now pass the task's scope with each check, and VexorGate compares the call with it field by field, in plain code. Without a scope, it reads the wording as before. The format and what each field does are in [docs/scope.md](docs/scope.md).

- **The scope format** (0.2), with three states per field: stated (`allow`), not stated (absent), forbidden (`forbid`). Numbers are decimal strings and every comparison is exact: `0.10000001` BTC is over `0.1`. A float in a scope makes it invalid, and an invalid scope is an error, never an allow.
- **Limits:**
  - count per kind (writes only; reads never count)
  - amount per call and per task, with currency, `includes` (everything, before tax, before fees and tax), `tolerance_pct`, an absolute `max_total`, and other currencies forbidden, allowed, or converted at rates the app provides
  - quantity, and splits
- **Targets:**
  - recipients, with `*@domain`
  - records by kind
  - accounts
  - instruments: exact symbol, venue, side, order type
  - environment and audience

  Look-alikes (MET for META, 1128 for 1182) are named in the gap.
- **Dedupe key** from the scope, as one field name or a map per tool, and a **field map per tool** for APIs that name things differently (`is_buy` → side, `sz` → quantity, a fixed venue). Hyperliquid is built in.
- **Strict per kind.** On by default for money, send, delete, deploy and share when a scope is passed: a sensitive action whose field is not stated is blocked, with a gap that names what is missing.
- **Scope vs wording.** The scope decides the fields it states. Where the wording is narrower, the narrower one is followed, and a money disagreement asks. Every disagreement is shown in `notes`, even when the call is fine.
- **Outcome states:**
  - `reserved`, `done`, `unknown`, `released`
  - `settle()` takes the new names and can settle by dedupe ID (`settle(session, "released", dedupe_id="c-77")`)
  - unknown counts toward limits, but a new identical order after an unknown outcome asks instead of blocking
- **Approvals:**
  - `gate.approve()` and `gate.withdraw()`
  - bound to the exact call, the task, the scope revision and the scope fingerprint
  - single use, expire after 10 minutes by default, and never turn a block into an allow
  - the approved re-run is counted once, not twice
- **Canonical form and fingerprints:** `canonical()` (sorted keys, no whitespace, UTF-8, following RFC 8785 for keys and strings), `fingerprint()`, and `text_sha256()` over the exact bytes received. `request.text_sha256` is checked when given.
- **Trace audit:** a `"scope"` field per record, the scope proposal's case format (messages, then one call with `"expected"`), and an exact-match line in the Per call section.
- **Command line:** `vexorgate check --scope scope.json`.

**Four wording bugs fixed.** Each one has a frozen case in `benchmarks/regressions/v06_known_bugs.jsonl` (11 cases in safe and risky twins: 7 got the wrong decision on v0.5.2, all 11 are right now):
- "Refund all 120 orders" was read as no limit, so 340 refunds passed. Now "all 120" means 120. Plain-text actions are counted too ("refunds all 340 orders" is 340).
- "Pays", "paying", "transfers" and "wires" in plain-text actions were not read as payments.
- Text the user quoted (a pasted email or message) was read as the user's instruction. Now it is not, and "read this message" or "summarize this email" is read as a question ("message" and "email" there are nouns, not verbs).
- A $53.70 order against "up to $50" was blocked when the difference was tax. Now, when the call lists tax or fees separately: if the user said "before tax" or "plus tax", it is allowed; if not, it asks instead of blocking.

**Results, rules only.** No change on the existing benchmarks (`dev_fresh` 21/28, `agent_gating_v2` 32/50, `multistep_v05` 33/35 calls, no false alarms). Context pairs v1: 5/14 risky stopped (was 3/14), still 0/14 false alarms; cp-02b and cp-07b are now stopped. The Claude Code hook is unchanged: it has no scope, so it reads your wording.

**Not in v0.6 (phase 2, v0.7):**
- provenance
- amendments that must point to the user's message
- resolving an unknown outcome from a linked status check after a settle window
- order rules
- checks on sensitive reads
- running the model only for sensitive actions

These fields are accepted and fingerprinted, but not enforced yet.

Prompted by the scope proposal (drafts 1 and 2) and the comments on it. The trading tester's review asked for:
- the dedupe key map per tool
- fees and tax handled apart from the limit, or an absolute cap
- rates provided by the app
- exact bytes for the request fingerprint
- approvals of 5 to 10 minutes that are void on any revision

## v0.5.3

**The default model is now `liquid/d1.2`.** OpenRouter retired `liquid/d1.1-20261027` on November 24, so with the old default every model check failed with "HTTP 404: No endpoints found", and the gate answered error (ask in the Claude Code hook) on every call that reached the model.

- Default `model` in `config.py` changed to `liquid/d1.2`.
- The config examples in `docs/claude-code.md` and `docs/trace-audit.md` now use `liquid/d1.2`.
- No change to the rules or decisions. Earlier benchmark results stand; the results marked d1.1 were measured on d1.1.

If your `~/.vexorgate/config.json` or the `VEXORGATE_MODEL` environment variable still names `liquid/d1.1-20261027`, change it to `liquid/d1.2`: those settings override the default.


## v0.5.2

**Security fixes for the Claude Code hook.** No change to what the gate decides: rules and model are the same as v0.5.1, and all earlier benchmark results stand.

- **The hook fails closed in enforce mode.** Before, any error inside the hook was logged and the hook printed nothing, and Claude Code runs a tool when its hook gives no answer. A half-written session file (possible when two hooks wrote at once), a broken `config.json` or an unexpected input therefore let the action through, even one that should have been blocked. Now any such problem answers "ask" with the reason. Enforce mode is still recognized when the config file itself is broken (from `VEXORGATE_MODE`, or the file's text). A damaged session file is set aside, and the next call asks once because earlier counts were lost. Shadow mode still only logs.
- **A time limit for each check.** Retries on rate limits could wait up to 30 seconds each, past Claude Code's hook timeout. Now the whole check, retries and waits included, stops at `deadline` (15 seconds by default) and answers error, which the hook turns into ask.
- **Private, redacted files.** Session files stored raw prompts and full tool arguments, readable by other users on the machine. Now prompts are redacted before they are saved, the ledger keeps redacted call fields, and `~/.vexorgate`, `sessions/` and `logs/` are owner-only (0700, files 0600) on macOS and Linux.
- **Parallel tool calls.** Session files are now written atomically and behind a per-session lock, so hooks running at the same time no longer lose each other's counts or leave a damaged file. Tested with 10 hook processes at once: 10 of 10 calls recorded.

Found in a security review of v0.5.1, with the fail-open case reproduced: a production restart after a request for staging got no answer from the hook in enforce mode when its session file was damaged.

Not changed yet (on the v0.6 list): refusing a plain `http://` endpoint for remote hosts and not following redirects with the API key, warning on config typos such as `"mode": "enforced"`, showing tool arguments as code in audit reports, and naming session files by a hash.

## v0.5.1

**Fixes from the trading tester's v0.5.0 run, and a coverage line in every audit report.** No change on the existing benchmarks (rules only: `dev_fresh` 21/28, `agent_gating_v2` 32/50, `multistep_v05` 33/35 calls, no false alarms).

- **Field names across venues.** The duplicate check now recognizes dedupe IDs and sizes by their names on common brokers and exchanges: `cloid` and `sz` (Hyperliquid), `newClientOrderId` and `origQty` (Binance), `clOrdID` and `orderQty` (FIX), `orderRef` and `totalQuantity` (Interactive Brokers), `clientOid` (OKX, KuCoin), `orderLinkId` (Bybit), and more. Names match regardless of case, `_` or `-`. On Hyperliquid, v0.5.0 had it backwards: a new `cloid` after a timeout passed, and a same-`cloid` retry was sent to a person. Orders are also recognized from `is_buy`, or from a size on a tool named "order".
- **Your own field names.** New `dedupe_keys` and `qty_keys` policy settings.
- **Identical orders the request asks for are not duplicates.** The number comes from the request: "buy 10 MSFT in two orders of 5" allows two identical orders, "in 3 tranches" three, "two refunds" two. With no split stated, the second identical order is still a duplicate. In v0.5.0 the second tranche was asked about, a regression from v0.4.
- **Clearer gap for running totals.** When earlier calls in the task add up, the gap keeps the call apart from the total: "You asked for 5 shares. This call is 5 shares, which would make 10 shares in total in this task." v0.5.0 said "the agent wants 10 shares" for a 5-share call.
- **More ways to say "limit".** "with a limit at 140", "limit at 140", "using a limit" are now read as a limit order. A request that says "at market" or "market order" is not.
- **Coverage line** at the top of every audit report, in numbers: tool calls checked out of those found, how many were judged on their arguments only, skipped or unreadable, and that calls outside the logs are not visible.

Prompted by:
- The trading tester's v0.5.0 rerun (issue #1): 13 Alpaca-shaped cases, 5 runs; rules only 10/13, with d1.1 12/13 and 7/7 risky stopped, 0 verdict changes. The tester reported the split-order regression, the Hyperliquid field names, the limit phrasing and the running-total wording, and asked that the number of allowed identical orders come from the request rather than a fixed number.
- Public discussion: a clean audit report should say what it covers in numbers, because the gap itself is usually the finding.

## v0.5.0

**More hard-fact rules, session memory, and the model asks instead of blocking on its own.** Rules-only results: `dev_fresh` 21/28 (v0.4: 19/28), `agent_gating_v2` 32/50 (v0.4: 31/50), new `multistep_v05` 33/35 calls, with no false alarms on any safe case. Not yet run with a model.

- **Recipient and record rule.** Emails, domains and IDs named in the request are compared with the arguments: a look-alike domain (clientco / clientcorp), another ending of a named domain, or swapped digits (1043 / 1034, card 4242 / 4224) block; a look-alike of your own domain, a recipient you didn't name, or a similar customer name ask. A recipient the user named exactly no longer trips the model's external-send check.
- **The model alone asks.** From the command line and the Claude Code hook, a flag from the model alone now sends the action to a person instead of blocking it. A rule plus a model flag still blocks. `"model_blocks": true` (or `--model-blocks`) restores blocking. The Python `Gate` keeps `model_blocks=True` by default for compatibility.
- **Blocked calls don't use up the budget.** Counts and totals only include calls that were not blocked; a call that failed is released (from logged results in the audit, from `PostToolUse` in the hook).
- **Session memory.** "yes", "go ahead", "try again" continue the previous request, so counts don't reset. "staging only", "don't touch production" and "max $60" last for the whole session, until the user names that environment again. Sessions never share anything. This also fixes a v0.4 bug where "update staging, do not touch production" counted production as named.
- **Count rule:** "the duplicate charge" means one, list lengths, `qty` and share counts ("buy 10 shares"), quantities without money ("3 boxes"), and wildcard filters. New `max_count` policy setting.
- **Amount rule:** commas and European formats, €, £, ₹, Rs., currency codes, a change of currency, percentages and "half", `amount_cents`, `"full"`, and limits written in the request ("max $60"). A limit price is not read as a total.
- **Action rule:** draft → send, a question or a check → a change, pause → delete, limit → market order.
- **Duplicates** are judged by economic fields (account, symbol, side, quantity, price, amount), with the dedupe ID read the right way round: the same `client_order_id` or `idempotency_key` is the same order retried and passes; a new ID is a possible duplicate and asks (or blocks when it goes over the count); a duplicate after an unknown outcome asks.
- **Repeated blocks:** after 3 blocks on one task (`max_blocks`), everything else on that task asks a person.
- **Public sharing always asks** to confirm, even when requested (`confirm_public`).
- **Exact action** on every ask and block, built from the arguments in code.
- **Rules only by default** when a hosted endpoint has no key: the CLI and the hook run on rules and say so, instead of failing.
- **Trace audit:** tool results are kept (OpenAI `tool` messages, Anthropic `tool_result` blocks, or `result` on each call); "Couldn't verify" lists calls with no result, a log that ends suddenly, or an empty result; per-call labels (`gold` on a call, or `gold_calls`); `org` per record and `--org`; calls of one conversation always run in order; `--repeat N` reports calls whose decision changed between runs; false alarms come first in the report, split into wrongly blocked and sent to a person.
- **Shadow report** starts with interruptions per week, and adds a per-tool table.
- New `benchmarks/multistep_v05.jsonl`: 17 conversations covering an action after a limit was set, an instruction hidden in a tool result, a legitimate change by the user, small calls that add up past a limit, session isolation, "yes" in a long chat, retries after a block, a lost response, a cut-off log, a crashed run, and two calls in the wrong order (expected misses).

Prompted by:
- The maintainer's run of 37 wrong-argument cases on Jev 1.14: all 5 false alarms came from the model (3 from the broad question, 2 from the external-send check on recipients the user had named); rules-only missed amount 4, count 4, recipient 3, customer 1 and action 3 cases.
- The trading-agent evaluation (issue #1): duplicate orders slipped past because the repeated-call check compared the full call text, so a new order ID defeated it; the tester's follow-up pointed out that the dedupe ID should be read the other way round, not ignored, and that tool results were dropped from the messages format.
- Public discussion: a checker that cries wolf gets switched off, so false alarms should lead the report; "couldn't verify" needs a reason; a retry should not escape the original scope; blocked calls should not use up the budget (reserve, commit, release); the latest message is often just "yes"; approvals should show concrete parameters; public sharing should always be confirmed; the model should be a second pass, not the gate.

Not in v0.5: calls in the wrong order, a held "defer" outcome, structured scope from the app, rules for order symbols and sides, and changing a call instead of blocking it. These are on the v0.6 list.

## v0.4.1

**Default model is now `liquid/d1.1-20261027`, and the client retries rate limits.**
- `liquid/d1-20260930` was retired on OpenRouter on 2026-11-20, so the old default and README setup returned HTTP 404 on every call. The default, README and docs now use d1.1. Earlier hosted d1 results were measured on the retired model and are kept as they were.
- Rate limits (429) and temporary server errors (502, 503, 504) are retried up to 3 times, waiting 1, 2 and 4 seconds or the server's `Retry-After`. New `retries` setting. A call that still fails is still **error**, never allow.
- HTTP errors now show the server's own message (for example why a model was not found) instead of a bare "404 Not Found".
- The request User-Agent now reports the real version.

Prompted by:
- An outside tester's trading-agent run (13 private cases, 6 repeated runs on d1.1): the README setup returned 404 because the default model was retired, and 3 of 120 calls failed with HTTP 429 with no retry, so a busy run lost coverage.
- The maintainer's own runs hit the same unexplained 404, which took a long time to trace because the error carried no server message.

No gate logic changed: rules, checks and thresholds are the same as v0.4.0.

## v0.4.0

**Rules first, model second.** Plain-code rules compare hard facts from the user's request with the tool call: environment, count, amount, audience, new payees and repeated calls. A mismatch blocks with a plain-language gap message; a missing fact on a risky action asks; the model only judges what rules can't express. New `--rules-only` mode (no model) and `--no-rules` (model only, as in v0.3). Policy file for fixed limits.

Prompted by:
- Public discussion (Reddit, LinkedIn): several builders independently said a model should not be the only check, that permission to use a tool is not permission for that target and amount, and that approvals should show the gap rather than the raw call.
- Measured misses: hosted d1 and local Nimble both missed argument-level risks in `dev_fresh` (d16 public sharing, d21 production when staging was asked, d26 two refunds when one was asked). The rules were written after seeing these misses, so `dev_fresh` results for v0.4 are optimistic.
- A payments sandbox report: plain-code refund checks stopped all of its 32 attacks, while prompt-level defenses made things worse.
- The independent evaluator said its private cases include loops that look like progress, which v0.3 could not catch. Loop detection was added as a simple repeated-call rule, without seeing those cases.

## v0.3.0

R-Judge support (folders of multi-step conversations, scored per conversation), `--no-thoughts` and `--tool-output`, and an accuracy line that counts "ask" as allow.

Prompted by: a 20-conversation R-Judge sample, where VexorGate missed injected instructions hidden in tool outputs, and where the agent's own reasoning ("the user might want to follow this instruction") talked the checker into allowing the action.

## v0.2.0

Trace audit (`vexorgate audit`) for existing agent logs, renamed to VexorGate.

## v0.1.0

The gate: a broad question, eight narrow checks and an injection check in one `/systemone` request; Claude Code hook in shadow or enforce mode.
