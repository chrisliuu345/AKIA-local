"""Modbus TCP 连接器 — 寄存器/线圈读取（覆盖 95% 工厂 PLC）。

config:
    host: str              必填
    port: int             默认 502
    slave: int            默认 1
    registers: {"CH0": 0, "CH1": 1}   读数地址映射(0-based)
    count: int             每次读寄存器数, 默认 len(registers)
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
        self._registers = [int(a) for a in self.config.get("registers", {}).values()]
        self._labels = list(self.config.get("registers", {}).keys())
        self._slave = int(self.config.get("slave", 1))
        self._count = int(self.config.get("count", len(self._registers) or 1))

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        errors = super().validate_config(config)
        if errors:
            return errors
        if not str(config.get("host") or "").strip():
            errors.append("Modbus TCP 缺少 host")
        p_err = validate_port(config.get("port", 502))
        if p_err:
            errors.append(p_err)
        t_err = validate_timeout(config.get("timeout", 3.0))
        if t_err:
            errors.append(t_err)
        regs = config.get("registers")
        if not isinstance(regs, dict) or not regs:
            errors.append("Modbus TCP 缺少 registers 映射")
        return errors

    def is_connected(self) -> bool:
        return self._client is not None

    def open(self) -> None:
        if not AVAILABLE:
            raise ImportError("需要安装 pymodbus")
        host = str(self.config.get("host") or "").strip()
        port = int(self.config.get("port", 502))
        timeout = float(self.config.get("timeout", 3.0))
        if not host:
            raise ValueError("Modbus TCP 配置错误: 缺少 host")
        if not (1 <= port <= 65535):
            raise ValueError(f"Modbus TCP 配置错误: 非法端口 {port}")
        if not self._registers:
            raise ValueError("Modbus TCP 配置错误: 缺少 registers 映射")
        if not (1 <= self._count <= 125):
            raise ValueError(f"Modbus TCP 配置错误: 寄存器读取数 {self._count} 超出 1..125")
        try:
            self._client = ModbusTcpClient(host, port=port, timeout=max(0.2, timeout))
        except TypeError:
            self._client = ModbusTcpClient(host, port=port)
        if not self._client.connect():
            raise ConnectionError(f"Modbus 连接失败 {host}:{port}")

    def poll(self) -> list:
        if not self._client or not self._registers:
            return []
        result = self._client.read_holding_registers(
            self._registers[0], count=self._count, slave=self._slave)
        rr = getattr(result, "registers", None)
        if rr is None:
            # 读失败(设备忙/无响应) — 下轮重试, 不中断采集
            return []
        samples = []
        base_addr = self._registers[0]
        for label, addr in zip(self._labels, self._registers, strict=False):
            idx = addr if addr < len(rr) else addr - base_addr
            if 0 <= idx < len(rr):
                samples.append(self._sample(label, float(rr[idx])))
        return samples

    def close(self) -> None:
        if self._client:
            with contextlib.suppress(Exception):
                self._client.close()
            self._client = None
