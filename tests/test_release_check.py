"""Synthetic fixtures for public snapshot and archive scanning."""
import io
import os
from pathlib import Path
import tarfile
import zipfile

import pytest

from ops_core.release_check import check_archive, check_snapshot, scan_text


@pytest.mark.parametrize("domain", [
    "realdomain.tw", "mail.realdomain.tw", "notexample.com",
    "example.com.realdomain.tw", "notinvalid.tw",
])
def test_emails_require_explicit_approval(domain):
    from ops_core import release_check
    email = "audit.user+case" + "@" + domain
    assert release_check.ALLOWED_EMAILS == frozenset()
    assert scan_text(email) == [(1, "email")]


@pytest.mark.parametrize("domain", [
    "example.com", "example.org", "example.net", "EXAMPLE.NET",
    "mail.example.com", "mail.example.org", "mail.example",
    "mail.invalid", "mail.test", "mail.localhost",
])
def test_reserved_email_domains_are_exempt(domain):
    assert scan_text("synthetic.contact" + "@" + domain) == []


def test_reserved_email_does_not_hide_real_domain_or_token():
    reserved = "test" + "@" + "example.invalid"
    general = "someone" + "@" + "realdomain.tw"
    assert scan_text(reserved) == []
    assert scan_text(reserved + " " + general) == [(1, "email")]
    assert scan_text(reserved + " " + "sk-" + "a" * 20) == [(1, "token")]


def test_allowed_email_is_case_insensitive_and_does_not_hide_other_hits(monkeypatch):
    from ops_core import release_check
    allowed = "approved.contact" + "@" + "contacts.realdomain.tw"
    other = "pending.contact" + "@" + "realdomain.tw"
    monkeypatch.setattr(release_check, "ALLOWED_EMAILS", frozenset({allowed}))
    assert scan_text(allowed.upper()) == []
    assert scan_text(allowed + " " + other) == [(1, "email")]
    token = "sk-" + "a" * 20
    assert scan_text(allowed + " " + token) == [(1, "token")]


@pytest.mark.parametrize("prefix,length", [
    ("sk-" + "proj-", 32), ("sk-", 20),
    ("sk-" + "ant-", 12), ("gh" + "p_", 12),
    ("gh" + "o_", 12), ("gh" + "u_", 12),
    ("gh" + "s_", 12), ("gh" + "r_", 12),
    ("github_" + "pat_", 12),
])
def test_long_synthetic_tokens_are_detected(prefix, length):
    assert scan_text(prefix + "a" * length) == [(1, "token")]


@pytest.mark.parametrize("suffix", ["xx", "learn", "a" * 19])
def test_short_token_like_words_are_not_detected(suffix):
    assert scan_text("sk-" + suffix) == []


def test_general_token_accepts_digits_hyphens_and_underscores():
    assert scan_text("sk-" + "a9_-" * 5) == [(1, "token")]


@pytest.mark.parametrize("separator", [chr(92), chr(92) * 2, "/"])
def test_windows_path_forms_are_detected(separator):
    path = "C:" + separator + "Users" + separator + "example"
    assert scan_text(path) == [(1, "absolute-windows-path")]


def test_public_urls_are_not_misclassified_as_drive_paths():
    assert scan_text("https://www.apache.org/licenses/LICENSE-2.0") == []


def test_internal_team_history_and_legacy_imports_are_detected():
    from ops_core.release_check import check_text_file
    assert scan_text("1030" + "權限班O") == [(1, "internal-reference")]
    assert check_text_file("ops_core/example.py", b"from core.engine import decide\n") == [("ops_core/example.py", 1, "legacy-import")]


@pytest.mark.parametrize("name", ["README.md", "README.html", "pyproject.toml", "LICENSE", "NOTICE"])
def test_release_root_files_are_scanned(tmp_path, name):
    (tmp_path / "RELEASE_FILES.txt").write_text(name + "\n")
    (tmp_path / name).write_text("C:" + "/example")
    assert check_snapshot(tmp_path) == [(name, 1, "absolute-windows-path")]


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
def test_archives_are_scanned_without_extracting(tmp_path, kind):
    bad = ("C:" + "/example").encode()
    if kind == "wheel":
        archive = tmp_path / "sample.whl"
        with zipfile.ZipFile(archive, "w") as out:
            for name, data in {"ops_core/__init__.py": bad,
                               "ops_core-1.dist-info/licenses/LICENSE": b"license",
                               "ops_core-1.dist-info/licenses/NOTICE": b"notice"}.items():
                out.writestr(name, data)
        expected = ["ops_core/__init__.py"]
    else:
        archive = tmp_path / "sample.tar.gz"
        with tarfile.open(archive, "w:gz") as out:
            member = tarfile.TarInfo("sample/README.md")
            member.size = len(bad)
            out.addfile(member, io.BytesIO(bad))
        expected = ["README.md"]
    assert check_archive(archive, expected)


def test_ops_core_tree_passes_release_check():
    from ops_core.release_check import check_text_file
    root = Path(__file__).resolve().parent.parent / 'ops_core'
    hits = []
    for f in sorted(root.rglob('*')):
        if f.is_file() and '__pycache__' not in f.parts and f.suffix in ('.py', '.json', '.md'):
            hits.extend(check_text_file('ops_core/' + f.relative_to(root).as_posix(), f.read_bytes()))
    assert hits == []


def test_snapshot_rejects_path_escape(tmp_path):
    (tmp_path / "RELEASE_FILES.txt").write_text("../outside\n")
    with pytest.raises(AssertionError):
        check_snapshot(tmp_path)
