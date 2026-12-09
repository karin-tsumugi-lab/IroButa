"""Account-wide Colab compute-unit snapshot parser."""
from __future__ import annotations

import math
import re


def parse_usage(raw: str) -> dict[str, float | int]:
    fields: dict[str, float | int] = {}
    for key, pattern in {
        "balance": r"Current balance:\s*([0-9,]+(?:\.[0-9]+)?)\s+compute units",
        "rate": r"Usage rate:\s*([0-9,]+(?:\.[0-9]+)?)/hr",
        "active_assignments": r"Active assignments:\s*(\d+)",
    }.items():
        found = re.search(pattern, raw)
        if not found:
            raise ValueError("ColabのCU情報の形式を確認できませんでした")
        value = float(found[1].replace(",", ""))
        if not math.isfinite(value) or value < 0:
            raise ValueError("ColabのCU情報が不正です")
        fields[key] = int(value) if key == "active_assignments" else value
    return fields
