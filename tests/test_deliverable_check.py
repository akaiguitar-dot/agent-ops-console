from __future__ import annotations

from governance.deliverable_check import HTML_MAX_BYTES, blocking, check, format_report, stem_key


def codes(problems):
    return sorted(p["code"] for p in problems)


def test_clean_html_passes(tmp_path):
    f = tmp_path / "brief.html"
    f.write_text("<html><body><table><tr><td>ok</td></tr></table><img src='data:image/png;base64,AAAA'></body></html>")
    assert check([f]) == []
    assert format_report([]) == "deliverable check: OK"


def test_missing_and_empty(tmp_path):
    empty = tmp_path / "empty.md"
    empty.write_text("")
    assert codes(check([tmp_path / "nope.md", empty])) == ["missing", "missing"]


def test_reports_every_problem_in_one_pass(tmp_path):
    f = tmp_path / "bad.html"
    f.write_text("<script>x()</script><img src='https://cdn.example.com/a.png'>" + "x" * (HTML_MAX_BYTES + 1))
    assert codes(check([f])) == ["html_bad_tag", "html_external", "html_too_big"]


def test_css_remote_url_is_external(tmp_path):
    f = tmp_path / "css.html"
    f.write_text("<style>a{background:url(//cdn.example.com/x.png)}</style>")
    assert codes(check([f])) == ["html_external"]


def test_stem_key_strips_version_words():
    keys = {stem_key(n) for n in ["plan.html", "plan-final.html", "plan_v2.html", "plan (1).html", "Plan-2026-11-23.html", "plan-copy.html"]}
    assert keys == {"plan"}
    assert stem_key("plan.html") != stem_key("planet.html")


def test_version_sprawl_blocks_and_baseline_downgrades(tmp_path):
    a, b = tmp_path / "report.html", tmp_path / "report-final.html"
    a.write_text("<p>a</p>")
    b.write_text("<p>b</p>")
    problems = check([a])
    assert codes(problems) == ["version_sprawl"] and blocking(problems)
    known = check([a], baseline={"report.html", "report-final.html"})
    assert codes(known) == ["version_sprawl_known"] and not blocking(known)
    assert "1 warning" in format_report(known)


def test_other_extension_is_not_a_twin(tmp_path):
    a, b = tmp_path / "report.html", tmp_path / "report-final.md"
    a.write_text("<p>a</p>")
    b.write_text("x")
    assert check([a]) == []
