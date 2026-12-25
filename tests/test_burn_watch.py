"""Burn-rate watch: who is draining the window, and doing what."""
from __future__ import annotations

from quota.burn_watch import Call, Dedup, judge

NOW, RESET, CAP = 10_000.0, 10_000.0 + 4 * 3600, 100.0


def calls(shift, n, each, *, action="run command", ctx=0, sub=False, t0=NOW - 800):
    return [Call(t0 + i, shift, each, action, ctx, sub) for i in range(n)]


def test_quiet_window_no_alert():
    assert judge(calls("a", 5, 0.2), NOW, RESET, CAP) == []


def test_hog_shift_named_with_action():
    out = judge(calls("night-7", 10, 1.0, action="read file", ctx=90_000), NOW, RESET, CAP)
    assert any(a["key"].endswith(":shift:night-7") for a in out)
    assert "'night-7'" in out[0]["text"] and "read file" in out[0]["text"]


def test_pace_alert_when_window_empties_early():
    history = calls("a", 60, 1.0, t0=NOW - 3000)          # 60% used already, steady spend
    out = judge(history + calls("b", 20, 1.0), NOW, RESET, CAP)
    assert any(a["key"].endswith(("pace", "pace75")) for a in out)


def test_no_pace_alert_below_floor():
    out = judge(calls("a", 10, 0.5), NOW, RESET, CAP)      # only 5% used: rate not trusted
    assert not any(a["key"].endswith(("pace", "pace75")) for a in out)


def test_official_reading_overrides_cap():
    # our estimate says 10%; the provider says 40% -> cap re-derived, hog share rises
    base = calls("a", 10, 1.0)
    out = judge(base, NOW, RESET, CAP, official_used=0.40)
    assert any(":shift:a" in a["key"] for a in out)


def test_advice_subagents_then_context_then_pause():
    sub = judge(calls("a", 10, 1.0, sub=True), NOW, RESET, CAP)[0]["text"]
    big = judge(calls("a", 10, 1.0, ctx=200_000), NOW, RESET, CAP)[0]["text"]
    plain = judge(calls("a", 10, 1.0), NOW, RESET, CAP)[0]["text"]
    assert "stop spawning subagents" in sub and "handover" in big and "pause 'a'" in plain


def test_dedup_one_incident_once():
    d, out = Dedup(), judge(calls("a", 10, 1.0), NOW, RESET, CAP)
    assert d.fresh(out) and d.fresh(out) == []


def test_bad_input_is_safe():
    assert judge([], NOW, RESET, CAP) == [] and judge(calls("a", 1, 1.0), NOW, RESET, 0) == []
