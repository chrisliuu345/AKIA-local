"""v4.9.0 Phase 3 适配器一致性验收工具测试（覆盖内置与第三方适配器）。"""
from __future__ import annotations

import json
import subprocess
import sys

from connectors.base import ConnectorBase
from connectors.contract import AdapterCapabilities
from tools.check_adapter_conformance import main as conformance_main
from tools.check_adapter_conformance import verify_adapter_instance


def test_conformance_tool_passes_all_builtin_simulators(capsys):
    rc = conformance_main(["--all-simulators", "--json"])
    out = capsys.readouterr().out
    data = json.loads(out)
    assert rc == 0
    assert data["passed"] is True
    assert len(data["reports"]) == 4


def test_conformance_tool_detects_broken_adapter():
    class _BrokenAdapter(ConnectorBase):
        CAPABILITIES = AdapterCapabilities()

        def open(self) -> None:
            pass

        def poll(self) -> list:
            return []  # 始终无样本，违反契约

        def close(self) -> None:
            pass

    rep = verify_adapter_instance(_BrokenAdapter, {}, {})
    assert rep["passed"] is False
    failed_names = {c["check"] for c in rep["checks"] if not c["ok"]}
    assert "validate_config_rejects_invalid" in failed_names
    assert "lifecycle_open_poll_close" in failed_names


def test_conformance_cli_validates_external_third_party_adapter(tmp_path):
    mod_file = tmp_path / "third_party_sensor.py"
    mod_file.write_text(
        """
import time
from connectors.base import ConnectorBase
from connectors.contract import AdapterCapabilities

class ThirdPartySensor(ConnectorBase):
    CAPABILITIES = AdapterCapabilities(supports_source_ts=True, supports_quality=True)

    def __init__(self, config: dict):
        super().__init__(config.get("name", "tp-1"), config)
        self._open = False
        self._seq = 0

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        errs = super().validate_config(config)
        if errs:
            return errs
        if not config.get("channel"):
            errs.append("missing channel")
        return errs

    def open(self) -> None:
        errs = self.validate_config(self.config)
        if errs:
            raise ValueError("; ".join(errs))
        self._open = True

    def is_connected(self) -> bool:
        return self._open

    def poll(self) -> list:
        self._seq += 1
        now = time.time()
        return [self._sample(self.config["channel"], 42.0 + self._seq, ts=now, unit="N", seq=self._seq, source_ts=now)]

    def close(self) -> None:
        self._open = False
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "tools/check_adapter_conformance.py",
            "--target",
            "third_party_sensor:ThirdPartySensor",
            "--config",
            '{"name":"tp-01","channel":"force"}',
            "--invalid-config",
            "{}",
            "--json",
        ],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(tmp_path)},
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    rep = json.loads(proc.stdout)
    assert rep["passed"] is True
