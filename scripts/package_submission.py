"""Build a portable compose-only package and verify it against every submitted row."""
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return (ROOT / path).read_text(encoding="utf-8-sig")


def package():
    source = read("bot.py")
    header = '''"""Vera | Vansh Singh. Standalone four-context message composer."""
from __future__ import annotations
import re
from datetime import datetime, timezone
from typing import Any, Optional

'''
    portable = (header + source[source.index("CTA_VALUES ="):source.index("# Template names")]
                + source[source.index("def _norm("):source.index("def _payload_meaningful")])
    namespace = {}
    exec(compile(portable, "bot.py", "exec"), namespace)
    data = Path(".generated/expanded")
    pairs = json.loads(read(data / "test_pairs.json"))["pairs"]
    rows = list(map(json.loads, read("submission.jsonl").splitlines()))
    assert len(rows) == len(pairs) == 30
    for pair, row in zip(pairs, rows):
        def context(group, key):
            return json.loads(read(data / group / (key + ".json"))) if key else None
        merchant = context("merchants", pair["merchant_id"])
        result = namespace["compose"](context("categories", merchant["category_slug"]), merchant,
                                     context("triggers", pair["trigger_id"]),
                                     context("customers", pair.get("customer_id")))
        assert dict(test_id=pair["test_id"], **result) == row, pair["test_id"]
    notes = read("README.md")
    notes = (notes.split("## Run the API")[0] + "## Run offline\n\n"
             "Use Python 3.10+ and import compose from bot.py. Pass category, merchant, trigger "
             "and optionally customer as dictionaries. This archive contains the standalone composer "
             "and its 30 drafts. Live delivery and replies run in the separate API project.\n\n"
             "## Tradeoffs" + notes.split("## Tradeoffs")[1])
    with ZipFile(ROOT / "Vera-Vansh-Singh.zip", "w", ZIP_DEFLATED) as archive:
        archive.writestr("bot.py", portable)
        archive.writestr("README.md", notes)
        archive.write(ROOT / "submission.jsonl", "submission.jsonl")
    print("Verified standalone package against all 30 rows.")


if __name__ == "__main__":
    package()
