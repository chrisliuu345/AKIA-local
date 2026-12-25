"""Modbus TCP 连接器 — 寄存器/线圈读取（覆盖 95% 工厂 PLC）。

config:
    host: str              必填
    port: int             默认 502
    slave: int            默认 1 (1..247)
    registers: {"CH0": 0, "CH1": 1}   读数地址映射(0-based)
    count: int             每次读寄存器数, 默认覆盖 registers 的最小到最大跨度
"""
import contextlib

from connectors.base import ConnectorBase
from connectors.contract import AdapterCapabilities, validate_port, validate_timeout

PLUGIN = {"name": "modbus_tcp", "category": "plc",
          "description": "Modbus TCP 寄存器读取 — 覆盖 95% 工厂 PLC",
          "install_hint": "pip install -r requirements-connectors.txt"}

try:
    from pymodbus.client import ModbusTcpClient
    AVAILABLE = True
except ImportError:
    AVAILABLE = False


def _read_holding_registers(client, address: int, count: int, unit_id: int):
    """兼容 pymodbus>=3.15（device_id=）与旧版/测试桩（slave=）。"""
    try:
        return client.read_holding_registers(address, count=count, device_id=unit_id)
    except TypeError:
        return client.read_holding_registers(address, count=count, slave=unit_id)


def _is_strict_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class Connector(ConnectorBase):
    AVAILABLE = AVAILABLE
    CAPABILITIES = AdapterCapabilities(
        supports_quality=True,
        required_packages=("pymodbus",),
        install_hint="pip install -r requirements-connectors.txt",
    )

    def __init__(self, config: dict):
        super().__init__(config.get("name", "plc-01"), config)
        self._client = None
        self._registers: list[int] = []
        self._labels: list[str] = []
        self._min_addr = 0
        self._slave = 1
        self._count = 1
        self._sync_params_safe()

    def _sync_params_safe(self) -> None:
        raw_regs = self.config.get("registers")
        if isinstance(raw_regs, dict) and raw_regs:
            with contextlib.suppress(TypeError, ValueError):
                labels = list(raw_regs.keys())
                addrs = [int(a) for a in raw_regs.values() if _is_strict_int(a)]
                if len(addrs) == len(labels):
                    self._labels = labels
                    self._registers = addrs
                    self._min_addr = min(addrs)
                    span = max(addrs) - self._min_addr + 1
                    raw_count = self.config.get("count")
                    if raw_count is not None and _is_strict_int(raw_count):
                        self._count = max(span, raw_count)
                    else:
                        self._count = span
        raw_slave = self.config.get("slave", 1)
        if _is_strict_int(raw_slave):
            self._slave = int(raw_slave)

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        errors = super().validate_config(config)
        if errors:
            return errors
        if not str(config.get("host") or "").strip():
            errors.append("Modbus TCP 缺少 host")
        raw_port = config.get("port", 502)
        if isinstance(raw_port, bool):
            errors.append("port 必须为整数（不得为 bool）")
        else:
            p_err = validate_port(raw_port)
            if p_err:
                errors.append(p_err)
        t_err = validate_timeout(config.get("timeout", 3.0))
        if t_err:
            errors.append(t_err)
        raw_slave = config.get("slave", 1)
        if not _is_strict_int(raw_slave) or not (1 <= raw_slave <= 247):
            errors.append(f"Modbus TCP slave 从站号须为 1..247 的整数: {raw_slave!r}")
        regs = config.get("registers")
        if not isinstance(regs, dict) or not regs:
            errors.append("Modbus TCP 缺少 registers 映射")
            return errors
        addrs: list[int] = []
        for label, addr in regs.items():
            if not _is_strict_int(addr):
                errors.append(f"寄存器 {label} 地址必须为整数: {addr!r}")
                continue
            if not (0 <= addr <= 65535):
                errors.append(f"寄存器 {label} 地址越界 0..65535: {addr}")
                continue
            addrs.append(addr)
        if addrs:
            min_addr = min(addrs)
            span = max(addrs) - min_addr + 1
            if span > 125:
                errors.append(f"寄存器读取跨度 {span} 超出 Modbus TCP 上限 125")
            if "count" in config and config["count"] is not None:
                raw_count = config["count"]
                if not _is_strict_int(raw_count) or not (span <= raw_count <= 125):
                    errors.append(
                        f"Modbus TCP 寄存器读取数 {raw_count!r} 须为 {span}..125 的整数"
                    )
        return errors

    def is_connected(self) -> bool:
        if self._client is None:
            return False
        connected = getattr(self._client, "connected", None)
        if isinstance(connected, bool):
            return connected
        is_open = getattr(self._client, "is_socket_open", None)
        if callable(is_open):
            with contextlib.suppress(Exception):
                return bool(is_open())
        return True

    def open(self) -> None:
        if not AVAILABLE:
            raise ImportError("需要安装 pymodbus")
        errors = self.validate_config(self.config)
        if errors:
            raise ValueError("; ".join(errors))
        self.close()
        regs = self.config["registers"]
        self._labels = list(regs.keys())
        self._registers = [int(a) for a in regs.values()]
        self._min_addr = min(self._registers)
        span = max(self._registers) - self._min_addr + 1
        raw_count = self.config.get("count")
        self._count = max(span, int(raw_count)) if raw_count is not None else span
        self._slave = int(self.config.get("slave", 1))
        host = str(self.config["host"]).strip()
        port = int(self.config.get("port", 502))
        timeout = float(self.config.get("timeout", 3.0))
        try:
            client = ModbusTcpClient(host, port=port, timeout=max(0.2, timeout))
        except TypeError:
            client = ModbusTcpClient(host, port=port)
        if not client.connect():
            with contextlib.suppress(Exception):
                client.close()
            self._client = None
            raise ConnectionError(f"Modbus 连接失败 {host}:{port}")
        self._client = client

    def poll(self) -> list:
        if not self._client or not self._registers:
            return []
        result = _read_holding_registers(
            self._client, self._min_addr, count=self._count, unit_id=self._slave
        )
        if getattr(result, "isError", lambda: False)():
            return []
        rr = getattr(result, "registers", None)
        if rr is None:
            # 读失败(设备忙/无响应) — 下轮重试, 不中断采集
            return []
        samples = []
        for label, addr in zip(self._labels, self._registers, strict=False):
            idx = addr - self._min_addr
            if 0 <= idx < len(rr):
                samples.append(self._sample(label, float(rr[idx])))
        return samples

    def close(self) -> None:
        if self._client:
            with contextlib.suppress(Exception):
                self._client.close()
            self._client = None
