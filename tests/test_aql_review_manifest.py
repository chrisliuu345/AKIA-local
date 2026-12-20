"""ISO 2859-1 / GB/T 2828.1 抽样标准复核清单与状态标注测试（v4.8.0）。"""

from copy import deepcopy

from core.sampling_engine import _AQL_VALS, _INSPECTION_NAMES, _LEVEL_KEYS
from core.sampling_review import (
    describe_plan_verification,
    load_aql_review_manifest,
    validate_review_manifest,
)


class TestAQLReviewManifest:
    def test_shipped_manifest_is_valid(self):
        manifest = load_aql_review_manifest()
        assert validate_review_manifest(manifest) == []
        # 未完成标准原文逐格复核时，strict 模式必须报错提示
        strict_errors = validate_review_manifest(manifest, strict_full_review=True)
        assert strict_errors

    def test_plan_verification_distinguishes_cross_checked_and_unverified(self):
        manifest = load_aql_review_manifest()
        # 正常检验 + 水平 II + AQL 1.5 在 MIT 交叉核对子集内
        in_subset = describe_plan_verification(1.5, "II", "normal", manifest=manifest)
        assert in_subset["review_badge"] == "cross_checked_partial"
        assert in_subset["full_text_verified"] is False
        assert in_subset["cross_checked"] is True
        assert "未经标准原文复核" in in_subset["label"]

        # 特殊水平 S-2 或加严表超出 96 格交叉核对子集
        special = describe_plan_verification(1.5, "S-2", "normal", manifest=manifest)
        assert special["review_badge"] == "unverified"
        assert special["cross_checked"] is False

        tightened = describe_plan_verification(1.5, "II", "tightened", manifest=manifest)
        assert tightened["review_badge"] == "unverified"

    def test_rejects_incomplete_verified_claim(self):
        manifest = deepcopy(load_aql_review_manifest())
        manifest["full_text_review"]["status"] = "verified"
        errors = validate_review_manifest(manifest)
        assert any("reviewer" in e for e in errors)
        assert any("21 列 AQL" in e for e in errors)
        assert any("transfer_rules_verified" in e for e in errors)

    def test_accepts_complete_verified_manifest_in_strict_mode(self):
        manifest = deepcopy(load_aql_review_manifest())
        manifest["full_text_review"].update({
            "status": "verified",
            "standard_edition": "ISO 2859-1:1999",
            "reviewer": "QA Reviewer",
            "reviewed_at": "2026-12-20",
            "verified_tables": list(_INSPECTION_NAMES),
            "verified_aql_columns": list(_AQL_VALS),
            "verified_levels": list(_LEVEL_KEYS),
            "transfer_rules_verified": True,
        })
        assert validate_review_manifest(manifest, strict_full_review=True) == []
        info = describe_plan_verification(0.01, "S-1", "reduced", manifest=manifest)
        assert info["review_badge"] == "verified_full_text"
        assert info["full_text_verified"] is True
        assert "QA Reviewer" in info["label"]
