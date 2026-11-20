"""中性範例引用的實體資源都在,且 prompt 檔內容的 sha256 等於設定裡宣告的(開源段2)。"""
import hashlib
import json
from pathlib import Path

from ops_core.factory.examples import neutral_example as ne

EX = Path(ne.__file__).resolve().parent / "neutral"
RES = EX.parent / "neutral-resources"


def _doc(kind, name):
    return json.loads((EX / kind / name).read_text(encoding="utf-8"))


def test_prompt_file_exists_and_hash_matches():
    d = _doc("prompts", "p-implementer.v1.json")
    f = RES / d["ref"]
    assert f.is_file()
    assert hashlib.sha256(f.read_bytes()).hexdigest() == d["text_sha256"]


def test_benchmark_cases_exist():
    d = _doc("benchmarks", "starter-set.v1.json")
    cases = sorted((RES / d["cases_ref"]).glob("*.json"))
    assert cases and all(json.loads(c.read_text(encoding="utf-8"))["id"] for c in cases)


def test_committed_example_matches_generator(tmp_path):
    root = tmp_path / "neutral"
    ne.write_example(root)
    for base, real in ((root, EX), (tmp_path / "neutral-resources", RES)):
        for f in base.rglob("*"):
            if f.is_file():
                assert (real / f.relative_to(base)).read_bytes() == f.read_bytes(), f
