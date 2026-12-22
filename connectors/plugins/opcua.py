"""OPC-UA 连接器 — 工厂 PLC/设备节点读取。

config:
    endpoint: str    必填 (如 opc.tcp://192.168.1.5:4840)
    node_ids: {"CH0": "ns=2;i=1"}   节点映射

连接失败和任一节点读数失败都向上抛出，不把缺数当成 0 或静默跳过。
"""
import contextlib

from connectors.base import ConnectorBase
from connectors.contract import AdapterCapabilities, validate_url

PLUGIN = {"name": "opcua", "category": "plc",
          "description": "OPC-UA 客户端 — PLC/设备节点读取",
          "install_hint": "pip install -r requirements-connectors.txt"}

try:
    import asyncua  # noqa: F401
    AVAILABLE = True
except ImportError:
    AVAILABLE = False


class Connector(ConnectorBase):
    AVAILABLE = AVAILABLE
    CAPABILITIES = AdapterCapabilities(
        supports_auth=True,
        supports_tls=True,
        supports_quality=True,
        required_packages=("asyncua",),
        install_hint="pip install -r requirements-connectors.txt",
    )

    def __init__(self, config: dict):
        super().__init__(config.get("name", "opcua-01"), config)
        self._client = None

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        errors = super().validate_config(config)
        if errors:
            return errors
        errors.extend(
            validate_url(
                str(config.get("endpoint") or ""),
                allowed_schemes=("opc.tcp",),
                field_name="endpoint",
            )
        )
        node_ids = config.get("node_ids")
        if not isinstance(node_ids, dict) or not node_ids:
            errors.append("OPC-UA 缺少 node_ids 节点映射")
        return errors

    def is_connected(self) -> bool:
        return self._client is not None

    def open(self) -> None:
        if not AVAILABLE:
            raise ImportError("需要安装 asyncua")
        from urllib.parse import urlparse
        from asyncua.sync import Client
        from connectors.sanitize import url_has_embedded_credentials

        endpoint = str(self.config.get("endpoint") or "").strip()
        if not endpoint:
            raise ConnectionError("OPC-UA 连接失败: 未配置端点")
        parsed = urlparse(endpoint)
        if (parsed.scheme or "").lower() != "opc.tcp" or not parsed.hostname:
            raise ValueError(f"OPC-UA 配置错误: 仅支持 opc.tcp:// 端点 ({endpoint})")
        if url_has_embedded_credentials(endpoint):
            raise ValueError("OPC-UA 安全策略禁止在端点 URL 中嵌入明文密码，请使用 username + secret_ref")
        timeout = max(0.5, float(self.config.get("timeout", 4.0)))
        client = Client(endpoint, timeout=timeout)
        username = str(self.config.get("username") or "").strip()
        password = self.resolve_secret("password") if hasattr(self, "resolve_secret") else str(self.config.get("password") or "")
        if username:
            client.set_user(username)
            if password:
                client.set_password(password)
        try:
            client.connect()
        except Exception as e:
            with contextlib.suppress(Exception):
                client.disconnect()
            raise ConnectionError(f"OPC-UA 连接失败: {e}") from e
        self._client = client

    def poll(self) -> list:
        if not self._client:
            raise ConnectionError("OPC-UA 读数失败: 尚未连接")
        node_ids = self.config.get("node_ids") or {}
        if not node_ids:
            raise ConnectionError("OPC-UA 读数失败: 未配置节点")
        samples = []
        errors = []
        for label, node in node_ids.items():
            try:
                value = self._client.get_node(node).read_value()
                samples.append(self._sample(label, float(value)))
            except Exception as e:
                errors.append(f"{label}: {e}")
        if errors:
            raise ConnectionError("OPC-UA 读数失败: " + "; ".join(errors))
        return samples

    def close(self) -> None:
        if self._client:
            with contextlib.suppress(Exception):
                self._client.disconnect()
            self._client = None
