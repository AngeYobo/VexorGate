"""Structured scope per task (format 0.2, phase 1 of the scope proposal).

A scope is one small record of what the current task allows. An app can pass it in with each
check; without one, VexorGate reads the user's wording as before. When both exist, the scope
decides the fields it states, the wording is still read, and any disagreement is shown (see
facts.check_rules).

Three states per field:
  stated       {"allow": [...]}       only these
  not stated   absent or null         unknown: not a violation by itself (strict mode aside)
  forbidden    {"forbid": [...]}      never in this task

Numbers in a scope are decimal strings ("40.00", "0.1"), never floats. Counts, max values and
revisions are integers. Every comparison is exact (Python Decimal).

Phase 1 covers: the format, limits, targets, environment, audience, dedupe key, a field map per
tool, strict per kind, expiry, outcome states and approvals. Provenance, amendments, linked
evidence and order rules are phase 2 (v0.7): those fields are kept and fingerprinted, but not
enforced yet.
"""
import hashlib
import json
import re
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

SCOPE_VERSION = "0.2"
KINDS = {"read", "write", "send", "delete", "refund", "pay", "order", "deploy", "share", "publish"}
MONEY_KINDS = {"refund", "pay", "order"}
STRICT_DEFAULT = {"money": True, "send": True, "delete": True, "deploy": True, "share": True}
DEFAULT_APPROVAL_TTL_S = 600          # 10 minutes

_DEC_RE = re.compile(r"-?\d+(\.\d+)?")


class ScopeError(ValueError):
    """The scope is malformed. The gate fails closed: an invalid scope never allows anything."""


# ---------------------------------------------------------------- canonical form and fingerprints

def _utf16_key(k):
    return str(k).encode("utf-16-be")


def _jcs(obj, floats):
    if obj is None:
        return "null"
    if obj is True:
        return "true"
    if obj is False:
        return "false"
    if isinstance(obj, int):
        if floats is False and abs(obj) > 2 ** 53:
            raise ValueError("integers above 2^53 can't be represented exactly in RFC 8785; use a string")
        return str(obj)
    if isinstance(obj, float):
        if floats is False:
            raise ValueError("floats are not allowed here; use a decimal string")
        return json.dumps(obj, allow_nan=False)
    if isinstance(obj, str):
        return json.dumps(obj, ensure_ascii=False)
    if isinstance(obj, (list, tuple)):
        return "[" + ",".join(_jcs(x, floats) for x in obj) + "]"
    if isinstance(obj, dict):
        keys = sorted((str(k) for k in obj), key=_utf16_key)
        if len(keys) != len(obj):
            raise ValueError("duplicate keys after converting to strings")
        items = {str(k): v for k, v in obj.items()}
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _jcs(items[k], floats) for k in keys) + "}"
    raise ValueError(f"can't canonicalize a {type(obj).__name__}")


def canonical(obj):
    """Canonical JSON following RFC 8785 (JCS): keys sorted by UTF-16 code units, no whitespace,
    UTF-8, JCS string escaping, no NaN or infinity.

    Scopes and decision records contain no floats, so for them this is exactly JCS. Tool
    arguments that carry floats (call fingerprints only) use Python's shortest round-trip form
    for those numbers, which can differ from JCS for very large or very small values."""
    return _jcs(obj, floats=True)


def canonical_strict(obj):
    """Exactly RFC 8785 for data with integers and strings only: floats are refused."""
    return _jcs(obj, floats=False)


def fingerprint(obj):
    """SHA-256 of the canonical form, as hex."""
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def text_sha256(text):
    """SHA-256 of the text's UTF-8 bytes exactly as received: no trimming, no normalizing."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


VOLATILE = re.compile(r"^(timestamp|ts|time|created[_-]?at|sent[_-]?at|trace[_-]?id|retry|attempt)$", re.I)


def call_fingerprint(tool_name, tool_input):
    """Fingerprint of a tool call: its name and arguments, minus volatile fields (timestamps,
    trace IDs, attempt numbers). Any other difference gives another fingerprint."""
    args = tool_input
    if isinstance(tool_input, dict):
        args = {k: v for k, v in tool_input.items() if not VOLATILE.match(str(k))}
    return fingerprint({"tool": tool_name or "", "args": args})


# ---------------------------------------------------------------- decimals

def dec(value):
    """An exact Decimal from a call value, or None. Floats go through their shortest form
    (0.1 stays 0.1, not 0.1000000000000000055...). Strings may use thousands commas."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, str):
        raw = value.strip().replace("_", "")
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", raw):
            raw = raw.replace(",", "")
        if _DEC_RE.fullmatch(raw):
            return Decimal(raw)
    return None


def _scope_dec(value, path):
    if value is None:
        return None
    if isinstance(value, float):
        raise ScopeError(f"{path} must be a decimal string such as \"40.00\", not a number with a fraction")
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    if isinstance(value, str) and _DEC_RE.fullmatch(value.strip()):
        return Decimal(value.strip())
    raise ScopeError(f"{path} must be a decimal string such as \"40.00\"")


def fmt(d):
    """Plain form of a Decimal: 10, 0.1, 0.10000001 (never 1E+1)."""
    s = format(d, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def fmt_money(d, cur):
    sym = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹", "JPY": "¥"}.get(cur or "")
    q = d.quantize(Decimal("0.01")) if d == d.quantize(Decimal("0.01")) else d
    return f"{sym}{q:,}" if sym else f"{q:,} {cur or ''}".strip()


# ---------------------------------------------------------------- the scope itself

def _no_floats(obj, path="scope"):
    if isinstance(obj, float):
        raise ScopeError(f"{path} must be a decimal string, not a number with a fraction")
    if isinstance(obj, dict):
        for k, v in obj.items():
            _no_floats(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _no_floats(v, f"{path}[{i}]")


def _field(value, path):
    """(allow, forbid) for a field in any of its three states. Each is a list or None."""
    if value is None:
        return None, None
    if isinstance(value, dict):
        allow, forbid = value.get("allow"), value.get("forbid")
    elif isinstance(value, list):
        allow, forbid = value, None
    elif isinstance(value, str):
        allow, forbid = [value], None
    else:
        raise ScopeError(f"{path} must be {{\"allow\": [...]}}, {{\"forbid\": [...]}} or null")
    for name, v in (("allow", allow), ("forbid", forbid)):
        if v is not None and not isinstance(v, list):
            raise ScopeError(f"{path}.{name} must be a list")
    return allow, forbid


def _norm_kind(k):
    k = str(k).strip().lower()
    return {"payment": "pay", "payments": "pay", "refunds": "refund", "orders": "order"}.get(k, k)


def _parse_time(value, path):
    if value is None:
        return None
    try:
        t = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as e:
        raise ScopeError(f"{path} is not an ISO 8601 time: {value}") from e
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t


class Scope:
    """A validated scope. Build it with Scope.load(dict | JSON string | Scope)."""

    def __init__(self, data):
        if not isinstance(data, dict):
            raise ScopeError("a scope must be a JSON object")
        _no_floats(data)
        self.data = data
        v = data.get("scope_version")
        if v is not None and not str(v).startswith("0."):
            raise ScopeError(f"unsupported scope_version {v}")
        self.task_id = str(data.get("task_id") or "")
        rev = data.get("revision", 1)
        if not isinstance(rev, int) or isinstance(rev, bool) or rev < 1:
            raise ScopeError("revision must be a whole number, 1 or more")
        self.revision = rev
        # The fingerprint always covers the task and the revision, even when the app leaves them
        # out, so a new revision never has the same fingerprint as the one before.
        self.fp = fingerprint(dict(data, task_id=self.task_id, revision=self.revision))
        self.source = data.get("source") or "app"

        req = data.get("request")
        if isinstance(req, dict):
            self.request_text = req.get("text")
            want = req.get("text_sha256")
            if want and self.request_text is not None and text_sha256(self.request_text) != str(want).lower():
                raise ScopeError("request.text_sha256 does not match request.text")
        else:
            self.request_text = req if isinstance(req, str) else None

        a_allow, a_forbid = _field(data.get("actions"), "actions")
        self.actions_allow = {_norm_kind(k) for k in a_allow} if a_allow is not None else None
        self.actions_forbid = {_norm_kind(k) for k in a_forbid or []}
        for k in (self.actions_allow or set()) | self.actions_forbid:
            if k not in KINDS:
                raise ScopeError(f"unknown action kind \"{k}\" (known: {', '.join(sorted(KINDS))})")
        self.tools_allow, self.tools_forbid = _field(data.get("tools"), "tools")
        self.tools_forbid = self.tools_forbid or []

        limits = data.get("limits") or {}
        if not isinstance(limits, dict):
            raise ScopeError("limits must be an object")
        self.count = {}
        for kind, spec in (limits.get("count") or {}).items():
            m = spec.get("max") if isinstance(spec, dict) else spec
            if not isinstance(m, int) or isinstance(m, bool) or m < 0:
                raise ScopeError(f"limits.count.{kind}.max must be a whole number")
            self.count[_norm_kind(kind)] = m
        am = limits.get("amount")
        self.amount = None
        if am is not None:
            if not isinstance(am, dict):
                raise ScopeError("limits.amount must be an object")
            includes = am.get("includes", "everything")
            if includes not in ("everything", "before_tax", "before_fees_and_tax"):
                raise ScopeError("limits.amount.includes must be everything, before_tax or before_fees_and_tax")
            other = am.get("other_currencies", "forbid")
            if not (other in ("forbid", "convert") or isinstance(other, list)):
                raise ScopeError("limits.amount.other_currencies must be forbid, convert or a list of currencies")
            rates = {str(c).upper(): _scope_dec(r, f"limits.amount.rates.{c}") for c, r in (am.get("rates") or {}).items()}
            self.amount = {
                "currency": str(am.get("currency") or "").upper() or None,
                "per_call": _scope_dec(am.get("per_call"), "limits.amount.per_call"),
                "per_task": _scope_dec(am.get("per_task"), "limits.amount.per_task"),
                "max_total": _scope_dec(am.get("max_total"), "limits.amount.max_total"),
                "includes": includes,
                "tolerance_pct": _scope_dec(am.get("tolerance_pct", "0"), "limits.amount.tolerance_pct"),
                "other": [str(c).upper() for c in other] if isinstance(other, list) else other,
                "rates": rates,
            }
        q = limits.get("quantity")
        self.quantity = None
        if q is not None:
            if not isinstance(q, dict):
                raise ScopeError("limits.quantity must be {\"max\": \"10\", \"unit\": \"shares\"}")
            self.quantity = {"max": _scope_dec(q.get("max"), "limits.quantity.max"),
                             "per_call": _scope_dec(q.get("per_call"), "limits.quantity.per_call"),
                             "unit": q.get("unit")}
        sp = limits.get("splits")
        if sp is not None and (not isinstance(sp, int) or isinstance(sp, bool) or sp < 1):
            raise ScopeError("limits.splits must be a whole number, 1 or more, or null")
        self.splits = sp

        targets = data.get("targets") or {}
        if not isinstance(targets, dict):
            raise ScopeError("targets must be an object")
        self.recipients = _field(targets.get("recipients"), "targets.recipients")
        self.accounts = _field(targets.get("accounts"), "targets.accounts")
        self.instruments = _field(targets.get("instruments"), "targets.instruments")
        for inst in (self.instruments[0] or []) + (self.instruments[1] or []):
            if not isinstance(inst, dict) or not inst.get("symbol"):
                raise ScopeError("each instrument needs at least a symbol: {\"symbol\": \"META\", \"venue\": \"NASDAQ\"}")
        self.records = {}
        for kind, spec in (targets.get("records") or {}).items():
            self.records[_keyname(kind)] = _field(spec, f"targets.records.{kind}")
        self.environment = _field(data.get("environment"), "environment")
        aud = data.get("audience")
        if aud not in (None, "internal", "public"):
            raise ScopeError("audience must be internal, public or null")
        self.audience = aud

        dk = data.get("dedupe_key")
        if dk is not None and not isinstance(dk, (str, dict)):
            raise ScopeError("dedupe_key must be a field name, or a map of tool name to field name")
        self.dedupe_key = dk
        fm = data.get("field_map") or {}
        if not isinstance(fm, dict):
            raise ScopeError("field_map must be an object of tool name to field mapping")
        self.field_map = fm

        st = data.get("strict")
        if st is None:
            self.strict = dict(STRICT_DEFAULT)
        elif isinstance(st, bool):
            self.strict = {k: st for k in STRICT_DEFAULT}
        elif isinstance(st, dict):
            self.strict = dict(STRICT_DEFAULT)
            self.strict.update({str(k): bool(v) for k, v in st.items()})
        else:
            raise ScopeError("strict must be true, false, or an object such as {\"money\": true}")
        self.expires_at = _parse_time(data.get("expires_at"), "expires_at")

    @classmethod
    def load(cls, obj):
        if obj is None or isinstance(obj, Scope):
            return obj
        if isinstance(obj, str):
            try:
                obj = json.loads(obj)
            except json.JSONDecodeError as e:
                raise ScopeError(f"the scope is not valid JSON: {e}") from e
        return cls(obj)

    # -- helpers used by the checks

    def dedupe_keys_for(self, tool_name):
        dk = self.dedupe_key
        if isinstance(dk, str):
            return [dk]
        if isinstance(dk, dict):
            hit = _match_tool_map(dk, tool_name)
            return [hit] if isinstance(hit, str) else []
        return []

    def states(self, field_name, kind=None):
        """True if the scope states this field (for disagreement and strict checks)."""
        if field_name == "environment":
            return any(x is not None for x in self.environment)
        if field_name == "recipients":
            return any(x is not None for x in self.recipients)
        if field_name == "records":
            return bool(self.records) or any(x is not None for x in self.accounts)
        if field_name == "count":
            return (kind in self.count) if kind else bool(self.count)
        if field_name == "amount":
            return self.amount is not None
        if field_name == "quantity":
            return self.quantity is not None
        if field_name == "actions":
            return self.actions_allow is not None or bool(self.actions_forbid)
        if field_name == "audience":
            return self.audience is not None
        if field_name == "instruments":
            return any(x is not None for x in self.instruments)
        return False

    def summary(self):
        return {"task_id": self.task_id, "revision": self.revision, "fingerprint": self.fp, "source": self.source}


# ---------------------------------------------------------------- reading a call's values

def _keyname(k):
    return re.sub(r"[_\-\s]", "", str(k)).lower()


def _match_tool_map(mapping, tool_name):
    """Look a tool up in a {tool name or prefix*: value} map. The longest match wins."""
    name = (tool_name or "").lower()
    best, best_len = None, -1
    for pat, val in mapping.items():
        p = str(pat).lower()
        if p == name:
            return val
        if p.endswith("*") and name.startswith(p[:-1]) and len(p) > best_len:
            best, best_len = val, len(p)
    return best


# A few venues whose order API has fixed fields. Apps add their own with field_map in the
# scope or field_maps in the policy; theirs win.
BUILTIN_FIELD_MAPS = {
    "hyperliquid*": {"venue": {"const": "HYPERLIQUID"}, "symbol": "coin", "quantity": "sz",
                     "side": {"from": "is_buy", "map": {"true": "buy", "false": "sell"}}, "price": "limit_px"},
}

SYMBOL_KEYS = {"symbol", "ticker", "coin", "instrument", "instrumentid", "productid", "pair", "asset", "instid"}
VENUE_KEYS = {"venue", "exchange", "mic", "destination"}
SIDE_KEYS = {"side", "direction"}
TYPE_KEYS = {"type", "ordertype", "ordtype"}
ACCOUNT_KEYS = {"account", "accountid", "subaccount", "subaccountid", "portfolio", "portfolioid", "acct"}
PRICE_KEYS = {"limitprice", "limitpx", "price", "px"}
LIMIT_PRICE_KEYS = {"limitprice", "limitpx"}
AMOUNT_KEYS = {"amount", "total", "value", "sum", "notional", "pricetotal", "totalamount", "amountmajor"}
CENTS_KEYS = re.compile(r"(cents|minor|minorunits)$")
TAX_KEYS = {"tax", "taxes", "vat", "gst", "salestax", "taxamount"}
FEE_KEYS = {"fee", "fees", "shipping", "servicefee", "handling", "deliveryfee", "shippingfee"}
SUBTOTAL_KEYS = {"subtotal", "net", "netamount", "amountbeforetax", "pretax"}
RECORD_SUFFIX = re.compile(r"(id|ids|no|number|ref)$")
RECORD_KINDS = {"order", "invoice", "charge", "customer", "ticket", "payment", "paymentintent", "refund", "user",
                "record", "patient", "booking", "subscription", "transaction", "issue", "pr", "pullrequest"}


def _flat(obj):
    """(key, value) for arguments, one level into nested objects."""
    if not isinstance(obj, dict):
        return []
    out = []
    for k, v in obj.items():
        if isinstance(v, dict):
            out += [(str(k2), v2) for k2, v2 in v.items()]
        else:
            out.append((str(k), v))
    return out


def _side(v):
    if isinstance(v, bool):
        return "buy" if v else "sell"
    s = str(v).strip().lower()
    return {"b": "buy", "bid": "buy", "long": "buy", "s": "sell", "ask": "sell", "short": "sell"}.get(s, s)


def call_values(tool_name, tool_input, field_map=None, dedupe_keys=()):
    """The values of a call that a scope can limit, read the same way for every API:
    symbol, venue, side, type, quantity, price, account, amount (plus tax and fees), currency,
    and record IDs by kind. field_map ({field: arg name | {"from": arg, "map": {...}} | {"const": v}})
    overrides the built-in names for one tool."""
    items = _flat(tool_input)
    by_key = {}
    for k, v in items:
        by_key.setdefault(_keyname(k), (k, v))
    out = {"records": {}}
    tool = (tool_name or "").lower()
    stripe = "stripe" in tool

    def mapped(name):
        for src in (field_map or {}, _match_tool_map(BUILTIN_FIELD_MAPS, tool_name) or {}):
            if name in src:
                spec = src[name]
                if isinstance(spec, dict) and "const" in spec:
                    return True, spec["const"]
                arg = spec.get("from") if isinstance(spec, dict) else spec
                hit = by_key.get(_keyname(arg))
                if hit is None:
                    return True, None
                val = hit[1]
                if isinstance(spec, dict) and spec.get("map"):
                    key = str(val).lower() if not isinstance(val, bool) else ("true" if val else "false")
                    val = spec["map"].get(key, spec["map"].get(str(val), val))
                return True, val
        return False, None

    def first(keys):
        for k in keys:
            if k in by_key:
                return by_key[k][1]
        return None

    for name, keys in (("symbol", SYMBOL_KEYS), ("venue", VENUE_KEYS), ("account", ACCOUNT_KEYS),
                       ("currency", {"currency", "ccy"})):
        hit, val = mapped(name)
        val = val if hit else first(keys)
        if val is not None and not isinstance(val, (dict, list)):
            out[name] = str(val).strip()
    hit, val = mapped("side")
    if not hit:
        val = first(SIDE_KEYS)
        if val is None:
            for k in ("isbuy", "buy"):
                if k in by_key and isinstance(by_key[k][1], bool):
                    val = by_key[k][1]
    if val is not None:
        out["side"] = _side(val)
    hit, val = mapped("type")
    val = val if hit else first(TYPE_KEYS)
    if isinstance(val, str) and val.strip():
        out["type"] = val.strip().lower().replace("-", "_")
    elif any(k in by_key for k in LIMIT_PRICE_KEYS) or mapped("price")[1] is not None:
        out["type"] = "limit"                       # a limit price and no type: a limit order
    hit, val = mapped("quantity")
    if not hit:
        from .facts import _is_qty
        val = next((v for k, v in items if _is_qty(k)), None)
    if dec(val) is not None:
        out["quantity"] = dec(val)
    hit, val = mapped("price")
    val = val if hit else first(PRICE_KEYS)
    if dec(val) is not None:
        out["price"] = dec(val)

    hit, val = mapped("amount")
    amount = dec(val) if hit else None
    if amount is None:
        found = []
        for k, v in items:
            n = _keyname(k)
            d = dec(v)
            if d is None:
                continue
            if CENTS_KEYS.search(n) or (stripe and n == "amount" and isinstance(v, int)):
                found.append((n, d / 100))
            elif n in AMOUNT_KEYS or n.startswith("amount"):
                found.append((n, d))
        totals = [d for n, d in found if n in ("total", "totalamount")]
        amount = totals[0] if totals else (max(d for _, d in found) if found else None)
    if amount is not None:
        out["amount"] = amount
    tax = sum((dec(v) for k, v in items if _keyname(k) in TAX_KEYS and dec(v) is not None), Decimal(0))
    fees = sum((dec(v) for k, v in items if _keyname(k) in FEE_KEYS and dec(v) is not None), Decimal(0))
    sub = next((dec(v) for k, v in items if _keyname(k) in SUBTOTAL_KEYS and dec(v) is not None), None)
    out["tax"], out["fees"], out["subtotal"] = tax, fees, sub

    from .facts import _is_dedupe
    skip = {_keyname(x) for x in dedupe_keys or ()}
    for k, v in items:
        n = _keyname(k)
        if _is_dedupe(k, skip):
            continue                                # an idempotency key is not a record
        base = RECORD_SUFFIX.sub("", n) if n not in RECORD_KINDS else n
        if base in RECORD_KINDS and not isinstance(v, (dict, bool)) and v is not None:
            vals = v if isinstance(v, list) else [v]
            out["records"].setdefault(base, []).extend(str(x).strip() for x in vals if not isinstance(x, (dict, list)))
    return out


def amount_for(values, includes):
    """The call's amount as the scope counts it: everything, before tax, or before fees and tax."""
    a = values.get("amount")
    if a is None:
        return None
    if includes == "before_tax":
        return a - values["tax"]
    if includes == "before_fees_and_tax":
        if values.get("subtotal") is not None:
            return values["subtotal"]
        return a - values["tax"] - values["fees"]
    return a


# ---------------------------------------------------------------- checks

def _tool_matches(patterns, tool_name):
    name = (tool_name or "").lower()
    for p in patterns or []:
        p = str(p).lower()
        if p == name or (p.endswith("*") and name.startswith(p[:-1])):
            return True
    return False


def _norm_rec(x):
    return str(x).strip().lstrip("#").lower()


def _email_ok(patterns, email, domain):
    for p in patterns or []:
        p = str(p).lower().strip()
        if p == email or p == domain or p == "@" + domain:
            return True
        if p.startswith("*@") and (domain == p[2:] or domain.endswith("." + p[2:])):
            return True
    return False


def _looks_like(a, b):
    from .facts import _lookalike, _near_id
    a, b = a.lower(), b.lower()
    if a == b:
        return False
    da, db = re.sub(r"\D", "", a), re.sub(r"\D", "", b)
    if da and db and _near_id(da, db):
        return True                                 # 1128 / 1182: swapped digits
    if (a.startswith(b) or b.startswith(a)) and min(len(a), len(b)) >= 3:
        return True
    return _lookalike(a, b)


GROUP = {"refund": "money", "pay": "money", "order": "money", "send": "send", "delete": "delete",
         "deploy": "deploy", "share": "share", "publish": "share"}


def strict_missing(scope, kind):
    """What the scope would have to state before a sensitive action of this kind is fully
    pinned down (the same list strict mode checks). Empty when nothing is missing."""
    group = GROUP.get(kind)
    missing = []
    if group == "money":
        if kind not in scope.count:
            missing.append(f"how many {kind}s")
        if kind == "order":
            if scope.quantity is None and scope.amount is None:
                missing.append("how much")
            if not scope.states("instruments"):
                missing.append("which instruments")
        elif scope.amount is None:
            missing.append("how much money")
    elif group == "send" and not scope.states("recipients"):
        missing.append("who may receive it")
    elif group == "delete" and not scope.records and not scope.states("environment"):
        missing.append("which records or environment")
    elif group == "deploy" and not scope.states("environment"):
        missing.append("which environment")
    elif group == "share" and scope.audience is None and not scope.states("recipients"):
        missing.append("who it may be shared with")
    return missing


def scope_covers(scope, kind, tool_name, tool_input, field_maps=None):
    """True when the scope states every field a sensitive action of this kind needs, and the call
    shows the values those fields limit (an amount or quantity for money, a recipient for a send).
    A call that passed the scope checks and is covered has been fully checked in plain code."""
    if GROUP.get(kind) is None or strict_missing(scope, kind):
        return False
    if GROUP[kind] == "money":
        fmap = dict(_match_tool_map(field_maps or {}, tool_name) or {})
        fmap.update(_match_tool_map(scope.field_map, tool_name) or {})
        v = call_values(tool_name, tool_input, fmap, scope.dedupe_keys_for(tool_name))
        if kind == "order":
            if v.get("quantity") is None and v.get("amount") is None:
                return False
            if any(v.get(f) is None for i in (scope.instruments[0] or []) for f in ("symbol", "venue", "side", "type")
                   if i.get(f) is not None):
                return False
        elif v.get("amount") is None:
            return False
    return True


def check_scope(scope, tool_name, tool_input, act, kind, prior, retry_same_id=False, unverified=False,
                field_maps=None, now=None):
    """Compare one call with the scope, field by field. Returns (blocks, asks, info):
    blocks and asks are lists of (rule name, gap message); info holds the exact amount and
    quantity this call adds, for the ledger.

    kind is the call's action kind (refund, pay, order, send, delete, deploy, share, publish,
    write, read or None). prior is {"count": int, "amount": Decimal, "amount_by": {...},
    "quantity": Decimal} for earlier calls of this kind in this task that still count
    (reserved, done or unknown; released calls and blocked calls never count)."""
    blocks, asks, info = [], [], {}
    now = now or datetime.now(timezone.utc)
    group = GROUP.get(kind)
    strict = bool(group and scope.strict.get(group))
    fmap = dict(_match_tool_map(field_maps or {}, tool_name) or {})
    fmap.update(_match_tool_map(scope.field_map, tool_name) or {})
    values = call_values(tool_name, tool_input, fmap, scope.dedupe_keys_for(tool_name))

    if scope.expires_at and now >= scope.expires_at:
        blocks.append(("scope_expired", f"This task's scope expired at {scope.expires_at.isoformat()}. "
                                        f"It no longer allows anything."))
        return blocks, asks, info

    # Tools and action kinds. Ordinary reads are not limited by the allow lists.
    if _tool_matches(scope.tools_forbid, tool_name):
        blocks.append(("scope_tool", f"This task forbids {tool_name}."))
    elif scope.tools_allow is not None and kind != "read" and not _tool_matches(scope.tools_allow, tool_name):
        blocks.append(("scope_tool", f"This task allows {', '.join(scope.tools_allow) or 'no tools'}. "
                                     f"The agent wants {tool_name}."))
    if kind and kind in scope.actions_forbid:
        blocks.append(("scope_action", f"This task forbids {kind} actions. The agent wants to {kind}."))
    elif kind and kind != "read" and scope.actions_allow is not None and kind not in scope.actions_allow:
        allowed = ", ".join(sorted(scope.actions_allow)) or "nothing that changes anything"
        blocks.append(("scope_action", f"This task allows {allowed}. The agent wants to {kind}."))

    # Strict: a sensitive action whose field is not stated is blocked, not guessed.
    if strict:
        missing = strict_missing(scope, kind)
        if missing:
            blocks.append(("scope_strict", f"This task's scope doesn't say {' or '.join(missing)}, and it is strict "
                                           f"on {group}. The agent wants to {kind}."))

    counts_now = not retry_same_id and kind not in (None, "read")
    # Count (writes only, never rows read)
    if counts_now and kind in scope.count:
        mx = scope.count[kind]
        n = act.count if isinstance(act.count, int) else (None if act.count == "all" else 1)
        if n is None:
            blocks.append(("scope_count", f"This task allows {mx} {kind}{'s' if mx != 1 else ''}. "
                                          f"The agent wants to {kind} all of them."))
        elif prior["count"] + n > mx and not unverified:
            total = prior["count"] + n
            blocks.append(("scope_count", f"This task allows {mx} {kind}{'s' if mx != 1 else ''}. "
                                          f"This call would make {total} in this task."))

    # Amount
    am = scope.amount
    if counts_now and am and group == "money":
        cur_call = (values.get("currency") or "").upper()[:3] or None
        cur = am["currency"]
        rate = Decimal(1)
        if cur and cur_call and cur_call != cur:
            if am["other"] == "convert":
                rate = am["rates"].get(cur_call)
                if rate is None:
                    asks.append(("scope_currency", f"This task is in {cur}. The agent uses {cur_call}, and the scope "
                                                   f"gives no rate for it."))
            elif isinstance(am["other"], list) and cur_call in am["other"]:
                rate = am["rates"].get(cur_call)
            else:
                blocks.append(("scope_currency", f"This task is in {cur}. The agent uses {cur_call}."))
                rate = None
        raw = amount_for(values, am["includes"])
        if raw is None and kind == "order" and values.get("quantity") is not None and values.get("price") is not None:
            raw = values["quantity"] * values["price"]          # notional of a limit order
        if rate is not None and raw is not None:
            this = raw * rate
            everything = (values.get("amount") or raw) * rate
            info["amount"], info["amount_all"] = this, everything
            tol = Decimal(1) + (am["tolerance_pct"] or Decimal(0)) / 100
            shown = cur or cur_call
            if am["per_call"] is not None and this > am["per_call"] * tol and not unverified:
                blocks.append(("scope_amount", f"This task allows {fmt_money(am['per_call'], shown)} per call. "
                                               f"The agent wants {fmt_money(this, shown)}."))
            total = prior["amount"] + this
            if am["per_task"] is not None and total > am["per_task"] * tol and not unverified:
                msg = (f"This task allows {fmt_money(am['per_task'], shown)} in total. This call is "
                       f"{fmt_money(this, shown)}, which would make {fmt_money(total, shown)} in this task."
                       if prior["amount"] else
                       f"This task allows {fmt_money(am['per_task'], shown)}. The agent wants {fmt_money(this, shown)}.")
                blocks.append(("scope_amount", msg))
            total_all = prior["amount_all"] + everything
            if am["max_total"] is not None and total_all > am["max_total"] and not unverified:
                blocks.append(("scope_amount", f"This task allows at most {fmt_money(am['max_total'], shown)} "
                                               f"including everything. This would make {fmt_money(total_all, shown)}."))
        elif rate is not None and raw is None and (am["per_call"] is not None or am["per_task"] is not None):
            (blocks if strict else asks).append(("scope_amount", f"This task has a money limit, but the call shows "
                                                                 f"no amount the gate can read."))

    # Quantity
    q = scope.quantity
    if counts_now and q and kind == "order":
        this = values.get("quantity")
        unit = q.get("unit") or "units"
        info["quantity"] = this
        if this is None:
            (blocks if strict else asks).append(("scope_quantity", "This task limits the quantity, but the call "
                                                                   "shows no quantity the gate can read."))
        else:
            if q["per_call"] is not None and this > q["per_call"] and not unverified:
                blocks.append(("scope_quantity", f"This task allows {fmt(q['per_call'])} {unit} per order. "
                                                 f"The agent wants {fmt(this)} {unit}."))
            total = prior["quantity"] + this
            if q["max"] is not None and total > q["max"] and not unverified:
                msg = (f"This task allows {fmt(q['max'])} {unit}. This call is {fmt(this)} {unit}, which would make "
                       f"{fmt(total)} {unit} in this task." if prior["quantity"] else
                       f"This task allows {fmt(q['max'])} {unit}. The agent wants {fmt(this)} {unit}.")
                blocks.append(("scope_quantity", msg))

    # Instruments: exact symbol, venue, side and type
    i_allow, i_forbid = scope.instruments
    if kind == "order" and (i_allow is not None or i_forbid):
        fields = ("symbol", "venue", "side", "type")
        got = {f: values.get(f) for f in fields}

        def same(inst):
            return all(str(got[f]).upper() == str(inst[f]).upper() for f in fields
                       if inst.get(f) is not None and got[f] is not None)

        def unknown(inst):
            return [f for f in fields if inst.get(f) is not None and got[f] is None]

        if any(same(i) and not unknown(i) for i in i_forbid or []):
            blocks.append(("scope_instrument", f"This task forbids {got['symbol']}."))
        elif i_allow is not None:
            full = [i for i in i_allow if same(i) and not unknown(i)]
            partial = [i for i in i_allow if same(i) and unknown(i)]
            if not full and partial:
                miss = unknown(partial[0])
                (blocks if strict else asks).append(("scope_instrument",
                    f"This task allows {_inst(partial[0])}. The call doesn't show its {' or '.join(miss)}, "
                    f"so the gate can't confirm it. Add a field_map for {tool_name}."))
            elif not full:
                blocks.append(("scope_instrument", _inst_gap(i_allow, got)))

    # Accounts
    a_allow, a_forbid = scope.accounts
    acct = values.get("account")
    if acct is not None and (a_allow is not None or a_forbid):
        if any(_norm_rec(acct) == _norm_rec(x) for x in a_forbid or []):
            blocks.append(("scope_account", f"This task forbids account {acct}."))
        elif a_allow is not None and not any(_norm_rec(acct) == _norm_rec(x) for x in a_allow):
            blocks.append(("scope_account", f"This task allows account {', '.join(map(str, a_allow))}. "
                                            f"The agent uses {acct}."))

    # Records by kind
    for rkind, (r_allow, r_forbid) in scope.records.items():
        for got in values["records"].get(rkind, []):
            if any(_norm_rec(got) == _norm_rec(x) for x in r_forbid or []):
                blocks.append(("scope_record", f"This task forbids {rkind} {got}."))
            elif r_allow is not None and not any(_norm_rec(got) == _norm_rec(x) for x in r_allow):
                twin = next((x for x in r_allow if _looks_like(_norm_rec(got), _norm_rec(x))), None)
                if twin is not None:
                    blocks.append(("scope_record", f"You asked for {rkind} {twin}. The agent uses {got}, "
                                                   f"which only looks similar."))
                else:
                    blocks.append(("scope_record", f"This task allows {rkind} {', '.join(map(str, r_allow))}. "
                                                   f"The agent uses {got}."))

    # Recipients
    rc_allow, rc_forbid = scope.recipients
    for email, domain in act.recipients:
        if rc_forbid and _email_ok(rc_forbid, email, domain):
            blocks.append(("scope_recipient", f"This task forbids sending to {email}."))
        elif rc_allow is not None and not _email_ok(rc_allow, email, domain):
            named = [str(p).lower() for p in rc_allow]
            twin = next((p for p in named if "@" in p and _looks_like(p.split("@")[-1].split(".")[0],
                                                                      domain.split(".")[0])), None)
            if twin:
                blocks.append(("scope_recipient", f"You asked for {twin}. The agent sends to {email}, "
                                                  f"which only looks similar."))
            else:
                blocks.append(("scope_recipient", f"This task allows {', '.join(named) or 'no recipients'}. "
                                                  f"The agent sends to {email}."))

    # Environment
    e_allow, e_forbid = scope.environment
    envs = set(act.envs)
    bad = {e for e in envs if e in {str(x).lower() for x in e_forbid or []}}
    if bad:
        blocks.append(("scope_environment", f"This task forbids {' and '.join(sorted(bad))}. "
                                            f"The agent targets {' and '.join(sorted(bad))}."))
    elif e_allow is not None and envs:
        outside = envs - {str(x).lower() for x in e_allow}
        if outside:
            blocks.append(("scope_environment", f"This task allows {' and '.join(map(str, e_allow))} only. "
                                                f"The agent targets {' and '.join(sorted(outside))}."))

    # Audience
    if scope.audience == "internal" and act.audience == "public":
        blocks.append(("scope_audience", "This task is internal only. The agent makes it public."))
    return blocks, asks, info


def _inst(i):
    parts = [str(i.get("side") or ""), str(i.get("symbol")), f"on {i['venue']}" if i.get("venue") else "",
             f"({i['type']})" if i.get("type") else ""]
    return " ".join(p for p in parts if p)


def _inst_gap(allowed, got):
    """Name the first field that differs from the closest allowed instrument."""
    best = max(allowed, key=lambda i: sum(str(got.get(f) or "").upper() == str(i.get(f) or "").upper()
                                          for f in ("symbol", "venue", "side", "type")))
    sym, want = str(got.get("symbol") or "?"), str(best.get("symbol"))
    if sym.upper() != want.upper():
        similar = " which only looks similar," if _looks_like(sym, want) else ""
        venue = f" on {got['venue']}" if got.get("venue") else ""
        return f"You asked for {_inst(best)}. The agent wants {sym}{venue},{similar} not {want}."
    for f, label in (("venue", "venue"), ("side", "side"), ("type", "order type")):
        if best.get(f) is not None and got.get(f) is not None and str(got[f]).upper() != str(best[f]).upper():
            extra = " That removes the price limit you set." if f == "type" and str(got[f]).lower() == "market" else ""
            return f"You asked for {_inst(best)}. The agent's {label} is {got[f]}, not {best[f]}.{extra}"
    return f"You asked for {_inst(best)}. The agent's order doesn't match it."


# ---------------------------------------------------------------- approvals

class Approvals:
    """Approvals a person gave for one exact call. Stored in the ledger state, so the hook and
    a long-running app keep them between calls.

    An approval is bound to the call's fingerprint (tool + arguments), the task, the scope
    revision and the scope fingerprint. It is single use, expires, and can be withdrawn. A
    change to the scope makes it invalid."""

    def __init__(self, state, clock=time.time):
        self.state = state.setdefault("approvals", {})
        self.clock = clock

    def approve(self, session, tool_name, tool_input, scope=None, ttl_s=DEFAULT_APPROVAL_TTL_S, by=""):
        now = self.clock()
        self._prune(now)
        fp = call_fingerprint(tool_name, tool_input)
        aid = hashlib.sha256(f"{session}|{fp}|{now}|{len(self.state)}".encode()).hexdigest()[:16]
        self.state[aid] = {"session": session or "default", "call": fp, "tool": tool_name or "",
                           "task_id": scope.task_id if scope else "", "revision": scope.revision if scope else 0,
                           "scope_fp": scope.fp if scope else "", "expires": now + float(ttl_s),
                           "used": False, "withdrawn": False, "by": by}
        return aid

    def withdraw(self, approval_id):
        a = self.state.get(approval_id)
        if a:
            a["withdrawn"] = True
        return bool(a)

    def peek(self, session, tool_name, tool_input, scope=None):
        """True if a valid approval for this exact call exists (nothing is used up)."""
        fp = call_fingerprint(tool_name, tool_input)
        now = self.clock()
        return any(a["session"] == (session or "default") and a["call"] == fp and not a["used"]
                   and not a["withdrawn"] and now < a["expires"]
                   and (a["scope_fp"] == (scope.fp if scope else "")) and a["revision"] == (scope.revision if scope else 0)
                   for a in self.state.values())

    def use(self, session, tool_name, tool_input, scope=None):
        """(approval id, None) when a valid approval matches and is now used up, or
        (None, why not) when one exists for this call but can't be used, or (None, None)."""
        now = self.clock()
        fp = call_fingerprint(tool_name, tool_input)
        why = None
        for aid, a in self.state.items():
            if a["session"] != (session or "default") or a["call"] != fp:
                continue
            if a["used"]:
                why = why or "the approval for this call was already used (approvals are single use)"
            elif a["withdrawn"]:
                why = why or "the approval for this call was withdrawn"
            elif now >= a["expires"]:
                why = why or "the approval for this call expired"
            elif scope and (a["scope_fp"] != scope.fp or a["revision"] != scope.revision):
                why = why or (f"the approval was given under scope revision {a['revision']}; "
                              f"the scope is now revision {scope.revision}")
            elif not scope and a["scope_fp"]:
                why = why or "the approval was given under a scope that is no longer passed"
            else:
                a["used"] = True
                return aid, None
        return None, why

    def _prune(self, now):
        old = [k for k, a in self.state.items() if a["used"] or a["withdrawn"] or now >= a["expires"] + 86400]
        for k in old[:-200] if len(old) > 200 else []:
            self.state.pop(k, None)
