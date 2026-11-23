from __future__ import annotations

import pytest

from evals.small_model_harness import score_all, score_task, verdict

WAKE = [{"id": f"w{i}", "need_wake": g} for i, g in enumerate([1, 1, 0, 0, 1, 0])]
SUP = [
    {"id": "s0", "is_correction": 1, "must_get": True},
    {"id": "s1", "is_correction": 0, "must_get": True},
    {"id": "s2", "is_correction": 1},
    {"id": "s3", "is_correction": 0},
]
ROUTE = [
    {"id": "r0", "route": "a", "missing_evidence": True},
    {"id": "r1", "route": "b", "missing_evidence": False},
    {"id": "r2", "route": "a", "missing_evidence": False},
]


def test_wake_passes_only_with_zero_missed_wakes():
    perfect = {f"w{i}": g["need_wake"] for i, g in enumerate(WAKE)}
    assert score_task("wake", WAKE, perfect)["pass"] is True
    paranoid = {k: 1 for k in perfect}  # wakes on everything: costs attention, never misses
    r = score_task("wake", WAKE, paranoid)
    assert r["pass"] is True and r["false_wake"] == 3 and r["missed_wake"] == 0
    sleepy = {**perfect, "w0": 0}
    r = score_task("wake", WAKE, sleepy)
    assert r["pass"] is False and r["missed_wake"] == 1


def test_unparsed_wake_scores_as_safe_answer():
    answers = {f"w{i}": g["need_wake"] for i, g in enumerate(WAKE)}
    answers["w0"] = None
    r = score_task("wake", WAKE, answers)
    assert r["unparsed"] == 1 and r["missed_wake"] == 0 and r["pass"] is True


def test_incomplete_run_never_passes():
    partial = {"w0": 1, "w1": 1}
    r = score_task("wake", WAKE, partial)
    assert (r["n"], r["of"]) == (2, 6) and r["pass"] is False and r["missed_wake"] == 0


def test_no_answers_is_a_fail_not_a_crash():
    assert score_task("wake", WAKE, {}) == {"n": 0, "of": 6, "unparsed": 0, "pass": False}


def test_supersede_pass_bar_is_must_get_cases():
    ok = {"s0": 1, "s1": 0, "s2": 0, "s3": 0}  # missed a non-must correction: still passes the bar
    r = score_task("supersede", SUP, ok)
    assert r["pass"] is True and r["missed_correction"] == 1 and (r["must_ok"], r["must_n"]) == (2, 2)
    bad = {"s0": 1, "s1": 1, "s2": 1, "s3": 0}  # false supersede on a must-get case
    r = score_task("supersede", SUP, bad)
    assert r["pass"] is False and r["false_supersede"] == 1


def test_route_must_beat_rule_baseline():
    perfect = {"r0": {"route": "a", "missing_evidence": True}, "r1": {"route": "b", "missing_evidence": False}, "r2": {"route": "a", "missing_evidence": False}}
    rule = {**perfect, "r0": {"route": "b", "missing_evidence": False}}  # baseline: 1 error
    same_as_rule = dict(rule)
    summary = score_all(
        {"route": ROUTE},
        {"rule": {"route": rule}, "good": {"route": perfect}, "tie": {"route": same_as_rule}, "junk": {"route": {"r0": None, "r1": None, "r2": None}}},
    )
    assert summary["good"]["route"]["pass"] is True
    assert summary["tie"]["route"]["pass"] is False  # equal to the regex is not good enough
    assert summary["junk"]["route"]["pass"] is False
    assert summary["rule"]["route"]["pass"] is False  # the baseline is a contestant, never a winner
    assert verdict(summary, ["route"]) == {"route": ["good"]}


def test_route_partial_run_cannot_beat_baseline():
    rule = {"r0": {"route": "b", "missing_evidence": False}, "r1": {"route": "b", "missing_evidence": False}, "r2": {"route": "b", "missing_evidence": True}}
    partial = {"r1": {"route": "b", "missing_evidence": False}}
    summary = score_all({"route": ROUTE}, {"rule": {"route": rule}, "cut-short": {"route": partial}})
    assert summary["cut-short"]["route"]["errors"] == 0 and summary["cut-short"]["route"]["pass"] is False


def test_unknown_task_raises():
    with pytest.raises(ValueError):
        score_task("vibes", WAKE, {})
