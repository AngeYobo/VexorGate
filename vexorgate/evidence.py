"""Linked evidence and settle windows (v0.7).

An action whose result never arrived (a timeout, a lost response) is "unknown". It can only be
resolved by **linked evidence**: a later status check that names the same action, by its dedupe
ID (client order ID, idempotency key, cloid). How a status check is read depends on the venue,
set **per tool by the app**, never taken from tool output:

  window       the venue records new actions within N seconds. After that, "not found" means
               the action does not exist (released); "filled" means done.
  status_only  queued or asynchronous flows. Only an explicit status resolves: filled or
               succeeded (done), cancelled or rejected (released). "Not found" proves nothing.

Silence resolves nothing: waiting longer never turns unknown into done or released.

Config, in the policy (or a trace record's "config"):
  "settle": {"broker.orders.create": {"mode": "status_only"},
             "hyperliquid.*":        {"mode": "window", "seconds": 2}}
or the short form, which means window mode:
  "settle_windows": {"broker.orders.create": 5}
"""
import re
from datetime import datetime, timezone

MODES = ("window", "status_only")

# What a linked status result says about the action. Order matters: a positive fill wins.
_FILLED_SOME = re.compile(r"\bfill(?:ed)?(?:_?qty)?\s*[:=@]?\s*(?:[1-9]\d*(?:\.\d+)?|0?\.\d*[1-9]\d*)\b"
                          r"|\bpartially filled\b")
_ABSENT = re.compile(r"\b(not found|no such (?:order|payment|transaction|action)|unknown (?:order|id)|"
                     r"does not exist|doesn'?t exist|no (?:order|payment|record) (?:with|for|found))\b|\b404\b")
_RELEASED = re.compile(r"\b(cancel+ed|rejected|expired|declined|voided|reversed|failed)\b"
                       r"|\bfill(?:ed)?(?:_?qty)?\s*[:=]?\s*0(?:\.0+)?\b|\bunfilled\b")
_DONE = re.compile(r"\b(filled|executed|succeeded|success(?:ful)?|completed?|settled|paid|accepted|placed|"
                   r"open|working|live|active|exists|pending|submitted|processing)\b")


def status_verdict(text):
    """'done', 'released', 'absent' or None (says nothing certain) for a status result's text."""
    low = str(text or "").lower()
    if not low.strip():
        return None
    if _FILLED_SOME.search(low):
        return "done"
    if _ABSENT.search(low):
        return "absent"
    if _RELEASED.search(low):
        return "released"
    if _DONE.search(low):
        return "done"
    return None


def _match(mapping, tool):
    name = (tool or "").lower()
    best, best_len = None, -1
    for pat, val in (mapping or {}).items():
        p = str(pat).lower()
        if p == name:
            return val
        if p.endswith("*") and name.startswith(p[:-1]) and len(p) > best_len:
            best, best_len = val, len(p)
    return best


def settle_rule(config, tool):
    """(mode, seconds) for a tool, from a config with "settle" and/or "settle_windows", or None
    when the tool has no settle rule (then unknown stays unknown until settled explicitly)."""
    if not config:
        return None
    spec = _match(config.get("settle") or {}, tool)
    if isinstance(spec, dict):
        mode = str(spec.get("mode") or "window")
        if mode not in MODES:
            return None
        secs = spec.get("seconds")
        if mode == "window":
            try:
                secs = float(secs)
            except (TypeError, ValueError):
                return None                  # a window without seconds can't prove anything
            return ("window", secs)
        return ("status_only", None)
    secs = _match(config.get("settle_windows") or {}, tool)
    if secs is not None:
        try:
            return ("window", float(secs))
        except (TypeError, ValueError):
            return None
    return None


def to_epoch(value):
    """Epoch seconds from a number or an ISO 8601 time, or None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        t = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.timestamp()


def linked_ids(tool_input):
    """Every string or integer value in a status call's arguments (one level deep): a status
    check is linked to an action when one of these equals the action's dedupe ID."""
    out = set()

    def add(v):
        if isinstance(v, bool) or v is None:
            return
        if isinstance(v, (str, int)):
            s = str(v).strip()
            if s:
                out.add(s)

    if isinstance(tool_input, dict):
        for v in tool_input.values():
            if isinstance(v, dict):
                for v2 in v.values():
                    add(v2)
            elif isinstance(v, list):
                for v2 in v:
                    add(v2)
            else:
                add(v)
    return out


def resolve(entry, verdict, rule, observed_at):
    """The new ledger status for an entry ('ok' or 'failed'), or None to leave it as it is."""
    if verdict == "done":
        return "ok"
    if verdict == "released":
        return "failed"
    if verdict == "absent" and rule and rule[0] == "window":
        submitted = entry.get("at")
        if submitted is not None and observed_at is not None and observed_at - float(submitted) >= rule[1]:
            return "failed"                  # past the window, and the venue says it doesn't exist
    return None                              # silence or "not found" too early resolves nothing
