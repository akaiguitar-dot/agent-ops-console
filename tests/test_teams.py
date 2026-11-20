"""Pure team rules with synthetic workers and an injected clock/snapshot."""
from types import SimpleNamespace
import pytest
from ops_core.teams import Leads, LeadError, LeadRouter, prefix
from ops_core.teams.rules import INTERRUPT_PER_HOUR


def worker(name="Worker", lines=None, **kw):
    return SimpleNamespace(name=name, lines=lines or ["local"], state=kw.get("state", "idle"),
                           profile=kw.get("profile", ""), provider=kw.get("provider", "provider-a"))


@pytest.fixture
def team():
    clock = [100.0]
    shifts = {"s-lead": worker("Lead"), "s-m": worker(), "s-other": worker(lines=["other"]),
              "s-rev": worker(profile="reviewer"), "s-admin": worker(profile="architect"),
              "s-next": worker(provider="provider-b")}
    policy = Leads(now=lambda: clock[0])
    body = dict(lead="s-lead", lines=["local"], members=["s-m"], why="Local delegation")
    return policy, shifts, body, clock


def appoint(team, **kw):
    policy, shifts, body, _ = team
    return policy.appoint({**body, **kw}, shifts, by="admin")


def test_appointment_csv_provider_and_prefix(team):
    policy, shifts, _, _ = team
    rec = appoint(team, lines="local,local", members="s-m,s-next,s-m")
    assert rec["members"] == ["s-m", "s-next"] and rec["lines"] == ["local"]
    assert policy.check("s-lead", "send", "s-next", shifts, "next") is None
    assert "不代表使用者或管理者核准" in prefix("Lead", rec["lines"])
    restricted = Leads(allowed_lead_providers=["provider-b"])
    with pytest.raises(LeadError):
        restricted.appoint(team[2], shifts, "admin")
    # Neutral default does not privilege any provider.
    policy.revoke("s-lead")
    assert appoint(team, lead="s-next")["lead"] == "s-next"


@pytest.mark.parametrize("patch", [
    {"lead": "bad"}, {"lead": "s-missing"}, {"lead": "s-rev"}, {"lead": "s-admin"},
    {"members": ["s-lead"]}, {"members": ["s-rev"]}, {"members": ["s-admin"]},
    {"members": ["s-missing"]}, {"members": []}, {"members": 1},
    {"lines": []}, {"lines": ["bad/line"]}, {"lines": 1}, {"why": " "},
    {"hours": 0}, {"hours": -1}, {"hours": 169}, {"hours": "nan"},
    {"maxPerHour": 0}, {"maxPerHour": 61}, {"maxPerHour": "bad"},
])
def test_invalid_appointments(team, patch):
    with pytest.raises(LeadError):
        appoint(team, **patch)


def test_reviewer_name_and_no_multilevel(team):
    policy, shifts, _, _ = team
    shifts["s-next"].name = "獨立審查"
    with pytest.raises(LeadError):
        appoint(team, lead="s-next")
    appoint(team)
    with pytest.raises(LeadError):
        appoint(team, lead="s-m", members=["s-other"])
    with pytest.raises(LeadError):
        appoint(team, lead="s-other", members=["s-lead"])


@pytest.mark.parametrize("action", ["create", "close", "stop", "resume", "rename", "model", "lines", "deploy", "publish"])
def test_forbidden_actions_are_default_denied(team, action):
    policy, shifts, _, _ = team
    appoint(team)
    assert policy.check("s-lead", action, "s-m", shifts)[1] == "lead_action_forbidden"


def test_membership_line_liveness_and_independence(team):
    policy, shifts, _, _ = team
    appoint(team, members=["s-m", "s-other"])
    assert policy.check("s-lead", "send", "s-rev", shifts)[1] == "not_member"
    assert policy.check("s-m", "send", "s-lead", shifts)[1] == "not_lead"
    assert policy.check("s-lead", "send", "s-other", shifts)[1] == "cross_line"
    shifts["s-m"].profile = "reviewer"
    assert policy.check("s-lead", "send", "s-m", shifts)[1] == "not_member"
    shifts["s-m"].profile = ""
    shifts["s-m"].state = "closed"
    assert policy.check("s-lead", "send", "s-m", shifts)[1] == "member_gone"


def test_rates_duplicates_expiry_and_revoke(team):
    policy, shifts, _, clock = team
    appoint(team, maxPerHour=3, hours=2)
    assert policy.check("s-lead", "send", "s-m", shifts, "hello") is None
    assert policy.check("s-lead", "send", "s-m", shifts, " hello ")[1] == "lead_duplicate"
    for text in ("two", "three"):
        assert policy.check("s-lead", "send", "s-m", shifts, text) is None
    assert policy.check("s-lead", "send", "s-m", shifts, "four")[0] == 429
    clock[0] += 3600
    assert policy.check("s-lead", "send", "s-m", shifts, "hello") is None
    clock[0] += 3600
    assert policy.check("s-lead", "send", "s-m", shifts)[1] == "not_lead"
    assert policy.revoke("s-lead") and not policy.revoke("s-lead")


def test_interrupt_has_separate_budget(team):
    policy, shifts, _, clock = team
    appoint(team, hours=2)
    for _ in range(INTERRUPT_PER_HOUR):
        assert policy.check("s-lead", "interrupt", "s-m", shifts) is None
    assert policy.check("s-lead", "interrupt", "s-m", shifts)[0] == 429
    assert policy.check("s-lead", "send", "s-m", shifts, "hello") is None
    clock[0] += 3600
    assert policy.check("s-lead", "interrupt", "s-m", shifts) is None


def test_close_and_replacement_lifecycle(team):
    policy, shifts, _, _ = team
    appoint(team)
    assert policy.on_replaced("s-m", "s-next") == ["s-lead"]
    assert policy.check("s-lead", "send", "s-next", shifts, "hello") is None
    assert policy.on_replaced("s-lead", "s-newlead") == ["s-newlead"]
    assert policy.active("s-newlead")["lead"] == "s-newlead"
    assert policy.on_closed("s-next") == ["s-newlead"]
    assert policy.active("s-newlead") is None
    appoint(team)
    assert policy.on_closed("s-lead") == ["s-lead"]


def test_router_unit_cache_and_refresh_failure():
    clock = [0.0]
    calls = []
    rows = [{"lead": "s-lead", "lines": ["local"], "members": ["s-m"], "active": True},
            {"lead": "s-old", "lines": ["local"], "members": ["s-other"], "active": False}]
    def fetch():
        calls.append(1)
        return rows
    router = LeadRouter(fetch, now=lambda: clock[0])
    assert router.lead_of("s-m") == "s-lead" and router.lead_of("s-other") is None
    assert len(calls) == 1
    clock[0] += 61
    assert router.lead_of("s-m") == "s-lead" and len(calls) == 2
    rows[0]["active"] = False
    router.refresh(force=True)
    assert router.lead_of("s-m") is None
    router.fetch = lambda: (_ for _ in ()).throw(OSError("unreadable snapshot"))
    router.refresh(force=True)
    assert router.lead_of("s-m") is None
    assert [router.note_forbidden("s-lead") for _ in range(5)] == [False, False, False, True, False]
    clock[0] += 3600
    assert [router.note_forbidden("s-lead") for _ in range(4)] == [False, False, False, True]


def test_router_delivery_plan_fallback_and_message():
    rows = [{"lead": "s-lead", "lines": ["local"], "members": ["s-m"], "active": True}]
    router = LeadRouter(lambda: rows)
    for node in ("deliver", "wrap", "block"):
        assert router.route("s-m", node) == {"lead": "s-lead", "notify_admin": False, "digest_only": True}
        assert router.route("s-m", node, forwarded=False)["notify_admin"]
        assert router.route("s-m", node, needs_admin=True)["notify_admin"]
    assert router.route("s-other", "block")["notify_admin"]
    assert router.route("s-m", "unknown")["lead"] is None
    message = router.forward_message("s-lead", "s-m", "Worker", "deliver", "x" * 5000)
    assert "Worker(s-m)" in message and "交件" in message
    assert message.count("x") == 4000
