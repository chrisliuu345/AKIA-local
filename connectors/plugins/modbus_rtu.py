"""Modbus RTU 连接器 — RS-485/RS-232 串口 PLC、温控表与工业仪表读取（v4.9.0）。

config:
    port: str                     必填 串口号 (如 /dev/ttyUSB0 或 COM3)
    baudrate: int                 默认 9600 (可选 1200..115200)
    bytesize: int                 默认 8 (7/8)
    parity: str                   默认 "N" ("N"/"E"/"O")
    stopbits: int                 默认 1 (1/2)
    slave: int                    默认 1 (1..247)
    timeout: float                默认 1.5s
    registers: dict               通道映射，支持两种写法:
        {"CH0": 0, "CH1": 1}
        {"temp": {"address": 0, "dtype": "int16", "scale": 0.1, "unit": "°C"}}
    byteorder: str                默认 "big"（32 位字序: "big" | "little"）
"""
from __future__ import annotations

import contextlib
import math
import struct

from connectors.base import ConnectorBase
from connectors.contract import AdapterCapabilities, validate_timeout

PLUGIN = {
    "name": "modbus_rtu",
    "category": "plc",
    "description": "Modbus RTU（RS-485/串口 PLC、温控表与工业仪表）",
    "install_hint": "pip install -r requirements-connectors.txt",
}

try:
    from pymodbus.client import ModbusSerialClient
    AVAILABLE = True
except ImportError:
    ModbusSerialClient = None
    AVAILABLE = False

_VALID_PARITIES = ("N", "E", "O")
_VALID_DTYPES = ("uint16", "int16", "uint32", "int32", "float32")
_VALID_BYTEORDERS = ("big", "little")


def _normalize_register_specs(raw: dict, *, strict: bool = False) -> list[dict]:
    specs: list[dict] = []
    if not isinstance(raw, dict):
        if strict:
            raise ValueError("registers 必须为字典")
        return specs
    for label, entry in raw.items():
        if isinstance(entry, int) and not isinstance(entry, bool):
            specs.append({
                "channel": str(label),
                "address": int(entry),
                "dtype": "uint16",
                "scale": 1.0,
                "offset": 0.0,
                "unit": "",
            })
        elif isinstance(entry, dict):
            addr = entry.get("address")
            if isinstance(addr, bool) or not isinstance(addr, int):
                raise ValueError(f"寄存器 {label} 缺少合法整数 address")
            dtype = str(entry.get("dtype") or "uint16").strip().lower()
            scale = float(entry.get("scale", 1.0))
            offset = float(entry.get("offset", 0.0))
            specs.append({
                "channel": str(label),
                "address": int(addr),
                "dtype": dtype,
                "scale": scale,
                "offset": offset,
                "unit": str(entry.get("unit") or ""),
            })
        elif strict:
            raise ValueError(f"寄存器 {label} 配置类型非法: {type(entry).__name__}")
    return specs


def _read_holding_registers(client, address: int, count: int, unit_id: int):
    """兼容 pymodbus>=3.15（device_id=）与旧版/测试桩（slave=）。"""
    try:
        return client.read_holding_registers(address, count=count, device_id=unit_id)
    except TypeError:
        return client.read_holding_registers(address, count=count, slave=unit_id)


def _decode_registers(regs: list[int], offset: int, dtype: str, byteorder: str = "big") -> float:
    if dtype == "uint16":
        return float(int(regs[offset]) & 0xFFFF)
    if dtype == "int16":
        raw = int(regs[offset]) & 0xFFFF
        return float(raw - 0x10000 if raw >= 0x8000 else raw)
    hi = int(regs[offset]) & 0xFFFF
    lo = int(regs[offset + 1]) & 0xFFFF
    words = (hi, lo) if byteorder == "big" else (lo, hi)
    raw_bytes = struct.pack(">HH", words[0], words[1])
    if dtype == "uint32":
        return float(struct.unpack(">I", raw_bytes)[0])
    if dtype == "int32":
        return float(struct.unpack(">i", raw_bytes)[0])
    if dtype == "float32":
        return float(struct.unpack(">f", raw_bytes)[0])
    raise ValueError(f"不支持的寄存器数据类型: {dtype}")


class Connector(ConnectorBase):
    AVAILABLE = AVAILABLE
    CAPABILITIES = AdapterCapabilities(
        supports_discovery=True,
        supports_push=False,
        supports_auth=False,
        supports_tls=False,
        supports_source_ts=False,
        supports_quality=True,
        required_packages=("pymodbus", "pyserial"),
        install_hint="pip install -r requirements-connectors.txt",
    )

    def __init__(self, config: dict, *, client_factory=None):
        super().__init__(config.get("name", "modbus-rtu-01"), config)
        self._client = None
        self._client_factory = client_factory
        self._specs: list[dict] = []
        self._slave = 1
        self._byteorder = "big"
        self._load_runtime_params()

    def _load_runtime_params(self) -> None:
        """从 config 安全加载运行期参数；非法配置留待 validate_config/open 明确报错。"""
        with contextlib.suppress(KeyError, TypeError, ValueError):
            self._specs = _normalize_register_specs(self.config.get("registers") or {})
        raw_slave = self.config.get("slave", 1)
        if not isinstance(raw_slave, bool):
            with contextlib.suppress(TypeError, ValueError):
                self._slave = int(raw_slave)
        self._byteorder = str(self.config.get("byteorder") or "big").strip().lower()

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        errors = super().validate_config(config)
        if errors:
            return errors
        port = str(config.get("port") or config.get("tty") or "").strip()
        if not port:
            errors.append("Modbus RTU 缺少串口路径 port")
        try:
            baud = int(config.get("baudrate", 9600))
            if not (300 <= baud <= 921600):
                errors.append(f"baudrate 超出合理范围: {baud}")
        except (TypeError, ValueError):
            errors.append("baudrate 必须为整数")
        bytesize = config.get("bytesize", 8)
        if isinstance(bytesize, bool) or bytesize not in (7, 8):
            errors.append(f"bytesize 仅支持 7 或 8，收到 {bytesize!r}")
        stopbits = config.get("stopbits", 1)
        if isinstance(stopbits, bool) or stopbits not in (1, 2):
            errors.append(f"stopbits 仅支持 1 或 2，收到 {stopbits!r}")
        byteorder = str(config.get("byteorder", "big")).strip().lower()
        if byteorder not in _VALID_BYTEORDERS:
            errors.append(f"byteorder 仅支持 {list(_VALID_BYTEORDERS)}，收到 {byteorder!r}")
        parity = str(config.get("parity", "N")).strip().upper()
        if parity not in _VALID_PARITIES:
            errors.append(f"parity 仅支持 {list(_VALID_PARITIES)}，收到 {parity!r}")
        raw_slave = config.get("slave", 1)
        if isinstance(raw_slave, bool):
            errors.append("slave 必须为整数（不得为 bool）")
        else:
            try:
                slave = int(raw_slave)
                if not (1 <= slave <= 247):
                    errors.append(f"slave 从站号超出范围 1..247: {slave}")
            except (TypeError, ValueError):
                errors.append("slave 必须为整数")
        t_err = validate_timeout(config.get("timeout", 1.5))
        if t_err:
            errors.append(t_err)
        regs = config.get("registers")
        if not isinstance(regs, dict) or not regs:
            errors.append("Modbus RTU 缺少 registers 寄存器映射")
        else:
            try:
                specs = _normalize_register_specs(regs, strict=True)
            except (KeyError, TypeError, ValueError) as exc:
                errors.append(f"registers 格式非法: {exc}")
                specs = []
            for sp in specs:
                width = 2 if sp["dtype"] in ("uint32", "int32", "float32") else 1
                if sp["address"] < 0 or sp["address"] + width > 65536:
                    errors.append(f"寄存器地址越界: {sp['channel']}={sp['address']} (width={width})")
                if sp["dtype"] not in _VALID_DTYPES:
                    errors.append(f"不支持的 dtype: {sp['dtype']}")
                if not (math.isfinite(sp["scale"]) and math.isfinite(sp["offset"])):
                    errors.append(f"寄存器 {sp['channel']} 的 scale/offset 必须为有限数值")
            if specs:
                min_addr = min(s["address"] for s in specs)
                max_end = max(
                    s["address"] + (2 if s["dtype"] in ("uint32", "int32", "float32") else 1)
                    for s in specs
                )
                if max_end - min_addr > 125:
                    errors.append(f"单次读取跨度 {max_end - min_addr} 超过 Modbus RTU 上限 125")
        return errors

    @classmethod
    def discover_endpoints(cls, timeout_s: float = 2.0) -> list[dict]:
        _ = timeout_s
        try:
            import serial.tools.list_ports
            return [
                {
                    "port": p.device,
                    "description": p.description or "",
                    "hwid": p.hwid or "",
                }
                for p in serial.tools.list_ports.comports()
            ]
        except Exception:
            return []

    def open(self) -> None:
        errors = self.validate_config(self.config)
        if errors:
            raise ValueError("; ".join(errors))
        self.close()
        self._specs = _normalize_register_specs(self.config.get("registers") or {}, strict=True)
        self._slave = int(self.config.get("slave", 1))
        self._byteorder = str(self.config.get("byteorder") or "big").strip().lower()
        port = str(self.config.get("port") or self.config.get("tty")).strip()
        kwargs = {
            "port": port,
            "baudrate": int(self.config.get("baudrate", 9600)),
            "bytesize": int(self.config.get("bytesize", 8)),
            "parity": str(self.config.get("parity", "N")).strip().upper(),
            "stopbits": int(self.config.get("stopbits", 1)),
            "timeout": float(self.config.get("timeout", 1.5)),
        }
        if self._client_factory is not None:
            client = self._client_factory(**kwargs)
        else:
            if not AVAILABLE or ModbusSerialClient is None:
                raise ImportError("需要安装 pymodbus（pip install -r requirements-connectors.txt）")
            client = ModbusSerialClient(**kwargs)
        if not client.connect():
            with contextlib.suppress(Exception):
                client.close()
            raise ConnectionError(f"Modbus RTU 串口连接失败: {port}")
        self._client = client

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

    def poll(self) -> list:
        if self._client is None or not self._specs:
            raise ConnectionError("Modbus RTU 尚未连接")
        if not self.is_connected():
            raise ConnectionError("Modbus RTU 连接已断开")
        min_addr = min(s["address"] for s in self._specs)
        max_end = max(
            s["address"] + (2 if s["dtype"] in ("uint32", "int32", "float32") else 1)
            for s in self._specs
        )
        count = max_end - min_addr
        try:
            result = _read_holding_registers(
                self._client, min_addr, count=count, unit_id=self._slave
            )
        except Exception as exc:
            raise ConnectionError(f"Modbus RTU 读寄存器失败: {exc}") from exc
        if getattr(result, "isError", lambda: False)():
            raise ConnectionError(f"Modbus RTU 读寄存器错误: {result}")
        regs = getattr(result, "registers", None)
        if regs is None or len(regs) < count:
            raise ConnectionError("Modbus RTU 未返回有效寄存器数据")
        samples = []
        for sp in self._specs:
            offset = sp["address"] - min_addr
            raw_val = _decode_registers(regs, offset, sp["dtype"], self._byteorder)
            scaled = raw_val * sp["scale"] + sp["offset"]
            if not math.isfinite(scaled):
                continue
            samples.append(self._sample(sp["channel"], scaled, unit=sp["unit"]))
        return samples

    def close(self) -> None:
        if self._client is not None:
            with contextlib.suppress(Exception):
                self._client.close()
            self._client = None
