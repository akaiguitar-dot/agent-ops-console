"""Memory yield decision table (no process is touched)."""
from __future__ import annotations

from engine.memory_yield import Big, keep_gb, plan


def test_enough_memory_changes_nothing():
    assert plan(8.0, 3.0, [Big(1, 4, 12, 0)]) == {}


def test_low_memory_caps_the_big_job_never_below_floor():
    out = plan(0.8, 3.0, [Big(1, 12, 12, 0)])
    assert 1.5 <= out[1] < 12


def test_small_job_is_satisfied_first_big_one_takes_the_rest():
    out = plan(1.0, 3.0, [Big(1, 1.0, 1.0, 0), Big(2, 14, 14, 0)])
    assert 1.5 < out[2] < 14      # the big job is capped below what it uses


def test_cap_lifted_when_memory_returns():
    assert plan(9.0, 3.0, [Big(1, 4, 12, 5.0)]) == {1: 0.0}


def test_job_that_cannot_shrink_is_ignored():
    assert plan(0.5, 3.0, [Big(1, 12, 12, 5.0)]) == {}


def test_owner_away_keeps_less():
    assert keep_gb(600) < keep_gb(5)
