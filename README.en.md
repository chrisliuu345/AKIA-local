<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/logo_wordmark_light.png" />
  <source media="(prefers-color-scheme: light)" srcset="assets/logo_wordmark.png" />
  <img src="assets/logo_wordmark.png" alt="AKIA" width="220" />
</picture>

<h1>AKIA — Open-Source, Local-First IE &amp; Quality Analysis Workbench</h1>

<p>Unifying industrial engineering, statistical quality analysis, real-time acquisition, and verifiable evidence chains in one offline desktop workbench.</p>

<p>
  <a href="README.md"><img src="https://img.shields.io/badge/%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-6e7681?style=for-the-badge" alt="简体中文" /></a>&nbsp;&nbsp;
  <a href="README.en.md"><img src="https://img.shields.io/badge/English-1f6feb?style=for-the-badge" alt="English" /></a>
</p>

<p>
  <a href="https://github.com/chrisliuu345/AKIA-local/actions/workflows/ci.yml"><img src="https://github.com/chrisliuu345/AKIA-local/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="https://github.com/chrisliuu345/AKIA-local/releases"><img src="https://img.shields.io/badge/release-v4.9.0-2da44e.svg" alt="Release v4.9.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0%20%7C%20Commercial-blue.svg" alt="License: AGPL-3.0 | Commercial" /></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.11%2B-blue.svg" alt="Python 3.11+" /></a>
</p>

<p>
  <a href="#why-akia">Why AKIA</a> ·
  <a href="#visual-showcase">Screenshots</a> ·
  <a href="#capabilities">Capabilities</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#headless-interfaces--documentation">CLI / SDK / MCP</a> ·
  <a href="ROADMAP.en.md">Roadmap</a> ·
  <a href="https://github.com/chrisliuu345/AKIA-local/releases">Releases</a>
</p>

<br />

<img src="docs/images/screenshot-spc.png" alt="AKIA SPC control chart with gauge release gating" width="92%" />

</div>

---

## Why AKIA

> No account, no subscription, no online activation. Core analysis runs offline by default, keeping your data and credentials on your own machine.

| Differentiator | Details |
| --- | --- |
| **Local-First & Private by Default** | Zero outbound traffic by default; sensitive credentials are stored encrypted via the keyring. Network connections happen only when you explicitly configure devices, dashboards, databases, or external models. |
| **Unified IE + Quality Workbench** | Time study, OEE, line balancing, VSM, and skill-constrained scheduling share the same project context as SPC, capability, MSA, DOE, reliability, and FMEA/CP/PPAP/8D — no repetitive import/export between tools. |
| **Gauge Gating & Verifiable Evidence** | Quality characteristics link specifications, control limits, and GR&R conclusions; when a gauge fails gating, calculations remain reviewable but cannot authorize release. Decisions are recorded in a hashed evidence ledger and independently verifiable evidence packs, backed by known-value tests. |
| **Unified Real-Time Acquisition** | Connects OPC UA, Modbus TCP/RTU, MQTT, serial gauges, CMM DMIS, and HTTP poll / authenticated webhooks under one adapter contract with bounded offline buffering, out-of-order/dedup detection, clock-skew alerts, and a hardware-free conformance checker. |
| **Desktop + Headless Automation** | Ships with a full desktop GUI alongside a headless CLI/SDK, a read-only local MCP stdio service, versioned & hashed `.qda` data asset containers, rule packs, plugin extensions, and optional AI assistance requiring human confirmation. |

## Visual Showcase

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/images/screenshot-lot-shift.png" alt="Consolidated lot and shift judgement view" width="100%" /><br />
      <sub><strong>Lot / Shift Judgement View</strong>: aggregates sampling decisions, measurement events, OOC alerts, open cases, and gauge gates</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/images/screenshot-connectors.png" alt="Real-time acquisition health diagnostics" width="100%" /><br />
      <sub><strong>Acquisition Health Diagnostics</strong>: monitors offline buffers/drops, out-of-order/duplicates, clock skew, and profile validation</sub>
    </td>
  </tr>
</table>

```mermaid
flowchart LR
  A["Spreadsheets / SQL / Field Devices"] --> B["IE & Statistical Engines"]
  B --> C["Characteristics · Gauge Gate · Lot View"]
  C --> D["Evidence Ledger / Reports / CLI · MCP"]
```

## Capabilities

| Module | Core Capabilities |
| --- | --- |
| **Industrial Engineering** | Time study, work sampling, OEE, SMED, TPM, line balancing, value-stream mapping (VSM), worker-machine charts, standard-work combinations, and skill-constrained scheduling |
| **Statistics & Quality** | SPC control charts, process capability, MSA/GR&R, hypothesis testing, DOE, regression, reliability, time series, and forecasting |
| **Closed-Loop Quality** | Quality characteristic binding, configurable gauge release gating, lot/shift judgement view, improvement cases, standard versioning, 8D, FMEA, control plans, and PPAP |
| **Live Acquisition & Dashboards** | Unified adapter contract, OPC UA / Modbus TCP & RTU / MQTT / serial gauges / CMM DMIS / HTTP & authenticated webhooks, offline buffering, alerts, and optional live dashboards |
| **Reproducibility & Assets** | Known-value regression tests, recorded sampling decisions, conclusion credentials, verifiable evidence packs, and versioned/hashed `.qda` data assets |
| **Reports · APIs · Optional AI** | PDF / Word / Excel / HTML reports, CLI/SDK, read-only local MCP service, rule packs, plugins, and optional local Ollama / OpenAI-compatible AI assistance (audited, advisory pending human review) |

See **Help → User Guide** inside the application for the complete feature reference.

## Quick Start

Current: v4.9.0

### Linux

Download the package and matching `.sha256` checksum from [GitHub Releases](https://github.com/chrisliuu345/AKIA-local/releases):

```bash
# AppImage (use --appimage-extract-and-run if FUSE is unavailable)
sha256sum -c AKIA-4.9.0-x86_64.AppImage.sha256
chmod +x AKIA-4.9.0-x86_64.AppImage
./AKIA-4.9.0-x86_64.AppImage

# .deb (Debian / Ubuntu)
sha256sum -c AKIA-4.9.0-amd64.deb.sha256
sudo apt-get install ./AKIA-4.9.0-amd64.deb

# .rpm (Fedora / RHEL)
sha256sum -c AKIA-4.9.0-x86_64.rpm.sha256
sudo dnf install ./AKIA-4.9.0-x86_64.rpm
```

### Windows

Download `AKIA-Setup-4.9.0.exe` from [GitHub Releases](https://github.com/chrisliuu345/AKIA-local/releases) and run the installer.

### Run from Source

Requires Python 3.11+ (charting, database, and industrial-connector packages are optional; see `requirements-connectors.txt`):

```bash
git clone https://github.com/chrisliuu345/AKIA-local.git
cd AKIA-local
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

<details>
<summary>About prebuilt installers</summary>

Prebuilt Linux (AppImage, `.deb`, `.rpm`) and Windows (`AKIA-Setup-4.9.0.exe`) installers are distributed via [GitHub Releases](https://github.com/chrisliuu345/AKIA-local/releases); developers can also run directly from source using the commands above. Maintainer packaging scripts and hardware firmware directories are kept local-only and are not distributed in the public source repository.

</details>

## Headless Interfaces & Documentation

```bash
.venv/bin/python -m akia_sdk tools --pretty
.venv/bin/python -m akia_sdk run \
  --input data.xlsx \
  --tool run_capability \
  --params '{"column":"diameter","usl":10.4,"lsl":9.6}'
.venv/bin/python -m akia_sdk.mcp --project analysis.qap
```

Headless interfaces do not load third-party plugins by default. The MCP service uses stdio and binds to a single read-only data source at startup.

| Documentation | Scope |
| --- | --- |
| [CLI / SDK](docs/sdk-cli.md) · [MCP service](docs/mcp.md) | Command-line automation, Python SDK, and read-only local MCP |
| [Real-time acquisition contract](docs/acquisition-adapter.md) | Protocol integration, profiles, diagnostics, and conformance checks |
| [Plugin development](docs/plugin-development.md) · [Plugin data-source contract](docs/plugin-data-source.md) | Scaffolding, capabilities, and data-source APIs |
| [Local data assets `.qda`](docs/data-assets.md) · [Rule packs](docs/rule-packs.md) | Portable data containers and versioned rule packs |
| [Intelligent assistance & auditing](docs/intelligent-assistance.md) | Optional AI boundaries, human confirmation, and local call auditing |
| [Dependency & release management](docs/dependency-management.md) · [Standards validation](docs/standards-validation.md) | Hashed locks, packaging provenance, and AQL review status |
| [Known-value validation](KNOWN_VALUES.md) · [Roadmap](ROADMAP.en.md) | Reference-value testing conventions and upcoming releases |

## Development & Contributing

```bash
.venv/bin/ruff check .
.venv/bin/python tools/check_version.py
.venv/bin/python tools/check_dependencies.py
.venv/bin/python tools/check_aql_reference.py
.venv/bin/python tools/check_adapter_conformance.py --all-simulators
.venv/bin/python tools/run_tests.py --quiet
```

Tests run one file per process to isolate Qt and numerical workloads. GUI tests use `QT_QPA_PLATFORM=offscreen`.

<details>
<summary>Project Layout</summary>

```text
analysis/    Statistical and domain-analysis engines (no Qt dependency)
core/        Core data models, workflows, evidence chain, and services
ui/          PySide6 desktop interface and tab registry
output/      Reports and charting engine
server/      Optional local live dashboard service
config/      Default configuration, templates, and in-app help
connectors/  Database, device, and industrial-protocol connectors
tests/       Unit, integration, and offscreen UI regression tests
tools/       Test runner, conformance checker, benchmarks, and release tools
```

</details>

Bug reports, use cases, and pull requests are welcome via [Issues](https://github.com/chrisliuu345/AKIA-local/issues):

- Run the relevant per-file tests, `ruff check .`, and `tools/check_version.py` before submitting; include known-value or boundary tests for statistical changes.
- Do not include production data, credentials, or personal information in public issues or pull requests.
- Report security vulnerabilities privately via GitHub Security Advisories instead of public disclosure.

## License

AKIA is **dual-licensed** (`Copyright © 2026 AKIA Authors (chrisliuu345)`):

- **Open-Source License**: [GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)](LICENSE)
- **Commercial License**: [AKIA Commercial License (COMMERCIAL-LICENSE.md)](COMMERCIAL-LICENSE.md) (for proprietary/closed-source redistribution, OEM hardware embedding, or exemption from AGPL Section 13 network-interaction source disclosure)

See [NOTICE](NOTICE) for copyright and attribution notices. Third-party dependencies, algorithm references, and external plugins remain under their own licenses.
