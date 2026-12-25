"""HTTP 轮询与安全本地 Webhook 边缘推送连接器（v4.9.0，纯 Python stdlib）。

覆盖 ESP32 / 树莓派 / 工业网关 / REST 传感器与边缘视觉盒子接入：
- mode="poll": 周期拉取 HTTP(S) JSON 端点，支持 Bearer/自定义 Header 鉴权（经 secret_ref）
  与点分路径映射（如 {"diameter": "metrics.diameter"}）。
- mode="webhook": 启动轻量本地 HTTP POST 接收器（默认仅监听 127.0.0.1），
  强制要求 Bearer Token 或 HMAC-SHA256 签名（X-AKIA-Signature: sha256=<hex>），
  提供请求体上限与有界内存缓冲队列（满时丢弃最旧并计数）。
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import json
import math
import secrets
import socket
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from connectors.base import ConnectorBase
from connectors.contract import (
    AdapterCapabilities,
    validate_port,
    validate_timeout,
    validate_url,
)
from core.devices.driver import SAMPLE_QUALITIES

PLUGIN = {
    "name": "http_ingest",
    "category": "edge",
    "description": "HTTP 轮询 / 安全 Webhook 边缘推送（网关、嵌入式与 REST 传感器）",
    "install_hint": "内置标准库实现，无需额外依赖",
}

AVAILABLE = True

_MAX_BODY_BYTES = 65_536
_MAX_CHANNELS_PER_FRAME = 256
_MAX_CHANNEL_NAME_LEN = 128
_WEBHOOK_MAX_CONCURRENT = 16
_WEBHOOK_MAX_CONCURRENT_LIMIT = 128
_WEBHOOK_MAX_QUEUE_MIN = 16
_WEBHOOK_MAX_QUEUE_LIMIT = 100_000
_WEBHOOK_SOCKET_TIMEOUT_S = 5.0
_VALID_MODES = ("poll", "webhook")
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _normalize_quality(raw_quality) -> str:
    """归一化质量标记；非法值降级为 uncertain，避免静默丢弃有效测量值。"""
    if raw_quality is None or raw_quality == "":
        return "good"
    q = str(raw_quality).strip().lower()
    return q if q in SAMPLE_QUALITIES else "uncertain"


def _is_strict_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_ipv6_host(host: str) -> bool:
    norm = host.strip().strip("[]")
    try:
        return isinstance(ipaddress.ip_address(norm), ipaddress.IPv6Address)
    except ValueError:
        return False


def _extract_path(obj, path: str):
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


class Connector(ConnectorBase):
    AVAILABLE = True
    CAPABILITIES = AdapterCapabilities(
        supports_discovery=False,
        supports_push=True,
        supports_auth=True,
        supports_tls=True,
        supports_source_ts=True,
        supports_quality=True,
        required_packages=(),
        install_hint="",
    )

    def __init__(self, config: dict):
        super().__init__(config.get("name", "edge-http-01"), config)
        self._mode = str(self.config.get("mode") or "poll").strip().lower()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._bound_port: int | None = None
        self._lock = threading.Lock()
        max_q_raw = self.config.get("max_queue_size", 4096)
        max_q = int(max_q_raw) if _is_strict_int(max_q_raw) else 4096
        max_q = min(_WEBHOOK_MAX_QUEUE_LIMIT, max(_WEBHOOK_MAX_QUEUE_MIN, max_q))
        self._queue: deque = deque(maxlen=max_q)
        self._dropped_overflow = 0
        self._opened = False
        self._connected = False

    @property
    def bound_port(self) -> int | None:
        return self._bound_port

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        errors = super().validate_config(config)
        if errors:
            return errors
        mode = str(config.get("mode") or "poll").strip().lower()
        if mode not in _VALID_MODES:
            errors.append(f"http_ingest mode 仅支持 {list(_VALID_MODES)}，收到 {mode!r}")
            return errors
        if mode == "poll":
            errors.extend(
                validate_url(
                    str(config.get("url") or ""),
                    allowed_schemes=("http", "https"),
                    field_name="url",
                )
            )
            t_err = validate_timeout(config.get("timeout", 3.0))
            if t_err:
                errors.append(t_err)
            channels = config.get("channels")
            if channels is not None and not isinstance(channels, dict):
                errors.append("channels 必须为 {通道名: JSON键路径} 字典")
            units = config.get("units")
            if units is not None and not isinstance(units, dict):
                errors.append("units 必须为 {通道名: 单位} 字典")
        else:
            bind_host = str(config.get("bind_host") or "127.0.0.1").strip()
            norm_host = bind_host.lower().strip("[]")
            if not bind_host:
                errors.append("webhook 模式缺少 bind_host")
            elif norm_host not in _LOOPBACK_HOSTS and not config.get("allow_non_loopback", False):
                errors.append(
                    f"webhook 默认仅允许监听回环地址，非回环绑定 ({bind_host}) 须显式设置 allow_non_loopback=True"
                )
            port = config.get("bind_port", 0)
            if isinstance(port, bool):
                errors.append("bind_port 必须为整数（不得为 bool）")
            elif str(port).strip() != "0":
                p_err = validate_port(port, "bind_port")
                if p_err:
                    errors.append(p_err)
            if "max_queue_size" in config and config["max_queue_size"] is not None:
                mq = config["max_queue_size"]
                if not _is_strict_int(mq) or not (_WEBHOOK_MAX_QUEUE_MIN <= mq <= _WEBHOOK_MAX_QUEUE_LIMIT):
                    errors.append(
                        f"max_queue_size 须为 {_WEBHOOK_MAX_QUEUE_MIN}..{_WEBHOOK_MAX_QUEUE_LIMIT} 的整数"
                    )
            if "max_concurrent_requests" in config and config["max_concurrent_requests"] is not None:
                mc = config["max_concurrent_requests"]
                if not _is_strict_int(mc) or not (1 <= mc <= _WEBHOOK_MAX_CONCURRENT_LIMIT):
                    errors.append(
                        f"max_concurrent_requests 须为 1..{_WEBHOOK_MAX_CONCURRENT_LIMIT} 的整数"
                    )
            units = config.get("units")
            if units is not None and not isinstance(units, dict):
                errors.append("units 必须为 {通道名: 单位} 字典")
            has_auth = bool(
                config.get("token")
                or config.get("token_enc")
                or config.get("hmac_secret")
                or config.get("hmac_secret_enc")
                or (isinstance(config.get("secret_refs"), dict) and (
                    config["secret_refs"].get("token") or config["secret_refs"].get("hmac_secret")
                ))
            )
            if not has_auth:
                errors.append(
                    "webhook 模式必须配置鉴权凭据（token / hmac_secret 或对应 secret_refs）"
                )
        return errors

    def open(self) -> None:
        errors = self.validate_config(self.config)
        if errors:
            raise ValueError("; ".join(errors))
        self.close()
        if self._mode == "poll":
            self._opened = True
            self._connected = True
            return
        self._start_webhook_server()
        self._opened = True
        self._connected = True

    def is_connected(self) -> bool:
        if self._mode == "webhook":
            return bool(self._opened and self._connected and self._thread and self._thread.is_alive())
        return bool(self._opened and self._connected)

    def diagnostics(self) -> dict:
        data = super().diagnostics()
        data["mode"] = self._mode
        if self._mode == "webhook":
            data["bound_port"] = self._bound_port
            with self._lock:
                data["queued"] = len(self._queue)
                data["queue_dropped"] = self._dropped_overflow
        return data

    def _start_webhook_server(self) -> None:
        host = str(self.config.get("bind_host") or "127.0.0.1").strip()
        port = int(self.config.get("bind_port", 0))
        expected_path = str(self.config.get("path") or "/ingest").strip() or "/ingest"
        expected_token = self.resolve_secret("token", "")
        hmac_secret = self.resolve_secret("hmac_secret", "")
        if not expected_token and not hmac_secret:
            raise ValueError("webhook 模式缺少可用鉴权令牌或 HMAC 密钥")

        connector = self
        sem = threading.Semaphore(
            max(1, int(self.config.get("max_concurrent_requests", _WEBHOOK_MAX_CONCURRENT)))
        )

        class _Handler(BaseHTTPRequestHandler):
            def setup(self):
                self.request.settimeout(_WEBHOOK_SOCKET_TIMEOUT_S)
                super().setup()

            def log_message(self, _fmt, *_args):
                return

            def do_POST(self):
                if not sem.acquire(blocking=False):
                    self.send_response(503)
                    self.end_headers()
                    return
                try:
                    req_path = self.path.split("?", 1)[0]
                    if req_path != expected_path:
                        self.send_response(404)
                        self.end_headers()
                        return
                    raw_cl = self.headers.get("Content-Length")
                    if raw_cl is None:
                        self.send_response(400)
                        self.end_headers()
                        return
                    try:
                        content_len = int(raw_cl)
                    except ValueError:
                        self.send_response(400)
                        self.end_headers()
                        return
                    if content_len <= 0:
                        self.send_response(400)
                        self.end_headers()
                        return
                    if content_len > _MAX_BODY_BYTES:
                        self.send_response(413)
                        self.end_headers()
                        return
                    raw = self.rfile.read(content_len)
                    if not connector._verify_webhook_auth(self.headers, raw, expected_token, hmac_secret):
                        self.send_response(401)
                        self.end_headers()
                        return
                    try:
                        payload = json.loads(raw.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        self.send_response(400)
                        self.end_headers()
                        return
                    accepted = connector._enqueue_payload(payload)
                    body = json.dumps({"ok": True, "accepted": accepted}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                finally:
                    sem.release()

        bind_addr = host.strip("[]")
        if _is_ipv6_host(bind_addr):
            class _IPv6Server(ThreadingHTTPServer):
                address_family = socket.AF_INET6

            server = _IPv6Server((bind_addr, port), _Handler)
        else:
            server = ThreadingHTTPServer((bind_addr, port), _Handler)
        self._server = server
        self._bound_port = int(server.server_address[1])
        self._thread = threading.Thread(
            target=server.serve_forever, daemon=True, name=f"http-ingest-{self.name}"
        )
        self._thread.start()

    @staticmethod
    def _verify_webhook_auth(headers, raw: bytes, expected_token: str, hmac_secret: str) -> bool:
        """校验 Webhook 鉴权：同时配置 token 与 hmac_secret 时要求双因子均通过。"""
        if not expected_token and not hmac_secret:
            return False
        if expected_token:
            auth = str(headers.get("Authorization") or "")
            if not auth.lower().startswith("bearer "):
                return False
            supplied = auth[7:].strip()
            if not (supplied and secrets.compare_digest(supplied, expected_token)):
                return False
        if hmac_secret:
            sig = str(headers.get("X-AKIA-Signature") or "").strip()
            if not sig.lower().startswith("sha256="):
                return False
            digest = hmac.new(
                hmac_secret.encode("utf-8"), raw, hashlib.sha256
            ).hexdigest()
            if not secrets.compare_digest(sig[7:].lower(), digest):
                return False
        return True

    def _parse_payload(self, payload) -> list:
        samples = []
        now = time.time()
        items = payload.get("samples") if isinstance(payload, dict) and isinstance(payload.get("samples"), list) else None
        if items is not None:
            for item in items[:_MAX_CHANNELS_PER_FRAME]:
                if not isinstance(item, dict):
                    continue
                ch = str(item.get("channel") or item.get("ch") or "").strip()[:_MAX_CHANNEL_NAME_LEN]
                if not ch or "value" not in item:
                    continue
                raw_val = item["value"]
                if isinstance(raw_val, bool):
                    continue
                try:
                    val = float(raw_val)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(val):
                    continue
                src_f = None
                src_ts = item.get("source_ts", item.get("ts"))
                if src_ts is not None and not isinstance(src_ts, bool):
                    with contextlib.suppress(TypeError, ValueError):
                        cand = float(src_ts)
                        if math.isfinite(cand):
                            src_f = cand
                seq = None
                seq_raw = item.get("seq")
                if seq_raw is not None and not isinstance(seq_raw, bool):
                    with contextlib.suppress(TypeError, ValueError):
                        seq = int(seq_raw)
                unit = str(item.get("unit") or "")[:32]
                quality = _normalize_quality(item.get("quality"))
                samples.append(
                    self._sample(
                        ch,
                        val,
                        ts=now,
                        unit=unit,
                        quality=quality,
                        seq=seq,
                        source_ts=src_f,
                    )
                )
            return samples

        if not isinstance(payload, dict):
            return []
        channels = self.config.get("channels") or {}
        src_ts_key = str(self.config.get("source_ts_key") or "ts")
        src_raw = _extract_path(payload, src_ts_key)
        src_f = None
        if src_raw is not None and not isinstance(src_raw, bool):
            with contextlib.suppress(TypeError, ValueError):
                cand = float(src_raw)
                if math.isfinite(cand):
                    src_f = cand
        seq_raw = payload.get("seq")
        seq = None
        if seq_raw is not None and not isinstance(seq_raw, bool):
            with contextlib.suppress(TypeError, ValueError):
                seq = int(seq_raw)
        units = self.config.get("units") or {}
        frame_quality = _normalize_quality(payload.get("quality"))
        if channels:
            iterable = [(ch, _extract_path(payload, path)) for ch, path in channels.items()]
        else:
            iterable = [
                (k, v) for k, v in payload.items()
                if k not in ("ts", "source_ts", "seq", "unit", "quality", "device")
                and isinstance(v, (int, float))
                and not isinstance(v, bool)
            ]
        for ch, raw_v in iterable[:_MAX_CHANNELS_PER_FRAME]:
            if raw_v is None or isinstance(raw_v, bool):
                continue
            ch_name = str(ch).strip()[:_MAX_CHANNEL_NAME_LEN]
            if not ch_name:
                continue
            with contextlib.suppress(TypeError, ValueError):
                val = float(raw_v)
                if not math.isfinite(val):
                    continue
                unit = str(units.get(ch) or payload.get("unit") or "")[:32]
                samples.append(
                    self._sample(
                        ch_name,
                        val,
                        ts=now,
                        unit=unit,
                        quality=frame_quality,
                        seq=seq,
                        source_ts=src_f,
                    )
                )
        return samples

    def _enqueue_payload(self, payload) -> int:
        parsed = self._parse_payload(payload)
        if not parsed:
            return 0
        with self._lock:
            for sample in parsed:
                if len(self._queue) >= self._queue.maxlen:
                    self._dropped_overflow += 1
                self._queue.append(sample)
        return len(parsed)

    def poll(self) -> list:
        if self._mode == "webhook":
            if not self.is_connected():
                raise ConnectionError("HTTP Webhook 接收器未启动")
            with self._lock:
                out = list(self._queue)
                self._queue.clear()
            return out

        if not self._opened:
            raise ConnectionError("HTTP 轮询连接器未打开或已关闭")
        url = str(self.config.get("url") or "").strip()
        timeout = float(self.config.get("timeout", 3.0))
        headers = {"Accept": "application/json"}
        token = self.resolve_secret("token", "")
        if token:
            header_name = str(self.config.get("auth_header") or "Authorization").strip()
            prefix = str(self.config.get("auth_prefix", "Bearer ")).strip()
            headers[header_name] = f"{prefix} {token}".strip() if prefix else token
        from connectors.sanitize import urlopen_no_redirect

        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urlopen_no_redirect(req, timeout=timeout) as resp:
                final_url = resp.geturl() if hasattr(resp, "geturl") else url
                errs = validate_url(final_url, allowed_schemes=("http", "https"), field_name="url")
                if errs:
                    raise ConnectionError("; ".join(errs))
                raw = resp.read(_MAX_BODY_BYTES + 1)
        except Exception as exc:
            self._connected = False
            raise ConnectionError(f"HTTP 轮询失败: {exc}") from exc
        if len(raw) > _MAX_BODY_BYTES:
            self._connected = False
            raise ConnectionError("HTTP 响应超过最大字节上限 64KB")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            self._connected = False
            raise ConnectionError(f"HTTP 响应不是合法 JSON: {exc}") from exc
        self._connected = True
        return self._parse_payload(payload)

    def close(self) -> None:
        self._opened = False
        self._connected = False
        if self._server is not None:
            server = self._server
            self._server = None
            with contextlib.suppress(Exception):
                server.shutdown()
            with contextlib.suppress(Exception):
                server.server_close()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2)
        self._thread = None
        self._bound_port = None
