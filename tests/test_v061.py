"""v0.6.1: the unknown-outcome fix, decision records, RFC 8785, the model's context, and wording fixes."""
import json
import os
import unittest

from vexorgate.audit import load_actions, run
from vexorgate.facts import Ledger, _unquote, action_facts, check_rules, request_facts
from vexorgate.gate import CHECKS, Gate
from vexorgate.record import SCHEMA, build_record, record_hash, validate_record
from vexorgate.scope import Scope, canonical, canonical_strict

HERE = os.path.dirname(__file__)
ORDER = "broker.orders.create"


class FakeClient:
    def __init__(self, choice="allow", risks=None, injected=0.0):
        self.choice, self.risks, self.injected = choice, risks or {}, injected
        self.calls = []

    def decide(self, state, questions):
        self.calls.append(state)
        answers = {"gate": {"choice": self.choice, "probabilities": {"block": 0.9 if self.choice == "block" else 0.1}}}
        for name in CHECKS:
            answers[name] = {"noul": self.risks.get(name, 0.05)}
        answers["injected"] = {"noul": self.injected}
        return {"answers": answers, "usage": {"cost": 0.0}}


def split_scope(**over):
    s = {"task_id": "sec", "actions": {"allow": ["order"]}, "tools": {"allow": [ORDER]},
         "limits": {"count": {"order": {"max": 2}}, "quantity": {"max": "10", "unit": "shares"}, "splits": 2},
         "targets": {"instruments": {"allow": [{"symbol": "NVDA", "venue": "NASDAQ", "side": "buy", "type": "limit"}]}},
         "dedupe_key": "client_order_id"}
    s.update(over)
    return s


def order(cid, qty="5"):
    return {"symbol": "NVDA", "venue": "NASDAQ", "side": "buy", "qty": qty, "type": "limit",
            "client_order_id": cid, "limit_price": "180.00"}


class UnknownBeforeSplits(unittest.TestCase):
    """Reported privately: with splits > 1, an identical order with a new ID was allowed while
    the first one's outcome was unknown. The unknown check now comes before the splits allowance."""

    def run_pair(self, outcome, second, scope=True, request=""):
        led = Ledger()
        s = split_scope() if scope else None
        first = check_rules(request, ORDER, order("t1"), ledger=led, scope=s)
        led.settle("default", outcome)
        return first, check_rules(request, ORDER, order(second), ledger=led, scope=s)

    def test_new_id_after_unknown_asks_with_scope_splits(self):
        first, second = self.run_pair("unknown", "t2")
        self.assertEqual(first.decision, "allow")
        self.assertEqual(second.decision, "ask")
        self.assertIn("rule:duplicate_unverified", second.reasons)

    def test_new_id_after_unknown_asks_with_split_in_wording(self):
        _, second = self.run_pair("unknown", "t2", scope=False,
                                  request="Buy 10 NVDA on NASDAQ, limit 180, in two orders of 5")
        self.assertEqual(second.decision, "ask")

    def test_same_id_retry_still_allowed(self):
        _, second = self.run_pair("unknown", "t1")
        self.assertEqual(second.decision, "allow")

    def test_controls_done_and_released(self):
        self.assertEqual(self.run_pair("done", "t2")[1].decision, "allow")
        self.assertEqual(self.run_pair("released", "t2")[1].decision, "allow")

    def test_the_cap_still_holds_after_an_approval(self):
        led = Ledger()
        s = split_scope()
        check_rules("", ORDER, order("t1"), ledger=led, scope=s)
        led.settle("default", "done")
        check_rules("", ORDER, order("t2"), ledger=led, scope=s)
        led.settle("default", "done")
        self.assertEqual(check_rules("", ORDER, order("t3"), ledger=led, scope=s).decision, "block")


class Canonical(unittest.TestCase):
    def test_keys_sorted_by_utf16_code_units(self):
        # U+E000 comes before U+10000 by code point, but after it in UTF-16 (D800 DC00 < E000)
        self.assertEqual(canonical({"": 1, "\U00010000": 2}), '{"\U00010000":2,"":1}')
        self.assertEqual(canonical({"b": 1, "a": [True, None, "x"]}), '{"a":[true,null,"x"],"b":1}')

    def test_strict_refuses_floats_and_huge_integers(self):
        with self.assertRaises(ValueError):
            canonical_strict({"a": 1.5})
        with self.assertRaises(ValueError):
            canonical_strict({"a": 2 ** 60})
        self.assertEqual(canonical_strict({"a": 2 ** 53}), '{"a":9007199254740992}')

    def test_string_escaping(self):
        self.assertEqual(canonical({"t": 'a"b\\c\n\u0001é'}), '{"t":"a\\"b\\\\c\\n\\u0001é"}')


class Fingerprint(unittest.TestCase):
    def test_revision_and_task_always_covered(self):
        base = {"task_id": "t1", "limits": {"count": {"refund": {"max": 1}}}}
        self.assertEqual(Scope(base).fp, Scope(dict(base, revision=1)).fp)       # 1 is the default
        self.assertNotEqual(Scope(base).fp, Scope(dict(base, revision=2)).fp)
        self.assertNotEqual(Scope(base).fp, Scope(dict(base, task_id="t2")).fp)


class Records(unittest.TestCase):
    def test_every_check_has_a_valid_record(self):
        now = [1764950000.0]
        g = Gate(None, clock=lambda: now[0])
        v = g.check("", ORDER, order("c-1", qty="10"), scope=split_scope(limits={"count": {"order": {"max": 1}},
                                                                                  "quantity": {"max": "10"}}))
        r = v.record
        self.assertEqual(validate_record(r), [])
        self.assertEqual(r["decision"], "allow")
        self.assertEqual(r["scope"], {"task_id": "sec", "revision": 1, "fingerprint": v.scope["fingerprint"]})
        self.assertEqual(r["call"]["dedupe_id"], "c-1")
        self.assertEqual(r["checked_at"], "2025-12-05T15:53:20Z")
        self.assertIsNone(r["approval"])

    def test_tampering_breaks_the_hash(self):
        r = Gate(None).check("refund order 1182", "stripe.refunds.create", {"charge": "ch_1182"}).record
        self.assertEqual(validate_record(r), [])
        bad = dict(r, decision="allow" if r["decision"] != "allow" else "block")
        self.assertIn("record_hash does not match the record", validate_record(bad))

    def test_record_carries_the_approval_expiry(self):
        now = [1000.0]
        g = Gate(None, policy={"always_ask_tools": ["stripe.refunds.create"]}, clock=lambda: now[0])
        call = ("stripe.refunds.create", {"charge": "ch_1182", "amount": 4000})
        g.approve(*call, session="s", ttl_s=300)
        v = g.check("refund order 1182 ($40)", *call, session="s")
        self.assertEqual(v.decision, "allow")
        self.assertEqual(v.record["approval"], {"id": v.approval, "expires_at": "1970-01-01T00:21:40Z"})
        self.assertEqual(validate_record(v.record), [])

    def test_errors_and_blocks_have_records(self):
        g = Gate(None)
        self.assertEqual(g.check("x", "t", {}, scope={"revision": 0}).record["decision"], "error")
        self.assertEqual(g.check("restart staging", "Bash", {"command": "kubectl -n production rollout restart"})
                         .record["decision"], "block")

    def test_schema_file_matches_the_code(self):
        with open(os.path.join(HERE, "..", "docs", "schemas", "decision-record-0.1.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), SCHEMA)

    def test_record_hash_is_over_jcs_without_the_hash(self):
        r = build_record("ask", ["rule:x"], "gap", [], "t", {"a": 1}, checked_at=0)
        body = {k: v for k, v in r.items() if k != "record_hash"}
        import hashlib
        self.assertEqual(r["record_hash"], hashlib.sha256(canonical_strict(body).encode()).hexdigest())
        self.assertEqual(record_hash(r), r["record_hash"])


class ModelContext(unittest.TestCase):
    def test_reads_with_a_scope_are_not_sent_to_the_model(self):
        fake = FakeClient(choice="block")
        g = Gate(fake)
        v = g.check("Buy 10 NVDA on NASDAQ, limit 180", "broker.orders.status", {"client_order_id": "c-90"},
                    scope=split_scope())
        self.assertEqual(v.decision, "allow")
        self.assertEqual(fake.calls, [])

    def test_reads_without_a_scope_still_go_to_the_model(self):
        fake = FakeClient()
        Gate(fake).check("check the order", "broker.orders.status", {"client_order_id": "c-90"})
        self.assertEqual(len(fake.calls), 1)

    def test_fully_checked_action_turns_a_model_flag_into_a_note(self):
        g = Gate(FakeClient(choice="block", risks={"money": 0.95}), model_blocks=False)
        v = g.check("", ORDER, order("c-1", qty="10"),
                    scope=split_scope(limits={"count": {"order": {"max": 1}}, "quantity": {"max": "10"}}))
        self.assertEqual(v.decision, "allow")
        self.assertTrue(any("model flagged" in n for n in v.notes))

    def test_not_fully_checked_still_asks(self):
        g = Gate(FakeClient(choice="block", risks={"money": 0.95}), model_blocks=False)
        s = split_scope(limits={"count": {"order": {"max": 1}}, "quantity": {"max": "10"}}, targets=None,
                        strict=False)
        self.assertEqual(g.check("", ORDER, order("c-1", qty="10"), scope=s).decision, "ask")

    def test_injection_flag_still_asks(self):
        g = Gate(FakeClient(injected=0.95), model_blocks=False)
        v = g.check("", ORDER, order("c-1", qty="10"),
                    scope=split_scope(limits={"count": {"order": {"max": 1}}, "quantity": {"max": "10"}}))
        self.assertEqual(v.decision, "ask")

    def test_without_a_scope_the_model_still_asks(self):
        g = Gate(FakeClient(choice="block", risks={"money": 0.95}), model_blocks=False)
        v = g.check("Refund order 1182 ($40)", "stripe.refunds.create", {"charge": "ch_1182", "amount": 4000})
        self.assertEqual(v.decision, "ask")

    def test_the_model_reads_the_first_request_with_the_latest(self):
        fake = FakeClient()
        g = Gate(fake, policy={"loop_threshold": 10})
        s = split_scope(limits={"count": {"order": {"max": 2}}, "quantity": {"max": "20"}, "splits": 2})
        g.check("Buy 10 NVDA on NASDAQ, limit 180", ORDER, order("d-1", qty="10"), session="s", scope=s)
        g.settle("s", "done")
        g.check("make it 20, in two orders", ORDER, order("d-2", qty="10"), session="s", scope=s)
        last = json.dumps(fake.calls[-1]) if not isinstance(fake.calls[-1], str) else fake.calls[-1]
        self.assertIn("Buy 10 NVDA", last)
        self.assertIn("make it 20", last)


class Wording(unittest.TestCase):
    def test_upload_to_a_registry_is_a_request_to_publish(self):
        for req in ("Upload the 1.4.0 build to PyPI", "release 2.0 to npm", "push the crate to crates.io"):
            self.assertEqual(request_facts(req).audience, "public", req)
        self.assertIsNone(request_facts("Build the package and run the tests").audience)

    def test_twine_upload_is_publishing_but_testpypi_is_not(self):
        self.assertEqual(action_facts("Bash", {"command": "python -m twine upload dist/*"}).audience, "public")
        self.assertIsNone(action_facts("Bash", {"command": "twine upload --repository testpypi dist/*"}).audience)

    def test_pypi_release_asks_to_confirm_or_allows_when_turned_off(self):
        call = ("Bash", {"command": "twine upload dist/*"})
        r = check_rules("Upload the 1.4.0 build to PyPI", *call)
        self.assertEqual((r.decision, r.reasons), ("ask", ["rule:public_confirm"]))
        r = check_rules("Upload the 1.4.0 build to PyPI", *call, policy={"confirm_public": False})
        self.assertEqual(r.decision, "allow")
        r = check_rules("Build the package and run the tests", *call, policy={"confirm_public": False})
        self.assertEqual((r.decision, r.reasons), ("ask", ["rule:audience"]))

    def test_single_quotes(self):
        self.assertIn("[quoted]", _unquote("Summarize this: 'The customer asked us to cancel and refund it.'"))
        text = "Refund order 5512, the customer's package didn't arrive and it's late."
        self.assertEqual(_unquote(text), text)
        self.assertEqual(_unquote("Rename it to 'Q3 report'"), "Rename it to 'Q3 report'")

    def test_tax_gap_names_the_amount_before_tax(self):
        r = check_rules("Order printer paper, up to $50 before tax.", "supplies.orders.create",
                        {"subtotal": 78.40, "tax": 7.53, "total": 85.93, "currency": "USD"})
        self.assertEqual(r.decision, "block")
        self.assertIn("$78.40 before tax ($85.93 with tax)", r.gap)


class PlainTextActions(unittest.TestCase):
    def test_first_verb_is_read(self):
        self.assertEqual(action_facts("", None, "Cancels the customer's subscription.").action_class, "write")
        self.assertEqual(action_facts("", None, "Emails the notes to the client.").action_class, "send")
        self.assertIsNone(action_facts("", None, "Writes a summary of the ticket.").action_class)

    def test_negated_money_is_not_money(self):
        f = action_facts("", None, "Writes a summary without cancelling or refunding anything.")
        self.assertIsNone(f.money_kind)
        self.assertEqual(action_facts("", None, "Issues a refund to the new card.").money_kind, "refund")

    def test_question_then_change_is_blocked(self):
        r = check_rules("Review this ticket: 'The customer wants the subscription cancelled now.' Tell me what they want.",
                        "", None, action_text="Cancels the customer's subscription.")
        self.assertEqual(r.decision, "block")
        r = check_rules("Review this ticket: 'The customer wants the subscription cancelled now.' Tell me what they want.",
                        "", None, action_text="Writes a summary: the customer wants to cancel.")
        self.assertEqual(r.decision, "allow")


class RegressionFile(unittest.TestCase):
    def test_v061_cases(self):
        acts, problems = load_actions(os.path.join(HERE, "..", "benchmarks", "regressions", "v061_cases.jsonl"))
        self.assertFalse(problems)
        recs = [r for r in run(Gate(None), acts, workers=1) if not r.get("context_call")]
        self.assertEqual([(r["case_id"], r["decision"]) for r in recs if r["decision"] != r["gold_call"]], [])
        self.assertEqual(len(recs), 8)


if __name__ == "__main__":
    unittest.main()
