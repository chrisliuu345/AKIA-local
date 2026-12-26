<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo_wordmark_light.png" />
  <source media="(prefers-color-scheme: light)" srcset="assets/logo_wordmark.png" />
  <img src="assets/logo_wordmark.png" alt="AKIA" width="220" />
</picture>

<h1>AKIA — 开源本地优先工业工程与质量分析工作台</h1>

<p>将 IE 改善工具、统计质量分析、实时工业采集与可校验的证据链整合在一个离线桌面工作台。</p>

<p>
  <a href="README.md"><img src="https://img.shields.io/badge/%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-1f6feb?style=for-the-badge" alt="简体中文" /></a>&nbsp;&nbsp;
  <a href="README.en.md"><img src="https://img.shields.io/badge/English-6e7681?style=for-the-badge" alt="English" /></a>
</p>

<p>
  <a href="https://github.com/chrisliuu345/AKIA-local/actions/workflows/ci.yml"><img src="https://github.com/chrisliuu345/AKIA-local/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://github.com/chrisliuu345/AKIA-local/releases"><img src="https://img.shields.io/badge/release-v4.9.0-2da44e.svg" alt="Release v4.9.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0%20%7C%20Commercial-blue.svg" alt="License: AGPL-3.0 | Commercial" /></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.11%2B-blue.svg" alt="Python 3.11+" /></a>
</p>

<p>
  <a href="#核心特色">核心特色</a> ·
  <a href="#界面预览">界面预览</a> ·
  <a href="#功能一览">功能一览</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#无界面接口与文档">CLI / SDK / MCP</a> ·
  <a href="ROADMAP.md">路线图</a> ·
  <a href="https://github.com/chrisliuu345/AKIA-local/releases">发布版本</a>
</p>

<br />

<img src="docs/images/screenshot-spc.png" alt="AKIA SPC 控制图与量具放行门禁界面" width="92%" />

</div>

---

## 核心特色

> 无需账号、无需订阅、无需在线激活。核心分析默认完全离线，数据与密钥始终留在你的设备上。

| 特色 | 说明 |
| --- | --- |
| **本地优先，隐私自主** | 默认零外网通信，敏感凭据经密钥库加密；仅在你主动配置设备、看板、数据库或外部模型时发起连接。 |
| **IE 与质量同台闭环** | 时间研究、OEE、线平衡、VSM、技能排班与 SPC、过程能力、MSA、DOE、FMEA/CP/PPAP/8D 共享同一项目上下文，免去跨软件反复导入导出。 |
| **量具门禁与可校验证据链** | 质量特性联动规格限、控制限与 GR&R 放行门禁；量具未达标时仍可复核计算但禁止作为放行依据。关键结论沉淀为带哈希指纹的证据账本与可独立校验的证据包，统计算法持续通过已知值回归验证。 |
| **统一实时采集与健康治理** | 基于统一适配器契约接入 OPC UA、Modbus TCP/RTU、MQTT、串口量具、CMM DMIS 及 HTTP 轮询/安全 Webhook；内置断网缓冲、乱序/重复检测、时钟偏差告警与无硬件契约验收工具。 |
| **桌面工作台 + 无界面自动化** | 除桌面 GUI 外，提供无界面 CLI/SDK、只读本地 MCP stdio 服务、带版本与逐项哈希的 `.qda` 数据资产格式、规则包、插件扩展及须人工确认的可选 AI 辅助。 |

## 界面预览

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/screenshot-lot-shift.png" alt="批次与班次综合判定视图" width="100%" /><br />
      <sub><strong>批次 / 班次综合判定视图</strong>：汇总抽样决定、测量事件、判异记录、未关闭案例与量具门禁状态</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/screenshot-connectors.png" alt="实时采集与连接器健康诊断" width="100%" /><br />
      <sub><strong>实时采集健康诊断</strong>：实时监控断网缓冲/丢弃、乱序/重复、时钟偏差与连接档案校验</sub>
    </td>
  </tr>
</table>

```mermaid
flowchart LR
  A["表格 / SQL / 工业设备"] --> B["IE 与统计分析引擎"]
  B --> C["质量特性 · 量具门禁 · 批次判定"]
  C --> D["证据账本 / 多格式报告 / CLI · MCP"]
```

## 功能一览

| 模块 | 核心能力 |
| --- | --- |
| **IE 工业工程** | 时间研究、工作抽样、OEE、SMED、TPM、线平衡、价值流图（VSM）、人机作业、标准作业组合与技能约束排班 |
| **统计与质量分析** | SPC 控制图、过程能力、MSA/GR&R、假设检验、DOE、回归、可靠性、时间序列与预测 |
| **质量闭环与判定** | 质量特性绑定、量具放行门禁、批次/班次综合判定视图、改善案例、标准版本记录、8D、FMEA、控制计划与 PPAP |
| **实时采集与看板** | 统一适配器契约、OPC UA / Modbus TCP & RTU / MQTT / 串口量具 / CMM DMIS / HTTP & 安全 Webhook、断网缓冲、告警与可选实时看板 |
| **可复现与数据资产** | 已知值回归测试、抽样决定记录、判定凭证、独立可校验的证据包、带版本号和哈希的 `.qda` 数据资产容器 |
| **报告 · 接口 · 可选 AI** | PDF / Word / Excel / HTML 报告、CLI/SDK、本地只读 MCP 服务、规则包、插件扩展，以及本地 Ollama / OpenAI 兼容可选 AI 助手（调用留痕，人工确认后执行） |

完整功能索引可在软件内 **「帮助 → 使用指南」** 查看。

## 快速开始

**当前版本**: v4.9.0

### Linux

从 [GitHub Releases](https://github.com/chrisliuu345/AKIA-local/releases) 下载对应安装包与同名 `.sha256` 校验文件：

```bash
# AppImage（无 FUSE 环境可加 --appimage-extract-and-run）
sha256sum -c AKIA-4.9.0-x86_64.AppImage.sha256
chmod +x AKIA-4.9.0-x86_64.AppImage
./AKIA-4.9.0-x86_64.AppImage

# .deb（Debian / Ubuntu）
sha256sum -c AKIA-4.9.0-amd64.deb.sha256
sudo apt-get install ./AKIA-4.9.0-amd64.deb

# .rpm（Fedora / RHEL）
sha256sum -c AKIA-4.9.0-x86_64.rpm.sha256
sudo dnf install ./AKIA-4.9.0-x86_64.rpm
```

### Windows

从 [GitHub Releases](https://github.com/chrisliuu345/AKIA-local/releases) 下载 `AKIA-Setup-4.9.0.exe` 并双击安装。

### 从源码运行

需要 Python 3.11+（图表、数据库与工业连接器均为可选依赖，详见 `requirements-connectors.txt`）：

```bash
git clone https://github.com/chrisliuu345/AKIA-local.git
cd AKIA-local
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

<details>
<summary>关于预构建安装包</summary>

Linux（AppImage、`.deb`、`.rpm`）与 Windows（`AKIA-Setup-4.9.0.exe`）预构建安装包统一通过 [GitHub Releases](https://github.com/chrisliuu345/AKIA-local/releases) 分发；开发者亦可按上方命令直接从源码运行。打包构建脚本与硬件固件目录仅在维护者本地构建环境保留，不随公开源码仓库分发。

</details>

## 无界面接口与文档

```bash
.venv/bin/python -m akia_sdk tools --pretty
.venv/bin/python -m akia_sdk run \
  --input data.xlsx \
  --tool run_capability \
  --params '{"column":"直径","usl":10.4,"lsl":9.6}'
.venv/bin/python -m akia_sdk.mcp --project analysis.qap
```

无界面接口默认不加载第三方插件；MCP 服务基于 stdio，启动时绑定单一只读数据源。

| 文档 | 说明 |
| --- | --- |
| [CLI / SDK](docs/sdk-cli.md) · [MCP 服务](docs/mcp.md) | 命令行、编程调用与只读本地 MCP 接口 |
| [实时采集适配器契约](docs/acquisition-adapter.md) | 协议接入、配置档案、健康诊断与一致性验收 |
| [插件开发](docs/plugin-development.md) · [插件数据源契约](docs/plugin-data-source.md) | 脚手架、能力声明与数据源接口规范 |
| [本地数据资产 `.qda`](docs/data-assets.md) · [规则包](docs/rule-packs.md) | 可迁移数据容器与版本化规则包格式 |
| [智能辅助与模型审计](docs/intelligent-assistance.md) | 可选 AI 边界、人工确认与本地调用审计 |
| [依赖与发布管理](docs/dependency-management.md) · [标准数据验证](docs/standards-validation.md) | 哈希锁文件、构建发布与 AQL 标准复核状态 |
| [算法已知值验证](KNOWN_VALUES.md) · [路线图](ROADMAP.md) | 已知值基准测试约定与后续版本规划 |

## 开发与贡献

```bash
.venv/bin/ruff check .
.venv/bin/python tools/check_version.py
.venv/bin/python tools/check_dependencies.py
.venv/bin/python tools/check_aql_reference.py
.venv/bin/python tools/check_adapter_conformance.py --all-simulators
.venv/bin/python tools/run_tests.py --quiet
```

测试按文件逐进程运行以隔离 Qt 与数值计算资源；GUI 测试使用 `QT_QPA_PLATFORM=offscreen`。

<details>
<summary>目录结构</summary>

```text
analysis/    统计算法与领域分析引擎（无 Qt 依赖）
core/        核心数据模型、工作流、证据链与服务
ui/          PySide6 桌面界面与页签注册表
output/      报告与图表引擎
server/      可选本地实时看板服务
config/      默认配置、模板与内置帮助
connectors/  数据库、设备与工业协议连接器
tests/       单元、集成与离屏界面回归测试
tools/       测试编排、契约验收、基准与发布工具
```

</details>

欢迎通过 [Issues](https://github.com/chrisliuu345/AKIA-local/issues) 反馈缺陷或提交 Pull Request：

- 提交前请通过相关逐文件测试、`ruff check .` 与 `tools/check_version.py`；统计算法改动请补充已知值或边界测试。
- 切勿在公开 Issue 或 PR 中附带真实生产数据、密钥或个人敏感信息。
- 安全漏洞请通过 GitHub 私密漏洞报告功能联系维护者，勿公开披露利用细节。

## 许可证

AKIA 采用 **双许可模式（Dual Licensing）**，版权归属 `Copyright © 2026 AKIA Authors (chrisliuu345)`：

- **开源授权**：[GNU Affero General Public License v3.0 或更高版本（AGPL-3.0-or-later）](LICENSE)
- **商业授权**：[AKIA 商业授权协议（COMMERCIAL-LICENSE.md）](COMMERCIAL-LICENSE.md)（适用于闭源集成、OEM 硬件嵌入或豁免 AGPL 第 13 条网络交互源码公开义务等场景）

版权与归属说明见 [NOTICE](NOTICE)。第三方依赖、算法参考文献及外部插件分别遵循其各自许可证。
