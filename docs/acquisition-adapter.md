# 实时采集适配器契约与开发指南（v4.9.0）

本文档说明 AKIA 的统一实时采集适配器契约、安全边界、数据映射模板、断网缓冲与一致性验收工具。第三方开发者可仅依据本文档独立实现新的工业或嵌入式采集适配器，并通过 `tools/check_adapter_conformance.py` 完成验收。

---

## 1. 适配器契约（`CONTRACT_VERSION = "1"`）

适配器放在 `connectors/plugins/<name>.py`（或外部 Python 模块），须满足：

1. 导出模块级 `PLUGIN` 元数据字典与 `AVAILABLE: bool` 标志（可选协议库缺失时 `AVAILABLE = False`，不得在模块顶层抛 `ImportError`）。
2. 定义继承自 `connectors.base.ConnectorBase` 的 `Connector` 类，声明：
   - `CONTRACT_VERSION = "1"`
   - `CAPABILITIES = AdapterCapabilities(...)`（能力声明与 `install_hint`）
   - `AVAILABLE = AVAILABLE`
3. 实现以下生命周期与契约方法：
   - `@classmethod validate_config(cls, config: dict) -> list[str]`：静态校验配置，返回错误消息列表（空列表表示合法）。
   - `@classmethod discover_endpoints(cls, timeout_s: float = 2.0) -> list[dict]`：可选端点/串口发现。
   - `open() -> None`：建立连接或启动本地接收器；校验不通过或连接失败时抛出明确异常。
   - `poll() -> list[Sample]`：非阻塞增量读取，返回扩展 `Sample` 列表；断连或读取失败时抛出 `ConnectionError` 以触发 `HealthRegistry` 退避重连。
   - `is_connected() -> bool`：反映当前真实连接状态。
   - `close() -> None`：幂等释放所有句柄/线程/套接字。
   - `diagnostics() -> dict`：返回无敏感凭据的运行诊断快照。

### 1.1 扩展 `Sample` 字段（向后兼容）

```python
Sample(
    device="rtu-line1",
    channel="diameter",
    value=10.12,        # 必须为有限浮点数（NaN/Inf 会被 _sample 拒绝）
    ts=1735000000.0,    # 宿主机或对齐后的 epoch 秒
    unit="mm",          # 可选物理单位
    quality="good",     # "good" | "uncertain" | "bad" | "stale"
    seq=101,            # 可选设备递增序列号（用于精确去重）
    source_ts=...,      # 可选设备源时间戳（用于时钟偏差诊断）
)
```

---

## 2. 安全边界与凭据管理

在扩大采集协议与网络接口前，所有适配器必须遵守以下安全规范：

1. **禁止明文凭据落盘与 URL 内嵌密码**：
   - 使用 `connectors.profiles.store_profile_secret(profile, "password", value)` 将密码/令牌写入 `core/secret_store.py` 加密存储，并在配置中通过 `secret_refs` 引用；
   - 运行期调用 `self.resolve_secret("password")` 读取；
   - `config/settings.py` 会递归加密 `connectors` / `connector_profiles` 中的敏感字段，并拒绝任何包含 `scheme://user:pass@host` 的端点 URL。
2. **错误与诊断脱敏**：所有写入日志与 `HealthRegistry.last_error` 的异常须经 `connectors.sanitize.sanitize_error_text()` 脱敏；`diagnostics()` 不得输出任何密码或令牌原文。
3. **输入与缓冲上限**：
   - 协议 scheme 白名单（如 `opc.tcp`、`http`/`https`）、端口 `1..65535`、显式超时；
   - 行缓冲与单消息载荷上限 `65536` 字节，通道与接收队列必须有界；
   - 本地文件源须校验 `stat.S_ISREG`（拒绝目录/FIFO/设备节点）；
   - Webhook / 推送接收端默认仅监听 `127.0.0.1` 且强制要求 Bearer Token 或 HMAC-SHA256 验签。

---

## 3. 内置连接器一览

| 插件名 | 类别 | 说明 | 依赖安装 |
|---|---|---|---|
| `opcua` | `plc` | OPC-UA 客户端（支持用户名/密码认证） | `pip install -r requirements-connectors.txt` |
| `modbus_tcp` | `plc` | Modbus TCP 寄存器读取 | `pip install -r requirements-connectors.txt` |
| `modbus_rtu` | `plc` | **v4.9.0 新增**：Modbus RTU（RS-485/串口 PLC 与仪表，支持 int16/uint32/float32 与串口发现） | `pip install -r requirements-connectors.txt` |
| `mqtt_sub` | `iot` | MQTT v2 订阅（支持认证/TLS、载荷与通道上限、断连检测） | `pip install -r requirements-connectors.txt` |
| `http_ingest` | `edge` | **v4.9.0 新增**：HTTP(S) JSON 轮询与安全本地 Webhook 推送（Bearer / HMAC-SHA256） | 内置标准库，无需额外安装 |
| `serial_gage` | `gage` | RS232/USB 逐行数值量具（支持串口发现） | 内置 `pyserial` |
| `cmm_dmis` | `cmm` | 三坐标测量机 DMIS 输出解析（文件/串口） | 内置标准库 / `pyserial` |

> 若将新内置插件加入主仓，务必同步登记到 `connectors/plugins/__init__.py::PLUGIN_MODULES`，确保冻结打包（AppImage / `.deb` / `.rpm` / Windows）可发现。

---

## 4. 连接配置档案、映射模板与可靠性管线

- **连接配置档案（`connectors/profiles.py`）**：保存插件类型、参数、`secret_refs`、`mapping_id` 与 `resource_limits`，支持导出不含任何凭据的脱敏模板。
- **通道映射模板（`connectors/mapping.py`）**：将 `(device, channel)` 映射到 `v4.8.0` 质量特性 `characteristic_id`、`lot_id`、`shift`、线性缩放/偏置、单位换算及量程检查（越界不篡改数值，仅标记 `quality="uncertain"` 与 `validity="suspect"`）。
- **可靠性与质量治理（`IngestRunner`）**：
  - `OfflineBuffer`：本地 SQLite WAL 有界断网环形缓冲（默认 `50,000` 条 / `32 MB`），恢复后两阶段 `peek/ack` 限速回放；
  - `StreamQualityGuard`：按 `(device, channel)` 滑动窗口检测重复、乱序（默认窗口 `60s`）与设备时钟偏差（默认告警 `5s`，超容差 `300s` 标 `suspect`）；
  - 测点自动进入 `MeasurementEvent`、实时 SPC、在线量具门禁与 `v4.8.0` 批次/班次综合视图（`LotShiftTab`）。

---

## 5. 一致性验收工具与模拟器

AKIA 提供内置模拟器（`connectors/simulators.py`）与独立验收工具：

```bash
# 运行全部内置模拟器（Modbus RTU、HTTP 轮询、安全 Webhook、可注错仿真器）
.venv/bin/python tools/check_adapter_conformance.py --all-simulators

# 检查单个已注册插件的静态契约
.venv/bin/python tools/check_adapter_conformance.py --plugin http_ingest

# 第三方独立校验自定义适配器（返回码 0 表示通过全部 8 项契约）
PYTHONPATH=/path/to/your_pkg .venv/bin/python tools/check_adapter_conformance.py \
  --target my_sensor:MyConnector \
  --config '{"name":"sensor-1","channel":"diameter"}' \
  --invalid-config '{}' \
  --json
```
