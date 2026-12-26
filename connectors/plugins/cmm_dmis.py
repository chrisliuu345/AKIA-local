"""CMM DMIS 连接器 — 三坐标测量机 DMIS 输出解析（RS232/USB/文件）。

config:
    source: "tty" | "file"    数据来源, 默认 file
    tty: str                  串口号 (source=tty 时)
    path: str                 文件/管道 (source=file 时)
    axes: {"X": "X", "Y": "Y", "Z": "Z"}   轴映射(通道名→DMIS 关键字)
    baud: int                 默认 9600
"""
import contextlib
import os
import re
import stat
import time

from connectors.base import ConnectorBase
from connectors.contract import AdapterCapabilities

_MAX_BUF_CHARS = 65_536

PLUGIN = {"name": "cmm_dmis", "category": "cmm",
          "description": "三坐标测量机 DMIS 输出解析 — RS232/USB/文件",
          "install_hint": "内置 pyserial 与文件解析支持"}

try:
    import serial  # pyserial 仅 tty 模式需要，file 模式无依赖可用
    _SERIAL_AVAILABLE = True
except ImportError:
    serial = None
    _SERIAL_AVAILABLE = False

AVAILABLE = True

# DMIS 实测语句示例: MEAS/POL,1, X,12.345,Y,-3.210,Z,0.012
# 轴值成对出现: 关键字(X/Y/Z) + 分隔符(逗号/空格/冒号) + 合法实数
_VAL_PAIR = re.compile(r"([XYZ])\s*[,: ]\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+))")


class Connector(ConnectorBase):
    AVAILABLE = AVAILABLE
    CAPABILITIES = AdapterCapabilities(
        supports_quality=True,
        required_packages=(),
    )

    def __init__(self, config: dict):
        super().__init__(config.get("name", "cmm-01"), config)
        self._file_obj = None
        self._buf = ""

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        errors = super().validate_config(config)
        if errors:
            return errors
        source = str(config.get("source") or "file").strip().lower()
        if source not in ("file", "tty"):
            errors.append(f"CMM DMIS source 仅支持 file/tty，收到 {source!r}")
        elif source == "file" and not str(config.get("path") or "").strip():
            errors.append("CMM DMIS file 模式缺少 path")
        elif source == "tty" and not str(config.get("tty") or "").strip():
            errors.append("CMM DMIS tty 模式缺少 tty")
        return errors

    def is_connected(self) -> bool:
        return self._file_obj is not None

    def open(self) -> None:
        errors = self.validate_config(self.config)
        if errors:
            raise ValueError("; ".join(errors))
        self.close()
        source = str(self.config.get("source") or "file").strip().lower()
        if source == "tty":
            if not _SERIAL_AVAILABLE or serial is None:
                raise ImportError("需要安装 pyserial")
            self._file_obj = serial.Serial(
                str(self.config["tty"]).strip(),
                baudrate=int(self.config.get("baud", 9600)),
                timeout=0.5,
            )
            with contextlib.suppress(OSError, ValueError):
                self._file_obj.seek(0, 2)
        else:
            raw_path = str(self.config.get("path") or "").strip()
            resolved = os.path.realpath(raw_path)
            st = os.stat(resolved)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"CMM DMIS 仅允许读取常规文件，拒绝特殊节点: {raw_path}")
            self._file_obj = open(resolved, encoding="utf-8", errors="replace")

    def poll(self) -> list:
        if not self._file_obj:
            return []
        chunk = self._read()
        if not chunk:
            return []
        self._buf += chunk
        if len(self._buf) > _MAX_BUF_CHARS and "\n" not in self._buf:
            self._buf = ""
            return []
        samples = []
        lines = self._buf.split("\n")
        self._buf = lines[-1][-_MAX_BUF_CHARS:]
        for line in lines[:-1]:
            if len(line) > _MAX_BUF_CHARS:
                continue
            samples.extend(self._parse(line))
        return samples

    def _read(self) -> str:
        try:
            raw = self._file_obj.read(4096)
        except Exception:
            return ""
        if isinstance(raw, (bytes, bytearray)):
            return raw.decode("utf-8", errors="replace")
        return raw if isinstance(raw, str) else ""

    def _parse(self, line: str) -> list:
        axes = self.config.get("axes", {"X": "X", "Y": "Y", "Z": "Z"})
        values: dict[str, float] = {}
        upper = line.upper()
        for m in _VAL_PAIR.finditer(upper):
            with contextlib.suppress(ValueError):
                values[m.group(1)] = float(m.group(2))
        now = time.time()
        out = []
        for key, ch in axes.items():
            if key in values:
                with contextlib.suppress(ValueError):
                    out.append(self._sample(ch, values[key], now))
        return out

    def close(self) -> None:
        if self._file_obj:
            with contextlib.suppress(Exception):
                self._file_obj.close()
            self._file_obj = None
