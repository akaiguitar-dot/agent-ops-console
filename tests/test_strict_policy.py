"""Strict example fails closed when governance evidence/adapters are absent."""
from test_transitions import build
from ops_core.core.engine import decide
from ops_core.examples.strict_usage import STRICT_POLICY
from ops_core.core import card_gate


def test_strict_card_policy_requires_reason_evidence():
    world = build("running")
    world.item["policy"] = dict(STRICT_POLICY)
    event = world.event("card_raised", {"card_id": "card-1", "req_version": world.item["requirement_version"]})
    assert decide(world.item, event).reason == "card_gate:no_gate"


def test_strict_audit_policy_rejects_missing_callback():
    world = build("to_verify")
    world.item["policy"] = dict(STRICT_POLICY)
    world.item["requires_deploy"] = False
    for condition in world.item["acceptance"]["conditions"]:
        world.ok("verification_recorded", {"condition_id": condition["id"], "status": "passed",
                 "bundle_hash": world.latest_hash(), "req_version": world.item["requirement_version"], "evidence": world.evidence()})
    event = world.event("verification_concluded", {"verdict": "pass"})
    assert decide(world.item, event).reason == "audit_gate_unavailable"
    assert decide(world.item, event, verification_gate=lambda item: (False, "no_review")).reason == "audit_gate:no_review"
    assert decide(world.item, event, verification_gate=lambda item: (True, "reviewed")).item["state"] == "done"
