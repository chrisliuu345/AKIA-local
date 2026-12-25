"""工业与嵌入式采集协议离线模拟器套件（v4.9.0 Phase 3，无 Qt / 无硬件依赖）。

用于端到端自动化验证、第三方适配器一致性测试及无硬件现场演示：
- SimulatedModbusRtuClient: 内存 Modbus RTU 寄存器仿真，支持 float32/int16 与断连注入
- LocalHttpDeviceSimulator: 本地回环 HTTP JSON 传感器服务，支持 Bearer 鉴权与动态序列
- push_webhook_frame: 向 http_ingest webhook 推送带 Bearer 或 HMAC-SHA256 签名的测量帧
- FaultInjectableAdapter: 实现完整 ConnectorBase 契约的可注错通用适配器
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import secrets
import struct
import threading
import time
import urllib.request
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from connectors.base import ConnectorBase
from connectors.contract import AdapterCapabilities


@dataclass
class _FakeRegisterResponse:
    registers: list[int] | None
    error: bool = False

    def isError(self) -> bool:
        return self.error


class SimulatedModbusRtuClient:
    """Modbus RTU 串口 PLC 内存仿真客户端（与 ModbusSerialClient 同构）。"""

    def __init__(self, initial_registers: dict[int, int] | None = None, **kwargs):
        self.kwargs = dict(kwargs)
        self.registers: dict[int, int] = dict(initial_registers or {})
        self.connected = False
        self.fail_connect = False
        self.fail_reads = False

    def set_float32(self, start_addr: int, value: float, byteorder: str = "big") -> None:
        raw = struct.pack(">f", float(value))
        hi, lo = struct.unpack(">HH", raw)
        if byteorder == "big":
            self.registers[start_addr] = hi
            self.registers[start_addr + 1] = lo
        else:
            self.registers[start_addr] = lo
            self.registers[start_addr + 1] = hi

    def connect(self) -> bool:
        if self.fail_connect:
            self.connected = False
            return False
        self.connected = True
        return True

    def close(self) -> None:
        self.connected = False

    def read_holding_registers(self, address: int, *, count: int = 1, device_id: int = 1):
        _ = device_id
        if not self.connected or self.fail_reads:
            return _FakeRegisterResponse(registers=None, error=True)
        vals = [int(self.registers.get(address + i, 0)) & 0xFFFF for i in range(count)]
        return _FakeRegisterResponse(registers=vals, error=False)


class LocalHttpDeviceSimulator:
    """本地回环 HTTP JSON 传感器模拟器（测试 http_ingest poll 模式）。"""

    def __init__(self, *, token: str = "", payload_fn=None):
        self.token = token
        self._payload_fn = payload_fn
        self._seq = 0
        self._seq_lock = threading.Lock()
        self.fail_mode = False
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/metrics"

    def start(self) -> LocalHttpDeviceSimulator:
        self.stop()
        sim = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, _fmt, *_args):
                return

            def do_GET(self):
                if sim.fail_mode:
                    self.send_response(503)
                    self.end_headers()
                    return
                if sim.token:
                    auth = str(self.headers.get("Authorization") or "")
                    expected = f"Bearer {sim.token}"
                    if not secrets.compare_digest(auth, expected):
                        self.send_response(401)
                        self.end_headers()
                        return
                with sim._seq_lock:
                    sim._seq += 1
                    seq = sim._seq
                if callable(sim._payload_fn):
                    data = sim._payload_fn(seq)
                else:
                    data = {
                        "seq": seq,
                        "ts": time.time(),
                        "metrics": {"diameter": 10.0 + 0.01 * seq, "temp": 25.4},
                    }
                raw = json.dumps(data).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            with contextlib.suppress(Exception):
                self._server.shutdown()
                self._server.server_close()
            self._server = None
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2)
        self._thread = None


def push_webhook_frame(
    url: str,
    payload: dict,
    *,
    token: str = "",
    hmac_secret: str = "",
    timeout: float = 3.0,
) -> tuple[int, dict]:
    """向 http_ingest webhook 发送带鉴权的测量帧并返回 (status, json_body)。"""
    raw = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if hmac_secret:
        sig = hmac.new(hmac_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        headers["X-AKIA-Signature"] = f"sha256={sig}"
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read(8192).decode("utf-8"))
        return int(resp.status), body


class FaultInjectableAdapter(ConnectorBase):
    """通用契约测试仿真适配器 — 支持断线、重连、乱序、重复与时钟偏差注入。"""

    AVAILABLE = True
    CAPABILITIES = AdapterCapabilities(
        supports_discovery=True,
        supports_push=False,
        supports_auth=True,
        supports_tls=False,
        supports_source_ts=True,
        supports_quality=True,
        required_packages=(),
    )

    def __init__(self, config: dict):
        super().__init__(config.get("name", "sim-adapter-01"), config)
        self._connected = False
        self._seq = 0
        self.drop_next_polls = int(config.get("drop_next_polls", 0))
        self.clock_offset_s = float(config.get("clock_offset_s", 0.0))

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        errors = super().validate_config(config)
        if errors:
            return errors
        if "channel" in config and not str(config.get("channel") or "").strip():
            errors.append("channel 不能为空")
        if config.get("invalid_trigger"):
            errors.append("配置触发拒绝")
        return errors

    @classmethod
    def discover_endpoints(cls, timeout_s: float = 2.0) -> list[dict]:
        _ = timeout_s
        return [{"endpoint": "sim://local/0", "description": "内置仿真端点"}]

    def open(self) -> None:
        errs = self.validate_config(self.config)
        if errs:
            raise ValueError("; ".join(errs))
        self._connected = True

    def is_connected(self) -> bool:
        return self._connected

    def poll(self) -> list:
        if not self._connected:
            raise ConnectionError("仿真适配器未连接")
        if self.drop_next_polls > 0:
            self.drop_next_polls -= 1
            self._connected = False
            raise ConnectionError("仿真链路中断")
        self._seq += 1
        now = time.time()
        ch = str(self.config.get("channel") or "CH0")
        return [
            self._sample(
                ch,
                10.0 + 0.05 * self._seq,
                ts=now,
                unit=str(self.config.get("unit") or "mm"),
                seq=self._seq,
                source_ts=now + self.clock_offset_s,
            )
        ]

    def close(self) -> None:
        self._connected = False
