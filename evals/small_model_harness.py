"""Measure whether a small / cheap model can take over a routing task, before you let it.

Method (the part worth copying; no model is called here, you feed it the recorded answers):

1. Freeze a labeled set per task (`gold`), including *negatives* - cases where the right answer is
   "do nothing". Add a dumb **rule baseline** as one more contestant.
2. Record each candidate's answers (`pred`, or None when the output could not be parsed).
3. Score with a **task-specific pass bar tied to the cost of the error**, not plain accuracy:
   * `wake`      - "should this message wake the on-duty agent?"  Pass only with **zero missed wakes**;
                   false wakes only cost a little attention, so they are reported, not failed.
   * `supersede` - "does this message correct an earlier one?"    Pass only if every *must-get* case
                   is right; a false supersede silently drops work, so it is reported separately.
   * `route`     - multi-field routing: pass only if it makes **fewer errors than the rule baseline**
                   (a model that cannot beat a regex has no business replacing it).
4. Mark **incomplete runs**: a candidate that answered 40 of 60 items reports `n=40, of=60` and can
   never pass, so a partial run cannot be mistaken for a result.
5. Unparsed output is scored as the *safe* answer for the task (wake=1), never silently dropped.

`score_task()` is pure; `score_all()` adds the rule-baseline comparison for the `route` task.
"""
from __future__ import annotations

from typing import Any, Iterable

TASKS = ("wake", "supersede", "route")


def _answers(items: list[dict], answers: dict[str, Any]) -> list[tuple[dict, Any, bool]]:
    """(item, pred, answered). `answered` False means the candidate never reached this item."""
    out = []
    for it in items:
        if it["id"] in answers:
            out.append((it, answers[it["id"]], True))
    return out


def score_task(task: str, items: list[dict], answers: dict[str, Any]) -> dict:
    if task not in TASKS:
        raise ValueError(f"unknown task {task!r}; expected one of {TASKS}")
    done = _answers(items, answers)
    res: dict[str, Any] = {"n": len(done), "of": len(items), "unparsed": sum(1 for _, p, _ in done if p is None)}
    complete = len(done) == len(items) and bool(items)
    if not done:
        return {**res, "pass": False}

    if task == "wake":
        pred = [1 if p is None else int(p) for _, p, _ in done]  # unparsed -> safe answer: wake
        gold = [int(it["need_wake"]) for it, _, _ in done]
        res["acc"] = sum(a == b for a, b in zip(pred, gold)) / len(done)
        res["missed_wake"] = sum(1 for a, b in zip(pred, gold) if b == 1 and a == 0)
        res["false_wake"] = sum(1 for a, b in zip(pred, gold) if b == 0 and a == 1)
        res["pass"] = complete and res["missed_wake"] == 0

    elif task == "supersede":
        pred = [-1 if p is None else int(p) for _, p, _ in done]
        gold = [int(it["is_correction"]) for it, _, _ in done]
        res["acc"] = sum(a == b for a, b in zip(pred, gold)) / len(done)
        res["false_supersede"] = sum(1 for a, b in zip(pred, gold) if b == 0 and a == 1)
        res["missed_correction"] = sum(1 for a, b in zip(pred, gold) if b == 1 and a != 1)
        must = [(a, b) for (it, _, _), a, b in zip(done, pred, gold) if it.get("must_get")]
        res["must_ok"], res["must_n"] = sum(a == b for a, b in must), len(must)
        res["pass"] = complete and res["must_ok"] == res["must_n"]

    elif task == "route":
        def ok_route(it, p): return isinstance(p, dict) and p.get("route") == it["route"]
        def ok_ev(it, p): return isinstance(p, dict) and bool(p.get("missing_evidence")) == bool(it["missing_evidence"])
        res["route_acc"] = sum(ok_route(it, p) for it, p, _ in done) / len(done)
        res["evidence_acc"] = sum(ok_ev(it, p) for it, p, _ in done) / len(done)
        res["errors"] = sum(1 for it, p, _ in done if not (ok_route(it, p) and ok_ev(it, p)))
        res["pass"] = False  # decided against the rule baseline in score_all()
    else:
        raise ValueError(f"unknown task {task!r}; expected one of {TASKS}")

    res["complete"] = complete
    return res


def score_all(items_by_task: dict[str, list[dict]], answers_by_candidate: dict[str, dict[str, dict[str, Any]]], baseline: str = "rule") -> dict:
    """`answers_by_candidate[name][task][item_id] = pred`. Returns `{candidate: {task: metrics}}`."""
    summary: dict[str, dict[str, dict]] = {}
    for name, by_task in answers_by_candidate.items():
        summary[name] = {t: score_task(t, items_by_task[t], by_task.get(t, {})) for t in items_by_task if t in by_task}
    base = summary.get(baseline, {}).get("route")
    if base is not None:
        for name, tasks in summary.items():
            if "route" in tasks:
                r = tasks["route"]
                r["baseline_errors"] = base["errors"]
                r["pass"] = name != baseline and bool(r.get("complete")) and r["errors"] < base["errors"]
    return summary


def verdict(summary: dict, tasks: Iterable[str] = TASKS) -> dict[str, list[str]]:
    """Which candidates may take over each task (passed everything they were asked, and complete)."""
    out: dict[str, list[str]] = {}
    for t in tasks:
        out[t] = sorted(n for n, ts in summary.items() if t in ts and ts[t].get("pass"))
    return out
