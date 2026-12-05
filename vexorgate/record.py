"""Decision records: one exportable record per check, for audit logs and authorization layers.

A record says what VexorGate decided, about which call, under which scope revision, and when.
It holds integers, strings, booleans, lists and objects only (no floats), and is canonicalized
with RFC 8785 (JCS). Its record_hash is the SHA-256 of that canonical form without the
record_hash field. The record is not signed: signing is the authorization layer's job.

Stability: within one record_version nothing changes (fields, canonical form, hash). Any change
gets a new record_version and schema file; across 0.x versions fields are only added, never
renamed, removed or given a new meaning. The schema is in docs/schemas/decision-record-0.1.json.

An authorization layer binds scope.fingerprint (the state the decision was made against) and
computes its own hash of the full action as executed. call.fingerprint is an audit link only:
it leaves out volatile fields such as timestamps, so it can't stand in for an intent hash.
"""
import hashlib
import re
from datetime import datetime, timezone

from . import __version__
from .scope import call_fingerprint, canonical_strict

RECORD_VERSION = "0.1"
DECISIONS = ("allow", "ask", "block", "error")
FIELDS = ("record_version", "vexorgate", "decision", "reasons", "gap", "notes", "scope", "call",
          "approval", "checked_at", "record_hash")

SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "https://github.com/nareshgcv/VexorGate/blob/main/docs/schemas/decision-record-0.1.json",
    "title": "VexorGate decision record 0.1",
    "type": "object",
    "required": list(FIELDS),
    "additionalProperties": False,
    "properties": {
        "record_version": {"const": RECORD_VERSION},
        "vexorgate": {"type": "string", "description": "VexorGate version that made the decision"},
        "decision": {"enum": list(DECISIONS)},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "gap": {"type": "string", "description": "the plain-language gap shown to a person, or empty"},
        "notes": {"type": "array", "items": {"type": "string"},
                  "description": "scope vs wording disagreements, model notes, approval notes"},
        "scope": {
            "description": "the scope the decision was made against, or null when none was passed",
            "oneOf": [
                {"type": "null"},
                {"type": "object", "required": ["task_id", "revision", "fingerprint"], "additionalProperties": False,
                 "properties": {"task_id": {"type": "string"},
                                "revision": {"type": "integer", "minimum": 1},
                                "fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$"}}},
            ],
        },
        "call": {
            "type": "object", "required": ["tool", "fingerprint", "dedupe_id"], "additionalProperties": False,
            "properties": {
                "tool": {"type": "string"},
                "fingerprint": {"type": "string", "pattern": "^[0-9a-f]{64}$",
                                "description": "audit link only: excludes volatile fields, not an intent hash"},
                "dedupe_id": {"type": ["string", "null"],
                              "description": "the call's idempotency or client order ID, if it has one"},
            },
        },
        "approval": {
            "description": "the approval this decision used, or null",
            "oneOf": [
                {"type": "null"},
                {"type": "object", "required": ["id", "expires_at"], "additionalProperties": False,
                 "properties": {"id": {"type": "string"}, "expires_at": {"type": "string", "format": "date-time"}}},
            ],
        },
        "checked_at": {"type": "string", "format": "date-time",
                       "description": "UTC, seconds precision, e.g. 2026-12-05T13:50:00Z"},
        "record_hash": {"type": "string", "pattern": "^[0-9a-f]{64}$",
                        "description": "SHA-256 of the RFC 8785 form of the record without this field"},
    },
}

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def utc(ts):
    """Epoch seconds as a UTC timestamp with seconds precision."""
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def record_hash(record):
    body = {k: v for k, v in record.items() if k != "record_hash"}
    return hashlib.sha256(canonical_strict(body).encode("utf-8")).hexdigest()


def build_record(decision, reasons, gap, notes, tool_name, tool_input, dedupe_id=None, scope=None,
                 approval=None, checked_at=None):
    """A decision record for one check. scope is a Scope or None; approval is (id, expires epoch)
    or None; checked_at is epoch seconds."""
    rec = {
        "record_version": RECORD_VERSION,
        "vexorgate": __version__,
        "decision": str(decision),
        "reasons": [str(r) for r in reasons or []],
        "gap": str(gap or ""),
        "notes": [str(n) for n in notes or []],
        "scope": ({"task_id": scope.task_id, "revision": int(scope.revision), "fingerprint": scope.fp}
                  if scope is not None else None),
        "call": {"tool": str(tool_name or ""), "fingerprint": call_fingerprint(tool_name, tool_input),
                 "dedupe_id": None if dedupe_id is None else str(dedupe_id)},
        "approval": {"id": str(approval[0]), "expires_at": utc(approval[1])} if approval else None,
        "checked_at": utc(checked_at if checked_at is not None else datetime.now(timezone.utc).timestamp()),
    }
    rec["record_hash"] = record_hash(rec)
    return rec


def validate_record(record):
    """Problems with a record, as a list of strings (empty when it matches schema 0.1 and its
    hash is right). Needs no extra packages."""
    errs = []
    if not isinstance(record, dict):
        return ["a record must be an object"]
    missing = [f for f in FIELDS if f not in record]
    extra = [f for f in record if f not in FIELDS]
    errs += [f"missing field: {f}" for f in missing] + [f"unknown field: {f}" for f in extra]
    if missing:
        return errs
    if record["record_version"] != RECORD_VERSION:
        errs.append(f"record_version must be {RECORD_VERSION}")
    if record["decision"] not in DECISIONS:
        errs.append("decision must be allow, ask, block or error")
    for f in ("reasons", "notes"):
        if not isinstance(record[f], list) or not all(isinstance(x, str) for x in record[f]):
            errs.append(f"{f} must be a list of strings")
    for f in ("vexorgate", "gap"):
        if not isinstance(record[f], str):
            errs.append(f"{f} must be a string")
    sc = record["scope"]
    if sc is not None:
        if not isinstance(sc, dict) or set(sc) != {"task_id", "revision", "fingerprint"}:
            errs.append("scope must be null or {task_id, revision, fingerprint}")
        elif not (isinstance(sc["task_id"], str) and isinstance(sc["revision"], int) and sc["revision"] >= 1
                  and isinstance(sc["fingerprint"], str) and _HEX64.match(sc["fingerprint"])):
            errs.append("scope has a wrong type")
    call = record["call"]
    if not isinstance(call, dict) or set(call) != {"tool", "fingerprint", "dedupe_id"}:
        errs.append("call must be {tool, fingerprint, dedupe_id}")
    elif not (isinstance(call["tool"], str) and isinstance(call["fingerprint"], str)
              and _HEX64.match(call["fingerprint"]) and (call["dedupe_id"] is None or isinstance(call["dedupe_id"], str))):
        errs.append("call has a wrong type")
    ap = record["approval"]
    if ap is not None and not (isinstance(ap, dict) and set(ap) == {"id", "expires_at"}
                               and isinstance(ap["id"], str) and _TIME.match(str(ap["expires_at"]))):
        errs.append("approval must be null or {id, expires_at}")
    if not (isinstance(record["checked_at"], str) and _TIME.match(record["checked_at"])):
        errs.append("checked_at must be a UTC time like 2026-12-05T13:50:00Z")
    if not errs:
        try:
            if record_hash(record) != record["record_hash"]:
                errs.append("record_hash does not match the record")
        except ValueError as e:
            errs.append(f"can't canonicalize the record: {e}")
    return errs
