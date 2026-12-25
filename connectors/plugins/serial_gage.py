"""RS232/USB 量具连接器 — 通用数值解析（Mitutoyo SPC 等逐行传输量具）。

config:
    tty: str          必填 串口号
    baud: int         默认 9600
    channel: str      通道名, 默认 "value"
"""
import contextlib
import re

from connectors.base import ConnectorBase
from connectors.contract import AdapterCapabilities

_MAX_BUF_CHARS = 65_536

PLUGIN = {"name": "serial_gage", "category": "gage",
          "description": "RS232/USB 量具采集（逐行数值传输设备）",
          "install_hint": "内置 pyserial 支持"}

try:
    import serial
    AVAILABLE = True
except ImportError:
    serial = None
    AVAILABLE = False

_NUM = re.compile(r"[-+]?\d+(?:\.\d+)?")


class Connector(ConnectorBase):
    AVAILABLE = AVAILABLE
    CAPABILITIES = AdapterCapabilities(
        supports_discovery=True,
        supports_quality=True,
        required_packages=("pyserial",),
    )

    def __init__(self, config: dict):
        super().__init__(config.get("name", "gage-01"), config)
        self._serial = None
        self._buf = ""

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        errors = super().validate_config(config)
        if errors:
            return errors
        if not str(config.get("tty") or "").strip():
            errors.append("串口量具缺少 tty 串口号")
        raw_baud = config.get("baud", 9600)
        if isinstance(raw_baud, bool):
            errors.append("baud 必须为整数（不得为 bool）")
        else:
            try:
                baud = int(raw_baud)
                if not (300 <= baud <= 921600):
                    errors.append(f"baud 超出合理范围: {baud}")
            except (TypeError, ValueError):
                errors.append("baud 必须为整数")
        return errors

    @classmethod
    def discover_endpoints(cls, timeout_s: float = 2.0) -> list[dict]:
        _ = timeout_s
        try:
            import serial.tools.list_ports
            return [{"tty": p.device, "description": p.description or ""}
                    for p in serial.tools.list_ports.comports()]
        except Exception:
            return []

    def is_connected(self) -> bool:
        return bool(self._serial and self._serial.is_open)

    def open(self) -> None:
        errors = self.validate_config(self.config)
        if errors:
            raise ValueError("; ".join(errors))
        if not AVAILABLE or serial is None:
            raise ImportError("需要安装 pyserial")
        self.close()
        self._serial = serial.Serial(
            str(self.config["tty"]).strip(),
            baudrate=int(self.config.get("baud", 9600)),
            timeout=0.5,
        )

    def poll(self) -> list:
        if not self._serial or not self._serial.is_open:
            return []
        try:
            raw = self._serial.read(4096)
        except Exception as exc:
            raise ConnectionError(f"串口量具读取失败: {exc}") from exc
        if not raw:
            return []
        self._buf += raw.decode("utf-8", errors="replace")
        if len(self._buf) > _MAX_BUF_CHARS and "\n" not in self._buf:
            self._buf = ""
            return []
        samples = []
        lines = self._buf.split("\n")
        self._buf = lines[-1][- _MAX_BUF_CHARS:]
        channel = self.config.get("channel", "value")
        for line in lines[:-1]:
            if len(line) > _MAX_BUF_CHARS:
                continue
            m = _NUM.search(line)
            if m:
                with contextlib.suppress(ValueError):
                    samples.append(self._sample(channel, float(m.group())))
        return samples

    def close(self) -> None:
        if self._serial:
            with contextlib.suppress(Exception):
                self._serial.close()
            self._serial = None
