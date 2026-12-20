"""v3.7.2 实时看板 UI — 与桌面主题一致性 / 字号可读性 / 渲染健壮性。"""
import re
from pathlib import Path

import pytest

HTML_PATH = Path("server/dashboard.html")


@pytest.fixture(scope="module")
def html() -> str:
    return HTML_PATH.read_text(encoding="utf-8")


def test_palette_matches_desktop_theme(html):
    """看板调色板必须与 ui/theme.py colors() 对齐。"""
    from ui.theme import colors

    theme = colors()
    for token in ("bg_body", "bg_card", "bg_header", "border", "text_primary",
                  "accent", "accent_bright"):
        value = theme[token].lower()
        assert value in html.lower(), f"看板缺少桌面主题色 {token}={value}"


def test_status_colors_and_spec_color(html):
    lowered = html.lower()
    assert "#3e9b68" in lowered      # 正常
    assert "#c4922a" in lowered      # 判异 / 超规格
    assert "#e00000" in lowered      # 离线 / 严重
    assert "#9a3a62" in lowered      # USL/LSL 规格线


def test_base_font_size_readable(html):
    """基准字号 ≥ 15px（旧版卡片标题仅 13px / 说明 11px，车间看不清）。"""
    match = re.search(r"--fs:\s*(\d+(?:\.\d+)?)px", html)
    assert match, "未定义 --fs 基准字号"
    assert float(match.group(1)) >= 15


def test_font_scale_control_present(html):
    """字号可调（车间大屏），并持久化到本地存储。"""
    assert "fs-up" in html and "fs-down" in html and "fs-reset" in html
    assert "localStorage" in html
    assert "--fs" in html and "--fs-chart" in html


def test_chinese_font_stack_declared(html):
    for family in ("Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC"):
        assert family in html


def test_hidpi_and_axis_rendering(html):
    """高 DPI 缩放 + 坐标轴刻度/网格 + 悬停提示，保证图表可读。"""
    assert "devicePixelRatio" in html
    assert "setTransform" in html
    assert "ResizeObserver" in html
    assert "tooltip" in html
    assert "规格带" in html or "rgba(231,76,60,.07)" in html


def test_interaction_contract_kept(html):
    """既有交互与后端契约保持不变。"""
    assert "wheel" in html and "dblclick" in html
    assert "mousedown" in html and "mousemove" in html
    assert "charts[key] = c;" in html
    assert "dev: device, ch" in html
    assert "/api/plant" in html and "/api/oee" in html and "/api/cost" in html
    assert "/api/downtime" in html and "/ws/stream" in html
    assert "USL" in html and "LSL" in html


def test_sections_and_empty_state(html):
    for section in ("产线拓扑", "实时 OEE", "成本损失", "实时控制图"):
        assert section in html
    assert "等待设备数据" in html
    assert "charts-empty" in html


def test_token_stays_out_of_url_and_reconnects(html):
    """v4.6.x 起令牌走 Cookie：页面不再把令牌拼进 WebSocket 地址，
    并且会把地址栏里残留的 token 参数抹掉。"""
    assert 'wsScheme + location.host + "/ws/stream"' in html
    assert "encodeURIComponent(TOKEN)" not in html
    assert 'searchParams.delete("token")' in html and "history.replaceState" in html
    assert "setTimeout(connect" in html        # 断线自动重连（不再整页刷新）
    assert "location.reload" not in html


def test_dashboard_script_never_reads_token_from_url(html):
    script = re.findall(r"<script>(.*?)</script>", html, re.S)[0]
    strip = re.search(r'if \(location\.search\.includes\("token="\)\) \{.*?\n\}', script, re.S)
    assert strip is not None, "地址栏 token= 清理块缺失"
    block = strip.group(0)
    assert 'clean.searchParams.delete("token");' in block and "history.replaceState(" in block
    assert not re.search(r"searchParams\.(get|getAll|has)\b|fetch\(|WebSocket", block)
    rest = script.replace(block, "", 1)
    for pat in (r"location\.search", r"location\.hash", r"URLSearchParams",
                r"searchParams\.(get|getAll|has)\b", r"document\.cookie",
                r"\bTOKEN\b", r"[?&]token=", r"""credentials\s*:\s*["']omit["']"""):
        assert not re.search(pat, rest), pat


def test_js_braces_balanced(html):
    """轻量语法兜底 — <script> 内花括号/圆括号配平（防止手改破坏页面）。"""
    script = re.findall(r"<script>(.*?)</script>", html, re.S)[0]
    for open_ch, close_ch in (("{", "}"), ("(", ")"), ("[", "]")):
        assert script.count(open_ch) == script.count(close_ch), \
            f"脚本 {open_ch}{close_ch} 不配平"


def test_no_external_assets(html):
    """离线工厂环境 — 不依赖 CDN / 外链字体。"""
    assert "http://cdn" not in html and "https://cdn" not in html
    assert "fonts.googleapis" not in html
