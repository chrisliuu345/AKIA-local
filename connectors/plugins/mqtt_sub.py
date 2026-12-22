"""MQTT 订阅连接器 — ESP32 / Arduino Opta / RPi 统一接入。

config:
    broker: str   必填 (如 192.168.1.10)
    port: int     默认 1883
    topic: str    订阅主题 (如 plant/machine1/data)
    channels: [str]   解析载荷键名; 缺失时整条载荷取数值
"""
import contextlib
import json
import math
import threading

from connectors.base import ConnectorBase
from connectors.contract import AdapterCapabilities, validate_port

_MAX_PAYLOAD_BYTES = 65_536
_MAX_TRACKED_CHANNELS = 256

PLUGIN = {"name": "mqtt_sub", "category": "iot",
          "description": "MQTT 订阅 — ESP32/Arduino Opta/树莓派统一接入",
          "install_hint": "pip install -r requirements-connectors.txt"}

try:
    import paho.mqtt.client as mqtt
    AVAILABLE = True
except ImportError:
    AVAILABLE = False


class Connector(ConnectorBase):
    AVAILABLE = AVAILABLE
    CAPABILITIES = AdapterCapabilities(
        supports_push=True,
        supports_auth=True,
        supports_tls=True,
        supports_quality=True,
        required_packages=("paho-mqtt",),
        install_hint="pip install -r requirements-connectors.txt",
    )

    def __init__(self, config: dict):
        super().__init__(config.get("name", "iot-01"), config)
        self._latest: dict[str, object] = {}
        self._lock = threading.Lock()
        self._client = None

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        errors = super().validate_config(config)
        if errors:
            return errors
        if not str(config.get("broker") or "").strip():
            errors.append("MQTT 缺少 broker")
        p_err = validate_port(config.get("port", 1883))
        if p_err:
            errors.append(p_err)
        topic = str(config.get("topic") or "").strip()
        if not topic:
            errors.append("MQTT 缺少 topic")
        elif topic == "#" and not config.get("allow_root_wildcard", False):
            errors.append("MQTT 禁止直接订阅根通配符 '#'")
        return errors

    def is_connected(self) -> bool:
        if self._client is None:
            return False
        is_conn = getattr(self._client, "is_connected", None)
        return bool(is_conn()) if callable(is_conn) else True

    def open(self) -> None:
        if not AVAILABLE:
            raise ImportError("需要安装 paho-mqtt")
        if not hasattr(mqtt, "CallbackAPIVersion"):
            raise RuntimeError("需要 paho-mqtt 2 的 CallbackAPIVersion")
        broker = str(self.config.get("broker") or "").strip()
        topic = str(self.config.get("topic") or "").strip()
        port = int(self.config.get("port", 1883))
        if not broker:
            raise ValueError("MQTT 配置错误: 缺少 broker")
        if not (1 <= port <= 65535):
            raise ValueError(f"MQTT 配置错误: 非法端口 {port}")
        if not topic:
            raise ValueError("MQTT 配置错误: 缺少 topic")
        if topic == "#" and not self.config.get("allow_root_wildcard", False):
            raise ValueError("MQTT 安全策略禁止直接订阅根通配符 '#'（如需启用请显式设置 allow_root_wildcard=True）")
        self._client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2, client_id=self.name)
        username = str(self.config.get("username") or "").strip()
        password = self.resolve_secret("password") if hasattr(self, "resolve_secret") else str(self.config.get("password") or "")
        if username:
            self._client.username_pw_set(username, password or None)
        if self.config.get("use_tls"):
            ca_certs = self.config.get("ca_certs") or None
            self._client.tls_set(ca_certs=ca_certs)
        self._client.on_message = self._on_message
        self._client.connect(broker, port=port, keepalive=30)
        self._client.loop_start()
        self._client.subscribe(topic)

    def _on_message(self, _client, _userdata, msg):
        raw = getattr(msg, "payload", b"") or b""
        if len(raw) > _MAX_PAYLOAD_BYTES:
            return
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = raw.decode("utf-8", errors="replace")
        max_channels = max(1, int(self.config.get("max_channels", _MAX_TRACKED_CHANNELS)))
        with self._lock:
            if isinstance(payload, dict):
                for k, v in payload.items():
                    key = str(k)
                    if key in self._latest or len(self._latest) < max_channels:
                        self._latest[key] = v
            elif "value" in self._latest or len(self._latest) < max_channels:
                self._latest["value"] = payload

    def poll(self) -> list:
        if self._client is not None:
            is_conn = getattr(self._client, "is_connected", None)
            if callable(is_conn) and not is_conn():
                raise ConnectionError("MQTT 客户端已断开连接")
        with self._lock:
            latest = dict(self._latest)
        channels = self.config.get("channels", []) or list(latest)
        samples = []
        for ch in channels:
            if ch not in latest:
                continue
            with contextlib.suppress(TypeError, ValueError):
                val = float(latest[ch])
                if math.isfinite(val):
                    samples.append(self._sample(ch, val))
        return samples

    def close(self) -> None:
        if self._client:
            self._client.loop_stop()
            with contextlib.suppress(Exception):
                self._client.disconnect()
            self._client = None
