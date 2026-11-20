"""Text and file-boundary checks for an explicitly enumerated public snapshot.

This checks release contents, not git history, authorship or legal ownership.
Tests construct forbidden terms and paths synthetically; no private values are
needed to exercise the rules. Archives are read without extracting any paths.
"""
from pathlib import Path, PurePosixPath
import ast
import re
import tarfile
import zipfile

# Public contacts must be explicitly approved; comparison is case-insensitive.
ALLOWED_EMAILS = frozenset()
# RFC 2606 / RFC 6761 reserve these domains and their subdomains for examples,
# testing or special use. Match whole domain labels, never arbitrary substrings.
RESERVED_EMAIL_DOMAINS = frozenset({
    "example.com", "example.org", "example.net",
    "example", "invalid", "test", "localhost",
})

RULES = {
    "private-name": re.compile(r"H[a]rry|city[a]tlas|\u7af9\u5317|\u57ce\u5e02\u5716\u8b5c|C[o]dex|G[e]mini|hsin[c]hu", re.I),
    "internal-reference": re.compile(r"\b\d{4}[\w\u4e00-\u9fff]*班[A-Z]?|G[-]3|g3[-]audit|(?-i:scripts|experiments)/|d[-]20\d{6}-\d+", re.I),
    "absolute-windows-path": re.compile(r"(?<![A-Z0-9])[A-Z]:[\\/]", re.I),
    "credential-filename": re.compile(r"(?:api[-_]key|ops[-_](?:push|morning)[-_]key|credentials)\.(?:txt|json)", re.I),
    "private-key": re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"),
    "email": re.compile(r"\b[A-Z0-9._%+-]+@(?:[A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?\.)+[A-Z]{2,}\b", re.I),
    "token": re.compile(r"\b(?:(?:sk-ant-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{12,}|sk-proj-[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9_-]{20,})"),
}
LEGACY = {"core", "runtime", "factory", "adapters"}


def _email_is_exempt(email, allowed_emails):
    email = email.casefold()
    domain = email.rpartition("@")[2]
    return email in allowed_emails or any(
        domain == reserved or domain.endswith("." + reserved)
        for reserved in RESERVED_EMAIL_DOMAINS
    )


def scan_text(text):
    allowed_emails = {email.casefold() for email in ALLOWED_EMAILS}
    return [(number, name) for number, line in enumerate(text.splitlines(), 1)
            for name, rule in RULES.items()
            if any(name != "email" or not _email_is_exempt(match.group(), allowed_emails)
                   for match in rule.finditer(line))]


def check_text_file(name, data):
    text = data.decode("utf-8-sig")
    hits = [(name, n, rule) for n, rule in scan_text(text)]
    if name.startswith("ops_core/") and name.endswith(".py"):
        try:
            tree = ast.parse(text)
        except SyntaxError as error:
            return hits + [(name, error.lineno, "invalid-python")]
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").split(".")[0] in LEGACY:
                hits.append((name, node.lineno, "legacy-import"))
            if isinstance(node, ast.Import) and any(a.name.split(".")[0] in LEGACY for a in node.names):
                hits.append((name, node.lineno, "legacy-import"))
    return hits


def release_files(root):
    names = (Path(root) / "RELEASE_FILES.txt").read_text(encoding="utf-8-sig").splitlines()
    assert names and names == sorted(set(names)), "Release manifest must be unique and sorted"
    for name in names:
        parts = PurePosixPath(name)
        assert not parts.is_absolute() and ".." not in parts.parts and "\\" not in name, name
    return names


def check_snapshot(root):
    root = Path(root).resolve()
    hits = []
    for name in release_files(root):
        path = root / name
        assert path.resolve().is_relative_to(root) and not path.is_symlink(), name
        hits.extend(check_text_file(name, path.read_bytes()))
    return hits


def check_archive(path, expected_files):
    path = Path(path)
    expected = set(expected_files)
    hits, contents = [], {}
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as archive:
            for member in archive.infolist():
                if not member.is_dir():
                    assert member.filename not in contents, "Duplicate member"
                    contents[member.filename] = archive.read(member)
        roots = {n.split("/")[0] for n in contents if ".dist-info/" in n}
        assert len(roots) == 1
        info = next(iter(roots))
        allowed_metadata = {"METADATA", "WHEEL", "top_level.txt", "RECORD", "licenses/LICENSE", "licenses/NOTICE"}
        packaged = {n for n in expected if n.startswith("ops_core/")}
        assert packaged <= contents.keys(), "Wheel is missing package files/resources"
        for name in contents:
            if name not in packaged:
                assert name.startswith(info + "/") and name[len(info) + 1:] in allowed_metadata, name
        assert {info + "/licenses/LICENSE", info + "/licenses/NOTICE"} <= contents.keys()
    else:
        with tarfile.open(path, "r:gz") as archive:
            members = archive.getmembers()
            roots = {m.name.split("/")[0] for m in members}
            assert len(roots) == 1
            for member in members:
                assert member.isdir() or member.isfile(), "Links/special members are not allowed"
                if member.isfile():
                    name = member.name.split("/", 1)[1]
                    assert name not in contents, "Duplicate member"
                    contents[name] = archive.extractfile(member).read()
        assert expected <= contents.keys(), "sdist is missing manifest files"
        generated = {"PKG-INFO", "setup.cfg", "setup.py", "ops_core.egg-info/PKG-INFO", "ops_core.egg-info/SOURCES.txt", "ops_core.egg-info/dependency_links.txt", "ops_core.egg-info/requires.txt", "ops_core.egg-info/top_level.txt"}
        assert set(contents) <= expected | generated, set(contents) - expected - generated
        if "setup.py" in contents and "setup.py" not in expected:
            assert contents["setup.py"].replace(b"\r\n", b"\n") == b"from setuptools import setup\nsetup()\n"
    for name, data in contents.items():
        assert not PurePosixPath(name).is_absolute() and ".." not in PurePosixPath(name).parts and "\\" not in name, name
        hits.extend(check_text_file(name, data))
    return hits
