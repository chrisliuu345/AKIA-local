#!/usr/bin/env python3
"""Compare normal AQL plans with an independent MIT-licensed reference table."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.sampling_engine import SamplingEngine  # noqa: E402
from core.sampling_review import (  # noqa: E402
    DEFAULT_MANIFEST_PATH,
    load_aql_review_manifest,
    validate_review_manifest,
)

REFERENCE = ROOT / "tests" / "fixtures" / "aql_reference_mit.json"
LOTS = {
    "A": (5, "II"), "B": (12, "II"), "C": (20, "II"), "D": (30, "II"),
    "E": (70, "II"), "F": (120, "II"), "G": (200, "II"), "H": (400, "II"),
    "J": (600, "II"), "K": (2000, "II"), "L": (5000, "II"),
    "M": (20000, "II"), "N": (100000, "II"), "P": (300000, "II"),
    "Q": (700000, "II"), "R": (700000, "III"),
}


def _reference_key(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def compare(
    reference_path: str | Path = REFERENCE,
    *,
    manifest_path: str | Path = DEFAULT_MANIFEST_PATH,
    strict_full_review: bool = False,
) -> dict:
    payload = json.loads(Path(reference_path).read_text(encoding="utf-8"))
    mismatches = []
    arrow_cells = []
    checked = 0
    for code, (lot_size, level) in LOTS.items():
        for aql in payload["aqls"]:
            expected = tuple(payload["plans"][code][_reference_key(aql)])
            result = SamplingEngine.aql_lookup(lot_size, aql, level)
            actual = (result["accept"], result["reject"])
            if result["via_arrow"]:
                arrow_cells.append({
                    "code": code,
                    "aql": aql,
                    "resolved_code": result["plan_code"],
                    "actual": list(actual),
                    "reference": list(expected),
                })
                continue
            checked += 1
            if actual != expected:
                mismatches.append({
                    "code": code,
                    "aql": aql,
                    "actual": list(actual),
                    "reference": list(expected),
                })
            expected_sample = payload["sample_sizes"][code]
            if result["sample_size"] != expected_sample:
                mismatches.append({
                    "code": code,
                    "aql": aql,
                    "actual_sample_size": result["sample_size"],
                    "reference_sample_size": expected_sample,
                })
    manifest = load_aql_review_manifest(manifest_path)
    manifest_errors = validate_review_manifest(
        manifest, strict_full_review=strict_full_review
    )
    review_meta = dict(manifest.get("full_text_review") or {})
    return {
        "ok": (not mismatches) and (not manifest_errors),
        "source": payload["_source"],
        "source_commit": payload["_commit"],
        "direct_cells_checked": checked,
        "direct_mismatches": mismatches,
        "arrow_cells": arrow_cells,
        "arrow_accept_mismatches": sum(
            item["actual"] != item["reference"] for item in arrow_cells),
        "arrow_note": payload["_note"],
        "review_manifest_status": str(review_meta.get("status") or "unverified"),
        "review_manifest_errors": manifest_errors,
        "review_reviewer": str(review_meta.get("reviewer") or ""),
        "review_standard_edition": str(review_meta.get("standard_edition") or ""),
        "review_reviewed_at": str(review_meta.get("reviewed_at") or ""),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AQL 独立参考表交叉核对与复核清单门禁")
    parser.add_argument("--reference", default=str(REFERENCE))
    parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST_PATH))
    parser.add_argument(
        "--strict-full-review",
        action="store_true",
        help="要求已完成 ISO 2859-1 / GB/T 2828.1 完整标准原文复核",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = compare(
        args.reference,
        manifest_path=args.manifest,
        strict_full_review=args.strict_full_review,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        state = "ok" if result["ok"] else "fail"
        print(f"[{state}] 独立 AQL 参考核对")
        print(f"  直接单元格: {result['direct_cells_checked']}，"
              f"不一致: {len(result['direct_mismatches'])}")
        print(f"  箭头单元格: {len(result['arrow_cells'])}（参考库未实现样本量迁移）")
        print(f"  其中 Ac/Re 差异: {result['arrow_accept_mismatches']}")
        print(f"  标准原文复核清单状态: {result['review_manifest_status']}")
        if result["review_reviewer"]:
            print(f"  核对人: {result['review_reviewer']} · "
                  f"{result['review_standard_edition']} ({result['review_reviewed_at']})")
        for item in result["direct_mismatches"]:
            print(f"  - {item}")
        for err in result["review_manifest_errors"]:
            print(f"  - [manifest] {err}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
