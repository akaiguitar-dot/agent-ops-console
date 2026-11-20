"""Regression tests for the public authentication boundary."""
import copy
import json
import sqlite3

import pytest

from helpers import make_event
from test_transitions import build
from ops_core.examples.strict_usage import open_strict_store, submit_verified_event
from ops_core.runtime.store import OpsStore
from ops_core.core.schema import check_event


def test_default_rejects_self_claimed_source_without_consuming_event():
    event = make_event("W1", 1, "request_received", {"goal": "g", "project": "p", "text_ref": "t"},
                       source={"kind": "entry", "id": "verified-entry"})
    with OpsStore(":memory:") as store:
        assert store.require_trusted_source is True
        assert store.apply(event).reason == "store:untrusted_source"
        assert store.events() == [] and store.items() == {}
        assert store.apply(event, trusted_source={"kind": "entry", "id": "verified-entry"}).outcome == "applied"


@pytest.mark.parametrize("approval_source", ["faceid", "passcode"])
def test_default_rejects_unverified_deploy_approval(approval_source):
    world = build("awaiting_deploy_approval")
    before = copy.deepcopy(world.item)
    event = world.event("deploy_approved", {"ticket_id": before["deploy"]["ticket_id"],
                                          "approval_source": approval_source},
                        source={"kind": "entry", "id": "verified-entry"})
    assert check_event(event) == []
    # Arrange the previously verified state directly; the assertion uses the
    # real public default, with no authentication input for the forged approval.
    with OpsStore(":memory:") as store:
        store.con.execute("INSERT INTO items VALUES (?,?,?,?)",
                          (before["item_id"], before["version"], before["state"], json.dumps(before)))
        result = store.apply(event)
        assert result.reason == "store:untrusted_source"
        assert store.get_item(before["item_id"]) == before
        assert not store.commands() and not store.events()
        accepted = store.apply(event, trusted_source={"kind": "entry", "id": "verified-entry"})
        assert accepted.outcome == "applied"
        assert accepted.item["state"] == "awaiting_deploy_result"


def test_offline_opt_out_is_explicit_and_does_not_disable_mismatch_check():
    event = make_event("W1", 1, "request_received", {"goal": "g", "project": "p", "text_ref": "t"})
    with OpsStore(":memory:", require_trusted_source=False) as store:
        assert store.apply(event, trusted_source={"kind": "entry", "id": "different"}).reason == "store:source_mismatch"
        assert store.apply(event).outcome == "applied"


def test_attached_store_also_defaults_to_strict():
    con = sqlite3.connect(":memory:", isolation_level=None)
    store = OpsStore.attach(con)
    try:
        with con:
            con.execute("BEGIN IMMEDIATE")
            event = make_event("W1", 1, "request_received", {"goal": "g", "project": "p", "text_ref": "t"})
            assert store.apply_in(event).reason == "store:untrusted_source"
    finally:
        con.close()


def test_strict_example_overrides_untrusted_policy_and_requires_identity():
    event = make_event("W1", 1, "request_received", {"goal": "g", "project": "p", "text_ref": "t", "policy": {"card_gate": False, "audit_gate": "off"}},
                       source={"kind": "entry", "id": "verified-entry"})
    with open_strict_store(":memory:") as store:
        assert submit_verified_event(store, event, verified_identity=None).reason == "store:untrusted_source"
        result = submit_verified_event(store, event, verified_identity={"kind": "entry", "id": "verified-entry"})
        assert result.outcome == "applied"
        assert result.item["policy"] == {"card_gate": True, "audit_required": True, "audit_gate": "block"}
        assert event["payload"]["policy"]["card_gate"] is False
