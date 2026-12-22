# AKIA

[中文](README.md) | [English](README.en.md) | [Roadmap](ROADMAP.en.md) | [Releases](https://github.com/chrisliuu345/AKIA-local/releases) | [Issues](https://github.com/chrisliuu345/AKIA-local/issues)

[![CI](https://github.com/chrisliuu345/AKIA-local/actions/workflows/ci.yml/badge.svg)](https://github.com/chrisliuu345/AKIA-local/actions/workflows/ci.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)

AKIA is an open-source, local-first desktop application for personal industrial engineering (IE) and quality analysis. It brings statistical process control, measurement system analysis, design of experiments, reliability, IE methods, and improvement-case management into one offline desktop workspace.

Current version: v4.9.0.

AKIA requires no account, subscription, or online activation. Data stays on your machine by default; network connections are made only when you explicitly configure a cloud model, database, dashboard, or external device.

## Features

- **IE toolkit**: time study, OEE, SMED, TPM, line balancing, value-stream mapping, and skill-constrained scheduling.
- **Statistics and quality**: SPC, process capability, MSA, hypothesis testing, DOE, reliability, time series, and forecasting.
- **Improvement workflow**: improvement cases, standard versioning, evidence ledgers, 8D, FMEA, control plans, and PPAP; links quality characteristics with specifications, control limits, and MSA conclusions, enforces configurable gauge release gating, and provides a consolidated lot/shift judgement view.
- **Live analysis and acquisition**: live SPC, a unified real-time acquisition adapter contract (OPC UA, Modbus TCP/RTU, MQTT, serial gauge, CMM DMIS, HTTP poll / authenticated webhook), connection profiles with encrypted secret references, bounded offline buffering with out-of-order/clock-skew checks, line topology, alerts, and dashboards.
- **Reproducible results**: known-value tests, recorded sampling decisions, conclusion credentials, and independently verifiable evidence packs.
- **Optional AI assistant**: local Ollama or user-supplied OpenAI-compatible services, encrypted credentials, local model-call auditing, and explicitly enabled online scoring and anomaly assistance that remains advisory pending human review.
- **Local data assets**: export and migrate worksheets, quality characteristics, lots, standard-time records, and domain data in a versioned `.qda` container with per-file hashes.
- **Reports and extensions**: PDF, Word, Excel, and HTML reports, plus plugin-based data sources and tools.
- **Open interfaces**: headless CLI/SDK, a local MCP stdio service, versioned rule packs, and a plugin scaffold.
- **Release security**: archive resource limits, hashed dependency locks, third-party license notices, dependency auditing, and release provenance.

The in-app guide under Help → User Guide provides the complete feature reference.

## Quick Start

### Linux

A Linux release includes an AppImage, a `.deb`, and a `.rpm`. Download the package and its `.sha256` file from [Releases](https://github.com/chrisliuu345/AKIA-local/releases).

AppImage:

```bash
sha256sum -c AKIA-4.9.0-x86_64.AppImage.sha256
chmod +x AKIA-4.9.0-x86_64.AppImage
./AKIA-4.9.0-x86_64.AppImage
```

On systems without FUSE, launch with `--appimage-extract-and-run`. To build the AppImage yourself, run `bash build_appimage.sh`; output is written to `build/`.

`.deb` and `.rpm`:

```bash
sha256sum -c AKIA-4.9.0-amd64.deb.sha256
sudo apt-get install ./AKIA-4.9.0-amd64.deb

sha256sum -c AKIA-4.9.0-x86_64.rpm.sha256
sudo dnf install ./AKIA-4.9.0-x86_64.rpm
```

Install the host tools in [Dependency and release management](docs/dependency-management.md), then run `bash build_deb_rpm.sh`. Output is written to `dist/`, and the program is installed under `/opt/akia`.

### Windows

On Windows, run:

```powershell
python build_pyinstaller.py --onefile
```

Then compile `packaging/AKIA-installer.iss` with Inno Setup.

### Run from Source

Python 3.11+ is required:

```bash
git clone https://github.com/chrisliuu345/AKIA-local.git
cd AKIA-local
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

Charting, database, and industrial-connector dependencies are optional. The application shows installation guidance when they are unavailable. Connector dependencies are listed in `requirements-connectors.txt`.

## Headless Interfaces

```bash
.venv/bin/python -m akia_sdk tools --pretty
.venv/bin/python -m akia_sdk run \
  --input data.xlsx \
  --tool run_capability \
  --params '{"column":"diameter","usl":10.4,"lsl":9.6}'
.venv/bin/python -m akia_sdk.mcp --project analysis.qap
```

Headless mode does not load third-party plugins by default. The MCP service binds one read-only data source at startup.

- [CLI / SDK](docs/sdk-cli.md)
- [MCP service](docs/mcp.md)
- [Intelligent assistance and model auditing](docs/intelligent-assistance.md)
- [Local data assets `.qda`](docs/data-assets.md)
- [Rule packs](docs/rule-packs.md)
- [Plugin development](docs/plugin-development.md)
- [Real-time acquisition adapter contract](docs/acquisition-adapter.md)
- [Dependency and release management](docs/dependency-management.md)
- [Standards validation](docs/standards-validation.md)

## Development

```bash
.venv/bin/ruff check .
python tools/check_version.py
python tools/check_dependencies.py
python tools/check_aql_reference.py
python tools/run_tests.py --quiet
```

Tests run one file per process to isolate Qt, numerical workloads, and memory use. GUI tests use `QT_QPA_PLATFORM=offscreen`.

Main build entry points:

- Linux: AppImage (`build_appimage.sh`), `.deb`, and `.rpm` (`build_deb_rpm.sh`). Host dependencies for the latter two are in `docs/dependency-management.md`.
- Windows: `build_pyinstaller.py` and `packaging/AKIA-installer.iss`
- CI and release gates: `.github/workflows/ci.yml`

## Project Layout

```text
analysis/    Statistical and domain-analysis engines
core/        Core data models, workflows, and services
ui/          PySide6 desktop interface
output/      Reports and chart output
server/      Optional live dashboard service
config/      Default configuration, templates, and in-app help
connectors/  Database, device, and industrial-protocol connectors
tests/       Unit, integration, and UI regression tests
tools/       Development, demo, benchmark, and release utilities
```

## Contributing

Issues with bug reports, use cases, and design proposals are welcome. Pull requests are also welcome.

- Run the relevant tests, `ruff check .`, and `python tools/check_version.py` before submitting.
- Changes to statistical algorithms should include known-value or boundary-condition tests.
- Do not post production data, credentials, or personal information in public issues.
- Report security vulnerabilities privately through GitHub's security advisory feature instead of disclosing them publicly.

See the [plugin data-source contract](docs/plugin-data-source.md) for extension interfaces and [KNOWN_VALUES.md](KNOWN_VALUES.md) for algorithm validation conventions.

## License

AKIA is released under the [Apache License 2.0](LICENSE), with attribution details in [NOTICE](NOTICE). Third-party dependencies, algorithm references, and external plugins retain their own licenses.
