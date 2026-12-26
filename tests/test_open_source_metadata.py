"""公开双许可定位（AGPL-3.0-or-later + Commercial）与元数据回归测试。"""

from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parent.parent
PUBLIC_DOCS = (
    ROOT / "README.md",
    ROOT / "README.en.md",
    ROOT / "ROADMAP.md",
    ROOT / "ROADMAP.en.md",
)
RETIRED_POSITIONING = (
    "personal-subscription",
    "个人订阅级",
    "all rights reserved",
    "闭源商业软件",
    "AKIM IE/Quality",
)


def test_dual_license_and_notice():
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    commercial_text = (ROOT / "COMMERCIAL-LICENSE.md").read_text(encoding="utf-8")
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")

    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in license_text
    assert "Version 3, 19 November 2007" in license_text
    assert "END OF TERMS AND CONDITIONS" in license_text
    assert "AGPL-3.0-or-later" in commercial_text
    assert "AKIA Authors (chrisliuu345)" in commercial_text
    assert "Copyright 2026 AKIA Authors (chrisliuu345)" in notice
    assert "AGPL-3.0-or-later" in notice


def test_public_docs_use_dual_license_positioning():
    for path in PUBLIC_DOCS:
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()
        for phrase in RETIRED_POSITIONING:
            assert phrase.lower() not in lowered, (
                f"{path.name} 仍包含已退役定位: {phrase}"
            )

    for name in ("README.md", "README.en.md"):
        doc = (ROOT / name).read_text(encoding="utf-8")
        assert "LICENSE" in doc
        assert "COMMERCIAL-LICENSE.md" in doc
        assert "AGPL" in doc


def test_program_metadata_uses_open_source_identity():
    from config.settings import APP_FULL_NAME

    assert "Open-source" in APP_FULL_NAME
    assert "Personal IE" in APP_FULL_NAME

    for rel in ("version_info.txt", "build_pyinstaller.py"):
        path = ROOT / rel
        if rel == "build_pyinstaller.py" and not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        assert "AGPL-3.0-or-later" in text
        assert "AKIA Authors" in text


def test_distribution_includes_license_and_notice():
    build_path = ROOT / "build_pyinstaller.py"
    installer_path = ROOT / "packaging" / "AKIA-installer.iss"
    if not build_path.exists() or not installer_path.exists():
        pytest.skip("本地构建脚本未纳入远端公开仓库")
    build_script = build_path.read_text(encoding="utf-8")
    installer = installer_path.read_text(encoding="utf-8")

    assert '("LICENSE", ".")' in build_script
    assert '("COMMERCIAL-LICENSE.md", ".")' in build_script
    assert '("NOTICE", ".")' in build_script
    assert r"LicenseFile=..\LICENSE" in installer
