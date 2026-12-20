"""ISO 2859-1 / GB/T 2828.1 抽样标准复核元数据与状态判断（v4.8.0）。

管理 ``config/standards/aql_review_manifest.json`` 的读取、合法性校验与单个抽样方案的
复核状态标注，使界面、抽样决定与证据账本能够显式区分：
  - ``verified_full_text``：已在合法标准原文环境下完成完整复核并留痕；
  - ``cross_checked_partial``：落在 96 格独立 MIT 参考实现交叉核对范围内，但尚未完成标准原文复核；
  - ``unverified``：尚未完成标准原文复核且超出独立交叉核对子集。

本模块无 Qt、无 ui 依赖（core 分层守卫）。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from core.sampling_engine import _AQL_VALS, _INSPECTION_NAMES, _LEVEL_KEYS

REVIEW_MANIFEST_SCHEMA_VERSION = "1"
REVIEW_STATUSES = ("unverified", "partial", "verified")

DEFAULT_MANIFEST_PATH = (
    Path(__file__).resolve().parent.parent
    / "config"
    / "standards"
    / "aql_review_manifest.json"
)


def _aql_in_list(target: float, values: list[Any]) -> bool:
    for item in values or []:
        try:
            if math.isclose(float(target), float(item), rel_tol=1e-9, abs_tol=1e-9):
                return True
        except (TypeError, ValueError):
            continue
    return False


def load_aql_review_manifest(path: str | Path | None = None) -> dict[str, Any]:
    """加载抽样标准复核清单 JSON。"""
    target = Path(path) if path is not None else DEFAULT_MANIFEST_PATH
    raw = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("aql_review_manifest 顶层必须为 JSON 对象")
    return raw


def validate_review_manifest(
    manifest: dict[str, Any],
    *,
    strict_full_review: bool = False,
) -> list[str]:
    """校验复核清单的结构与声明一致性，返回问题列表（空列表表示通过）。"""
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["复核清单必须为 dict"]

    schema = str(manifest.get("schema_version") or "")
    if schema != REVIEW_MANIFEST_SCHEMA_VERSION:
        errors.append(
            f"不支持的复核清单 schema_version: {schema!r}（期望 {REVIEW_MANIFEST_SCHEMA_VERSION!r}）"
        )

    review = manifest.get("full_text_review")
    if not isinstance(review, dict):
        errors.append("缺少 full_text_review 对象")
        return errors

    status = str(review.get("status") or "").strip().lower()
    if status not in REVIEW_STATUSES:
        errors.append(f"非法 full_text_review.status: {status!r}（可选 {list(REVIEW_STATUSES)}）")

    tables = list(review.get("verified_tables") or [])
    unknown_tables = [t for t in tables if t not in _INSPECTION_NAMES]
    if unknown_tables:
        errors.append(f"verified_tables 含未知表名: {unknown_tables}")

    levels = list(review.get("verified_levels") or [])
    unknown_levels = [lv for lv in levels if lv not in _LEVEL_KEYS]
    if unknown_levels:
        errors.append(f"verified_levels 含未知检验水平: {unknown_levels}")

    aqls = list(review.get("verified_aql_columns") or [])
    unknown_aqls = [val for val in aqls if not _aql_in_list(val, _AQL_VALS)]
    if unknown_aqls:
        errors.append(f"verified_aql_columns 含标准外 AQL 列: {unknown_aqls}")

    if status in ("partial", "verified"):
        for required in ("standard_edition", "reviewer", "reviewed_at"):
            if not str(review.get(required) or "").strip():
                errors.append(f"status={status} 时必须填写 full_text_review.{required}")

    if status == "verified":
        missing_tables = [t for t in _INSPECTION_NAMES if t not in tables]
        if missing_tables:
            errors.append(f"status=verified 需覆盖全部抽样表，缺少: {missing_tables}")
        missing_levels = [lv for lv in _LEVEL_KEYS if lv not in levels]
        if missing_levels:
            errors.append(f"status=verified 需覆盖全部 7 档检验水平，缺少: {missing_levels}")
        missing_aqls = [a for a in _AQL_VALS if not _aql_in_list(a, aqls)]
        if missing_aqls:
            errors.append(f"status=verified 需覆盖全部 21 列 AQL，缺少: {missing_aqls}")
        if not bool(review.get("transfer_rules_verified")):
            errors.append("status=verified 时 transfer_rules_verified 必须为 true")

    if strict_full_review and status != "verified":
        errors.append(
            f"strict_full_review 要求完成标准原文复核（当前 status={status!r}）"
        )

    cross = manifest.get("cross_check_reference")
    if not isinstance(cross, dict) or not str(cross.get("source") or "").strip():
        errors.append("缺少 cross_check_reference 独立交叉核对来源说明")

    return errors


def describe_plan_verification(
    aql: float | None = None,
    level: str = "",
    inspection_type: str = "normal",
    *,
    manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """判断单个抽样方案的复核级别并返回展示与留痕字段。"""
    data = manifest if manifest is not None else load_aql_review_manifest()
    review = dict(data.get("full_text_review") or {})
    cross = dict(data.get("cross_check_reference") or {})
    status = str(review.get("status") or "unverified").strip().lower()
    norm_type = str(inspection_type or "normal").strip().lower()
    norm_level = str(level or "").strip().upper()

    in_full_review = (
        status == "verified"
        or (
            status == "partial"
            and norm_type in (review.get("verified_tables") or [])
            and (not norm_level or norm_level in (review.get("verified_levels") or []))
            and (aql is None or _aql_in_list(aql, review.get("verified_aql_columns") or []))
        )
    )
    in_cross_check = (
        norm_type in (cross.get("covered_tables") or [])
        and (not norm_level or norm_level in (cross.get("covered_levels") or []))
        and (aql is None or _aql_in_list(aql, cross.get("covered_aqls") or []))
    )

    if in_full_review:
        badge = "verified_full_text"
        edition = str(review.get("standard_edition") or data.get("standard") or "")
        reviewer = str(review.get("reviewer") or "")
        reviewed_at = str(review.get("reviewed_at") or "")
        label = f"已完成标准原文复核（{edition}，核对人：{reviewer}，{reviewed_at}）"
    elif in_cross_check:
        badge = "cross_checked_partial"
        label = "未经标准原文复核（已通过部分独立参考实现交叉核对）"
    else:
        badge = "unverified"
        label = "未经标准原文复核（超出独立交叉核对子集，使用前请对照正式标准复核）"

    return {
        "review_badge": badge,
        "full_text_verified": in_full_review,
        "cross_checked": in_cross_check,
        "standard": str(data.get("standard") or ""),
        "standard_edition": str(review.get("standard_edition") or ""),
        "reviewer": str(review.get("reviewer") or ""),
        "reviewed_at": str(review.get("reviewed_at") or ""),
        "transfer_rules_verified": bool(review.get("transfer_rules_verified")),
        "label": label,
    }


__all__ = [
    "DEFAULT_MANIFEST_PATH",
    "REVIEW_MANIFEST_SCHEMA_VERSION",
    "REVIEW_STATUSES",
    "describe_plan_verification",
    "load_aql_review_manifest",
    "validate_review_manifest",
]
