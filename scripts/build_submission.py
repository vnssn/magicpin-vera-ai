#!/usr/bin/env python3
"""Build the canonical 30-line submission.jsonl from the generated test pairs.

The script deliberately calls the same ``bot.compose`` implementation used by
``POST /v1/tick`` so the API and the submission cannot drift apart.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bot import compose  # noqa: E402

REQUIRED_KEYS = ["test_id", "body", "cta", "send_as", "suppression_key", "rationale"]


def _load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _validate_row(row: dict[str, Any]) -> None:
    missing = [key for key in REQUIRED_KEYS if key not in row]
    if missing:
        raise ValueError(f"{row.get('test_id', '?')} missing keys: {missing}")
    if not str(row["body"]).strip():
        raise ValueError(f"{row['test_id']} has an empty body")
    body = str(row["body"])
    if re.search(r"https?://|www\.", body, flags=re.IGNORECASE):
        raise ValueError(f"{row['test_id']} contains a URL")
    if re.search(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b", body):
        raise ValueError(f"{row['test_id']} contains an email address")
    if re.search(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)", body):
        raise ValueError(f"{row['test_id']} contains a phone number")
    if re.search(r"\b(?:m|c|trg)_[A-Za-z0-9_-]+\b", body):
        raise ValueError(f"{row['test_id']} exposes an internal ID")
    if body.count("?") > 1:
        raise ValueError(f"{row['test_id']} has more than one question")


def build_submission(data_dir: Path | None = None, output_path: Path | None = None) -> list[dict[str, Any]]:
    """Generate rows and write submission.jsonl. Returns the rows."""

    data_dir = data_dir or ROOT / ".generated" / "expanded"
    output_path = output_path or ROOT / "submission.jsonl"

    pairs_path = data_dir / "test_pairs.json"
    if not pairs_path.exists():
        raise FileNotFoundError(
            f"{pairs_path} not found. Run: python dataset/generate_dataset.py --seed-dir dataset --out .generated/expanded"
        )
    pairs = json.loads(pairs_path.read_text(encoding="utf-8")).get("pairs", [])
    if len(pairs) != 30:
        raise ValueError(f"Expected 30 canonical pairs, found {len(pairs)}")

    rows: list[dict[str, Any]] = []
    for pair in pairs:
        trigger = _load_json(data_dir / "triggers" / f"{pair['trigger_id']}.json")
        merchant = _load_json(data_dir / "merchants" / f"{pair['merchant_id']}.json")
        category = _load_json(data_dir / "categories" / f"{merchant['category_slug']}.json")
        customer = None
        if pair.get("customer_id"):
            customer = _load_json(data_dir / "customers" / f"{pair['customer_id']}.json")

        result = compose(category, merchant, trigger, customer)
        row = {
            "test_id": pair["test_id"],
            "body": result["body"],
            "cta": result["cta"],
            "send_as": result["send_as"],
            "suppression_key": result["suppression_key"],
            "rationale": result["rationale"],
        }
        _validate_row(row)
        rows.append(row)

    test_ids = [row["test_id"] for row in rows]
    if len(test_ids) != len(set(test_ids)):
        raise ValueError("Duplicate test_id values in canonical pairs")

    with output_path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the 30-line Vera submission.jsonl")
    parser.add_argument("--data-dir", type=Path, default=ROOT / ".generated" / "expanded")
    parser.add_argument("--out", type=Path, default=ROOT / "submission.jsonl")
    args = parser.parse_args()
    rows = build_submission(args.data_dir, args.out)
    print(f"Wrote {len(rows)} rows to {args.out}")
    print(f"Test IDs: {rows[0]['test_id']} ... {rows[-1]['test_id']}")


if __name__ == "__main__":
    main()
