"""量具门禁纯逻辑与不变量测试（v4.8.0）。"""

import pandas as pd
import pytest

from analysis.capability.normal_cap import analyze as normal_capability
from core.evidence import ConclusionCredential, credential_trace_code, make_credential
from core.gauge_gate import (
    RELEASE_BASIS_ALLOWED,
    RELEASE_BASIS_REVIEW_ONLY,
    GaugeGateConfig,
    evaluate_gauge_gate,
    extract_msa_metrics,
)


def _bundle(*, grr_tv=None, grr_tol=None, ndc=None, acceptance="", online_state=""):
    msa = {}
    if any(v is not None and v != "" for v in (grr_tv, grr_tol, ndc, acceptance)):
        msa = {
            "grr_pct_tv": grr_tv,
            "grr_pct_tol": grr_tol,
            "ndc": ndc,
            "acceptance_status": acceptance,
        }
    return {
        "characteristic_id": "QC-001",
        "msa_record_id": "STD-MSA-1" if msa else "",
        "msa_conclusion": msa,
        "gauge_id": "G1:ch1",
        "online_gauge": {"gauge_id": "G1:ch1", "state": online_state} if online_state else {},
    }


class TestGaugeGateEvaluation:
    def test_pass_when_within_acceptable_thresholds(self):
        ev = evaluate_gauge_gate(_bundle(grr_tv=8.2, ndc=8, acceptance="acceptable"))
        assert ev.status == "pass"
        assert ev.release_eligible is True
        assert ev.release_basis == RELEASE_BASIS_ALLOWED
        assert ev.degraded_reasons == ()

    def test_marginal_allows_release_with_warning(self):
        ev = evaluate_gauge_gate(_bundle(grr_tv=18.5, ndc=6, acceptance="marginal"))
        assert ev.status == "marginal"
        assert ev.release_eligible is True
        assert len(ev.warnings) == 1

    def test_degraded_blocks_release_when_grr_or_ndc_fails(self):
        ev = evaluate_gauge_gate(_bundle(grr_tv=34.2, ndc=3, acceptance="unacceptable"))
        assert ev.status == "degraded"
        assert ev.release_eligible is False
        assert ev.release_basis == RELEASE_BASIS_REVIEW_ONLY
        assert any("34.20%" in r for r in ev.degraded_reasons)
        assert any("ndc=3" in r for r in ev.degraded_reasons)

    def test_online_drift_blocks_release_when_enabled(self):
        ev = evaluate_gauge_gate(_bundle(grr_tv=7.0, ndc=9, online_state="drift"))
        assert ev.status == "degraded"
        assert ev.release_eligible is False
        assert any("drift" in r for r in ev.degraded_reasons)

        relaxed = GaugeGateConfig(block_on_online_drift=False)
        ev2 = evaluate_gauge_gate(
            _bundle(grr_tv=7.0, ndc=9, online_state="drift"), config=relaxed
        )
        assert ev2.release_eligible is True
        assert ev2.status == "marginal"

    def test_unverified_default_allows_offline_and_strict_blocks(self):
        ev_default = evaluate_gauge_gate(_bundle())
        assert ev_default.status == "unverified"
        assert ev_default.release_eligible is True

        strict = GaugeGateConfig(require_msa_for_release=True)
        ev_strict = evaluate_gauge_gate(_bundle(), config=strict)
        assert ev_strict.status == "degraded"
        assert ev_strict.release_eligible is False
        assert ev_strict.degraded_reasons

    def test_custom_thresholds_override_defaults(self):
        cfg = GaugeGateConfig(grr_acceptable_pct=5.0, grr_release_max_pct=20.0, ndc_min=6)
        ev = evaluate_gauge_gate(_bundle(grr_tv=22.0, ndc=7), config=cfg)
        assert ev.release_eligible is False
        assert ev.thresholds["grr_release_max_pct"] == 20.0

    def test_gate_never_alters_capability_calculation_and_marks_credential(self):
        data = pd.Series([10.01, 9.99, 10.00, 10.02, 9.98, 10.00, 10.01, 9.99, 10.00, 10.01])
        baseline = normal_capability(data.to_numpy(), usl=10.1, lsl=9.9)
        ev = evaluate_gauge_gate(_bundle(grr_tv=38.0, ndc=2))
        after = normal_capability(data.to_numpy(), usl=10.1, lsl=9.9)
        assert baseline["capability"]["cpk"] == after["capability"]["cpk"]
        assert ev.release_eligible is False

        df = pd.DataFrame({"x": data})
        cred_ok = make_credential("capability@1", {"usl": 10.1, "lsl": 9.9}, df)
        cred_deg = make_credential(
            "capability@1",
            {"usl": 10.1, "lsl": 9.9},
            df,
            release_eligible=ev.release_eligible,
            degraded_reasons=ev.degraded_reasons,
            gauge_gate=ev.to_dict(),
        )
        assert cred_deg.release_eligible is False
        assert cred_deg.degraded_reasons
        assert credential_trace_code([cred_ok]) != credential_trace_code([cred_deg])
        restored = ConclusionCredential.from_dict(cred_deg.to_dict())
        assert restored.release_eligible is False
        assert restored.degraded_reasons == cred_deg.degraded_reasons

    def test_credential_rejects_degraded_without_reason(self):
        with pytest.raises(ValueError, match="degraded_reasons"):
            make_credential("cap@1", release_eligible=False, degraded_reasons=[])

    def test_extract_msa_metrics(self):
        metrics = extract_msa_metrics({
            "analysis_type": "量具R&R (交叉)",
            "percentages": {"grr_pct_tv": 24.6, "grr_pct_tol": 19.1},
            "ndc": 5,
            "acceptance": {"status": "marginal", "message": "有条件接受"},
        })
        assert metrics["grr_pct_tv"] == 24.6
        assert metrics["grr_pct_tol"] == 19.1
        assert metrics["ndc"] == 5
        assert metrics["acceptance_status"] == "marginal"
