import json
from pathlib import Path

from scripts.build_submission import REQUIRED_KEYS, build_submission

ROOT = Path(__file__).resolve().parent.parent


def test_submission_has_30_canonical_rows():
    rows = build_submission()
    assert len(rows) == 30
    assert [row["test_id"] for row in rows] == [f"T{i:02d}" for i in range(1, 31)]
    for row in rows:
        assert set(REQUIRED_KEYS).issubset(row)
        assert row["body"].strip()
        assert row["cta"]
        assert row["send_as"] in {"vera", "merchant_on_behalf"}


def test_submission_file_is_valid_jsonl_in_order():
    path = ROOT / "submission.jsonl"
    assert path.exists()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 30
    parsed = [json.loads(line) for line in lines]
    assert [row["test_id"] for row in parsed] == [f"T{i:02d}" for i in range(1, 31)]


def test_submission_regeneration_is_deterministic():
    first = build_submission(output_path=ROOT / ".generated" / "submission-a.jsonl")
    second = build_submission(output_path=ROOT / ".generated" / "submission-b.jsonl")
    assert first == second
