"""An integration example, not an authentication implementation.

The caller must authenticate the identity and validate approval evidence outside
this library. Never derive verified_identity from the submitted event itself.
No sender, deployment command, network or subprocess is used by this example.
"""
from copy import deepcopy

from ops_core.runtime.store import OpsStore

STRICT_POLICY = {"card_gate": True, "audit_required": True, "audit_gate": "block"}


def open_strict_store(path, *, world=None, verification_gate=None):
    return OpsStore(path, require_trusted_source=True, world=world,
                    verification_gate=verification_gate)


def submit_verified_event(store, event, *, verified_identity):
    """Accept only a caller-verified identity; do not trust event.source.

    On intake, policy comes from this trusted adapter and overrides requester
    policy. With no audit callback, strict policy refuses successful closure.
    """
    prepared = deepcopy(event)
    if prepared.get("type") == "request_received":
        prepared.setdefault("payload", {})["policy"] = dict(STRICT_POLICY)
    return store.apply(prepared, trusted_source=verified_identity)


def main():
    # This fixed identity stands in for an OUT-OF-BAND authenticated session.
    identity = {"kind": "entry", "id": "verified-entry"}
    event = {"schema": "ops-core.event/1", "event_id": "example-event-1",
             "dedupe_key": "example-event-1", "type": "request_received",
             "item_id": "example-item", "source": dict(identity),
             "causation_id": None, "expected_version": None, "at": "2026-01-01T00:00:00",
             "payload": {"goal": "Offline example", "project": "example", "text_ref": "request"}}
    with open_strict_store(":memory:") as store:
        result = submit_verified_event(store, event, verified_identity=identity)
        print(result.outcome, result.item["state"])
        print("strict source, card and audit policies enabled")


if __name__ == "__main__":
    main()
