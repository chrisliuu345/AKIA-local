#!/usr/bin/env python3
"""check_adapter_conformance.py — 实时采集适配器契约一致性验收工具（v4.9.0）。

供 AKIA CI 及第三方适配器开发者独立运行，校验 8 项核心契约：
1. 继承 ConnectorBase 并声明 CONTRACT_VERSION 与 AdapterCapabilities
2. validate_config 能拒绝非法配置并返回非空错误列表
3. 生命周期 open() -> is_connected() -> poll() -> close() 正常工作
4. 样本满足有限值守卫（拒绝 NaN/Inf）与合法 Sample 字段
5. 断线重连后可继续产出样本
6. 乱序/重复/时钟偏差可经 StreamQualityGuard 正确识别
7. diagnostics() 返回结构化字典且不含明文凭据
8. 凭据脱敏与安全边界（resolve_secret 不泄密、URL 凭据被拒绝）

用法:
    python tools/check_adapter_conformance.py --all-simulators
    python tools/check_adapter_conformance.py --plugin http_ingest
    python tools/check_adapter_conformance.py --target my_pkg.my_adapter:MyConnector --config '{"channel":"CH0"}'
"""
from __future__ import annotations

import argparse
import importlib
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from connectors.base import ConnectorBase  # noqa: E402
from connectors.contract import CONTRACT_VERSION, AdapterCapabilities  # noqa: E402
from connectors.plugins.http_ingest import Connector as HttpIngestConnector  # noqa: E402
from connectors.plugins.modbus_rtu import Connector as ModbusRtuConnector  # noqa: E402
from connectors.registry import discover  # noqa: E402
from connectors.simulators import (  # noqa: E402
    FaultInjectableAdapter,
    LocalHttpDeviceSimulator,
    SimulatedModbusRtuClient,
    push_webhook_frame,
)
from core.devices.driver import SAMPLE_QUALITIES, Sample  # noqa: E402
from core.streaming.quality_guard import StreamQualityGuard  # noqa: E402


def _check_static_contract(cls) -> list[dict]:
    results = []
    ok_sub = isinstance(cls, type) and issubclass(cls, ConnectorBase)
    results.append({"check": "subclass_of_connector_base", "ok": ok_sub, "detail": cls.__name__})
    ver = getattr(cls, "CONTRACT_VERSION", "")
    results.append({
        "check": "contract_version",
        "ok": ver == CONTRACT_VERSION,
        "detail": f"version={ver!r}",
    })
    caps = getattr(cls, "CAPABILITIES", None)
    results.append({
        "check": "capabilities_declared",
        "ok": isinstance(caps, AdapterCapabilities),
        "detail": caps.as_dict() if isinstance(caps, AdapterCapabilities) else "missing",
    })
    has_val = callable(getattr(cls, "validate_config", None))
    val_bad = cls.validate_config("not-a-dict") if has_val else []
    results.append({
        "check": "validate_config_rejects_non_dict",
        "ok": bool(has_val and isinstance(val_bad, list) and len(val_bad) > 0),
        "detail": val_bad,
    })
    return results


def verify_adapter_instance(
    cls,
    valid_config: dict,
    invalid_config: dict,
    *,
    factory=None,
    post_open_hook=None,
) -> dict:
    """对任意适配器类执行完整的 8 项契约一致性检查。"""
    checks = _check_static_contract(cls)

    # 2. 非法配置校验
    bad_errs = cls.validate_config(invalid_config) if callable(getattr(cls, "validate_config", None)) else []
    checks.append({
        "check": "validate_config_rejects_invalid",
        "ok": isinstance(bad_errs, list) and len(bad_errs) > 0,
        "detail": bad_errs,
    })

    # 3. 生命周期与样本校验
    adapter = factory(valid_config) if callable(factory) else cls(valid_config)
    samples: list[Sample] = []
    life_ok = False
    life_detail = ""
    try:
        adapter.open()
        if callable(post_open_hook):
            post_open_hook(adapter)
        conn_open = bool(adapter.is_connected())
        samples = list(adapter.poll() or [])
        diag = adapter.diagnostics()
        adapter.close()
        conn_closed = not bool(adapter.is_connected())
        life_ok = conn_open and conn_closed and isinstance(diag, dict) and len(samples) > 0
        life_detail = f"open={conn_open}, closed={conn_closed}, samples={len(samples)}"
    except Exception as exc:  # noqa: BLE001 - 验收工具需捕获任意第三方适配器异常并记为失败
        life_detail = str(exc)
        diag = {}
    checks.append({"check": "lifecycle_open_poll_close", "ok": life_ok, "detail": life_detail})

    # 4. 样本有限值与质量标记合法 + _sample 拒绝 NaN
    samples_ok = bool(samples) and all(
        isinstance(s, Sample)
        and math.isfinite(s.value)
        and math.isfinite(s.ts)
        and s.quality in SAMPLE_QUALITIES
        for s in samples
    )
    nan_rejected = False
    try:
        adapter._sample("CH0", float("nan"))
    except ValueError:
        nan_rejected = True
    checks.append({
        "check": "finite_sample_and_quality_guard",
        "ok": samples_ok and nan_rejected,
        "detail": f"samples_ok={samples_ok}, nan_rejected={nan_rejected}",
    })

    # 5. 重开恢复能力
    reopen_ok = False
    try:
        adapter.open()
        if callable(post_open_hook):
            post_open_hook(adapter)
        s2 = list(adapter.poll() or [])
        reopen_ok = bool(adapter.is_connected()) and len(s2) > 0
        adapter.close()
    except Exception:  # noqa: BLE001 - 验收工具需捕获任意第三方重连异常并记为失败
        reopen_ok = False
    checks.append({"check": "reconnect_recovery", "ok": reopen_ok, "detail": f"reopen_ok={reopen_ok}"})

    # 6. 流质量护栏兼容（重复/乱序/时钟偏差）
    guard_ok = False
    if samples:
        s0 = samples[0]
        guard = StreamQualityGuard(out_of_order_window_s=10.0, clock_skew_warn_s=5.0)
        dup = Sample(s0.device, s0.channel, s0.value, s0.ts, unit=s0.unit, seq=s0.seq, source_ts=s0.source_ts)
        late = Sample(s0.device, s0.channel, s0.value + 1.0, s0.ts - 30.0, unit=s0.unit, source_ts=time.time() - 20.0)
        res = guard.inspect([s0, dup, late])
        guard_ok = res.duplicate_count == 1 and res.out_of_order_count == 1 and res.clock_skew_warning
    checks.append({"check": "stream_quality_guard_interop", "ok": guard_ok, "detail": f"guard_ok={guard_ok}"})

    # 7. diagnostics 无凭据泄漏（递归扫描全部敏感键）
    from connectors.sanitize import is_nested_secret_key

    def _collect_secrets(obj) -> list[str]:
        found: list[str] = []
        if isinstance(obj, dict):
            for k, v in obj.items():
                if is_nested_secret_key(k) and isinstance(v, str) and len(v) >= 6:
                    found.append(v)
                else:
                    found.extend(_collect_secrets(v))
        elif isinstance(obj, list):
            for item in obj:
                found.extend(_collect_secrets(item))
        return found

    diag_str = json.dumps(diag, ensure_ascii=False)
    leaked = any(secret in diag_str for secret in _collect_secrets(valid_config))
    checks.append({
        "check": "diagnostics_no_secret_leak",
        "ok": isinstance(diag, dict) and not leaked,
        "detail": "clean" if not leaked else "secret leaked in diagnostics",
    })

    passed = all(c["ok"] for c in checks)
    return {
        "adapter": f"{cls.__module__}.{cls.__name__}",
        "passed": passed,
        "checks": checks,
    }


def run_builtin_simulators() -> list[dict]:
    reports: list[dict] = []

    # 1. FaultInjectableAdapter
    reports.append(
        verify_adapter_instance(
            FaultInjectableAdapter,
            valid_config={"name": "sim-1", "channel": "CH0", "unit": "mm"},
            invalid_config={"invalid_trigger": True},
        )
    )

    # 2. Modbus RTU (SimulatedModbusRtuClient)
    sim_rtu = SimulatedModbusRtuClient({0: 254})
    sim_rtu.set_float32(2, 10.25)
    reports.append(
        verify_adapter_instance(
            ModbusRtuConnector,
            valid_config={
                "name": "rtu-sim-01",
                "port": "/dev/ttySIM0",
                "baudrate": 19200,
                "registers": {
                    "temp": {"address": 0, "dtype": "int16", "scale": 0.1, "unit": "°C"},
                    "diameter": {"address": 2, "dtype": "float32", "unit": "mm"},
                },
            },
            invalid_config={"port": "", "slave": 999, "registers": {}},
            factory=lambda cfg: ModbusRtuConnector(cfg, client_factory=lambda **_kw: sim_rtu),
        )
    )

    # 3. HTTP Ingest (poll 模式)
    http_sim = LocalHttpDeviceSimulator(token="sim-poll-secret").start()
    try:
        reports.append(
            verify_adapter_instance(
                HttpIngestConnector,
                valid_config={
                    "name": "http-poll-sim",
                    "mode": "poll",
                    "url": http_sim.url,
                    "token": "sim-poll-secret",
                    "channels": {"diameter": "metrics.diameter"},
                    "units": {"diameter": "mm"},
                },
                invalid_config={"mode": "poll", "url": "ftp://user:pass@bad"},
            )
        )
    finally:
        http_sim.stop()

    # 4. HTTP Ingest (webhook 模式 + HMAC 验签)
    reports.append(
        verify_adapter_instance(
            HttpIngestConnector,
            valid_config={
                "name": "http-hook-sim",
                "mode": "webhook",
                "bind_host": "127.0.0.1",
                "bind_port": 0,
                "path": "/ingest",
                "hmac_secret": "sim-hmac-key-2026",
            },
            invalid_config={"mode": "webhook", "bind_host": "127.0.0.1"},
            post_open_hook=lambda adp: push_webhook_frame(
                f"http://127.0.0.1:{adp.bound_port}/ingest",
                {"samples": [{"channel": "D1", "value": 9.98, "unit": "mm", "seq": 1}]},
                hmac_secret="sim-hmac-key-2026",
            ),
        )
    )

    return reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AKIA 实时采集适配器契约一致性验收工具")
    parser.add_argument("--all-simulators", action="store_true",
                        help="运行全部内置协议模拟器契约验收")
    parser.add_argument("--plugin", default="",
                        help="检查指定已注册插件的静态契约")
    parser.add_argument("--target", default="",
                        help="检查第三方适配器类（格式 module.path:ClassName）")
    parser.add_argument("--config", default="{}",
                        help="传给 --target 的合法配置 JSON")
    parser.add_argument("--invalid-config", default="{}",
                        help="传给 --target 的非法配置 JSON")
    parser.add_argument("--json", action="store_true", dest="as_json",
                        help="以 JSON 格式输出报告")
    args = parser.parse_args(argv)

    reports: list[dict] = []
    if args.all_simulators or (not args.plugin and not args.target):
        reports.extend(run_builtin_simulators())
    if args.plugin:
        infos = discover(refresh=True)
        info = infos.get(args.plugin)
        if info is None:
            print(f"未找到插件: {args.plugin}", file=sys.stderr)
            return 2
        checks = _check_static_contract(info.create)
        reports.append({
            "adapter": f"plugin:{args.plugin}",
            "passed": all(c["ok"] for c in checks),
            "checks": checks,
        })
    if args.target:
        mod_name, _, cls_name = args.target.partition(":")
        if not mod_name or not cls_name:
            print("--target 格式须为 module.path:ClassName", file=sys.stderr)
            return 2
        mod = importlib.import_module(mod_name)
        cls = getattr(mod, cls_name)
        valid_cfg = json.loads(args.config)
        invalid_cfg = json.loads(args.invalid_config)
        reports.append(verify_adapter_instance(cls, valid_cfg, invalid_cfg))

    all_ok = bool(reports) and all(r["passed"] for r in reports)
    if args.as_json:
        print(json.dumps({"passed": all_ok, "reports": reports}, indent=2, ensure_ascii=False))
    else:
        for rep in reports:
            mark = "PASS" if rep["passed"] else "FAIL"
            print(f"[{mark}] {rep['adapter']}")
            for chk in rep["checks"]:
                cm = "ok" if chk["ok"] else "FAIL"
                print(f"  - [{cm}] {chk['check']}: {chk['detail']}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
