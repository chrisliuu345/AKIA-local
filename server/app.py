"""AKIA 实时 SPC 云看板 — FastAPI + WebSocket 独立服务。

用法:
    python -m server.app [--port 8765] [--host 127.0.0.1]

同进程数据源: 由主程序 `server.launcher` 以线程方式启动时共享 StreamBus +
TimeseriesStore；独立 CLI 时自动构建 Mock 采集演示流。
"""
import contextlib
import argparse
import asyncio
import ipaddress
import json
import logging
import math
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from core.streaming.bus import StreamBus
from core.storage.timeseries import TimeseriesStore, default_store_path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
# SQLite 把 LIMIT 负数当成「不限制」。接口上再收一层，避免一次拉完整库。
_HISTORY_LIMIT_MAX = 5000
# WebSocket 背压与连接数上限（v4.9.0 Phase 0 安全加固）
_WS_MAX_CLIENTS = 128
_WS_QUEUE_MAXSIZE = 64
_MAX_FIELD_LEN = 128

_STATIC = Path(__file__).parent / "dashboard.html"


def dashboard_config() -> dict:
    """从 user_config 读取看板绑定参数（v3.8.0-⑧）。

    - dashboard_host / dashboard_port: 监听地址（多机部署时才改为 0.0.0.0）
    - dashboard_token: 访问令牌（敏感键 → 经密钥库加密存储）
    未配置令牌时生成随机令牌并尝试加密保存。只监听回环地址时同样使用令牌，
    地址本身不携带令牌。
    """
    from config.settings import get_secret, get_setting

    host = str(get_setting("dashboard_host", DEFAULT_HOST) or DEFAULT_HOST).strip()
    try:
        port = int(get_setting("dashboard_port", DEFAULT_PORT) or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    token = str(get_secret("dashboard_token", "") or "").strip()
    if not token:
        token = secrets.token_urlsafe(24)
        try:
            from config.settings import save_config
            save_config({"dashboard_token": token})
        except Exception:
            logging.getLogger("AKIA.Dashboard").warning(
                "看板令牌未能加密保存，本次仍使用内存中的随机令牌")
    return {"host": host, "port": port, "token": token}


def dashboard_url(host: str, port: int, token: str | None = None) -> str:
    """看板访问地址。令牌不进入 URL，避免留在历史、日志和 Referer 里。

    ``token`` 只为兼容旧调用方保留，调用结果不包含它。
    """
    _ = token
    norm = str(host or "").strip()
    if ":" in norm and not norm.startswith("["):
        norm = f"[{norm}]"
    return f"http://{norm}:{port}/"


def dashboard_security_config() -> dict:
    """读取看板可选来源白名单（非回环部署时按需显式授权局域网 Host/Origin）。"""
    from config.settings import get_setting

    hosts = get_setting("dashboard_allowed_hosts", []) or []
    origins = get_setting("dashboard_allowed_origins", []) or []
    return {
        "allowed_hosts": [str(h).strip() for h in hosts if str(h).strip()],
        "allowed_origins": [str(o).strip() for o in origins if str(o).strip()],
    }


def _is_loopback_bind(host: str | None) -> bool:
    norm = (host or "").strip().lower().strip("[]")
    if norm == "localhost":
        return True
    if not norm:
        return False
    try:
        return ipaddress.ip_address(norm).is_loopback
    except ValueError:
        return False


def _normalize_host_port(host_header: str) -> tuple[str, int | None]:
    raw = (host_header or "").strip()
    if not raw or any(ch.isspace() or ch in "/\\@" for ch in raw):
        return "", None
    # 兼容裸 IPv6 地址（如 ::1）
    if raw.count(":") > 1 and not raw.startswith("["):
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            return "", None
        return str(addr).lower(), None
    try:
        parsed = urlparse(f"http://{raw}")
    except ValueError:
        return "", None
    if parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
        return "", None
    hostname = (parsed.hostname or "").lower().strip("[]")
    if not hostname:
        return "", None
    with contextlib.suppress(ValueError):
        hostname = str(ipaddress.ip_address(hostname)).lower()
    try:
        port = parsed.port
    except ValueError:
        return "", None
    return hostname, port


def _effective_port(scheme: str, port: int | None) -> int | None:
    if port is not None:
        return port
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return None


def _host_allowed(host_header: str, *, expected_port: int | None = None,
                  request_scheme: str = "http",
                  allowed_hosts: tuple[str, ...] = ()) -> bool:
    """校验 HTTP/WS Host 头，防御 DNS Rebinding 与无端口绕过。"""
    hostname, port = _normalize_host_port(host_header)
    if not hostname:
        return False
    eff_port = _effective_port((request_scheme or "http").lower(), port)
    allowed_set = set(LOOPBACK_HOSTS)
    if _is_loopback_bind(hostname):
        allowed_set.add(hostname)
    for item in allowed_hosts:
        ah, ap = _normalize_host_port(item)
        if not ah:
            continue
        if ap is not None:
            if ah == hostname and (eff_port == ap or port == ap):
                return True
        else:
            if ah == hostname:
                return True
            allowed_set.add(ah)
    if hostname not in allowed_set:
        return False
    if expected_port is not None:
        return eff_port == expected_port
    return True


def _origin_allowed(origin: str, *, expected_port: int | None = None,
                    allowed_origins: tuple[str, ...] = ()) -> bool:
    """严格校验 Origin 的 (scheme, hostname, port)，防御跨站与同机跨端口 CSWSH。"""
    if not origin:
        return True
    if origin.strip().lower() == "null":
        return False
    try:
        parsed = urlparse(origin.strip())
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False
    hostname = (parsed.hostname or "").lower().strip("[]")
    try:
        port = _effective_port(scheme, parsed.port)
    except ValueError:
        return False
    if not hostname:
        return False
    with contextlib.suppress(ValueError):
        hostname = str(ipaddress.ip_address(hostname)).lower()
    for raw_allowed in allowed_origins:
        try:
            ap = urlparse(str(raw_allowed).strip())
            a_scheme = (ap.scheme or "").lower()
            a_host = (ap.hostname or "").lower().strip("[]")
            a_port = _effective_port(a_scheme, ap.port)
        except ValueError:
            continue
        with contextlib.suppress(ValueError):
            a_host = str(ipaddress.ip_address(a_host)).lower()
        if a_scheme == scheme and a_host == hostname and a_port == port:
            return True
    if not _is_loopback_bind(hostname):
        return False
    if expected_port is not None and port != expected_port:
        return False
    return True


def _peer_loopback(host: str | None) -> bool:
    peer = (host or "").lower().removeprefix("::ffff:").strip("[]")
    return _is_loopback_bind(peer)


def _cookie_token(header: str) -> str:
    for part in (header or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == "akia_dashboard":
            return value
    return ""


def _apply_security_headers(response) -> None:
    """为看板响应补齐最小安全头（兼容内联脚本/样式）。"""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self' ws: wss:; frame-ancestors 'none'",
    )


def create_app(bus: StreamBus, store: TimeseriesStore | None = None,
               plant=None, oee=None, auth_token: str | None = None,
               downtime=None, *, bind_host: str = DEFAULT_HOST,
               bind_port: int | None = None,
               allowed_hosts: list[str] | tuple[str, ...] = (),
               allowed_origins: list[str] | tuple[str, ...] = (),
               max_ws_clients: int = _WS_MAX_CLIENTS,
               ws_queue_maxsize: int = _WS_QUEUE_MAXSIZE):
    from fastapi import FastAPI, WebSocket, WebSocketDisconnect
    from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
    from pydantic import BaseModel, Field, ValidationError

    if not _is_loopback_bind(bind_host) and not (auth_token and auth_token.strip()):
        raise ValueError("非回环监听地址必须配置 auth_token（拒绝匿名暴露实时看板）")

    allowed_hosts_t = tuple(str(h).strip() for h in (allowed_hosts or ()) if str(h).strip())
    allowed_origins_t = tuple(str(o).strip() for o in (allowed_origins or ()) if str(o).strip())
    ws_limit = max(1, int(max_ws_clients))
    ws_qmax = max(1, int(ws_queue_maxsize))
    active_ws: set[WebSocket] = set()
    ws_slots = 0

    class _DowntimePayload(BaseModel):
        line: str = Field(..., min_length=1, max_length=_MAX_FIELD_LEN)
        action: Literal["start", "end"] = "start"
        reason: str = Field(default="其他", max_length=_MAX_FIELD_LEN)
        device: str = Field(default="", max_length=_MAX_FIELD_LEN)

    @contextlib.asynccontextmanager
    async def _lifespan(_app):
        try:
            yield
        finally:
            sockets = list(active_ws)
            if sockets:
                await asyncio.gather(
                    *(ws.close(code=1001) for ws in sockets),
                    return_exceptions=True,
                )

    app = FastAPI(title="AKIA 实时看板", docs_url=None, redoc_url=None, lifespan=_lifespan)

    def _presented_token(headers) -> str:
        header = headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            return header[7:].strip()
        return _cookie_token(headers.get("cookie", ""))

    def _authorized(request) -> bool:
        """Bearer 或 Cookie。查询串里的令牌一律忽略，回环未配置令牌时放行。"""
        if not auth_token:
            return True
        supplied = _presented_token(request.headers)
        return bool(supplied) and secrets.compare_digest(supplied, auth_token)

    def _is_https_request(request) -> bool:
        scheme = (request.url.scheme or "").lower()
        fwd = (request.headers.get("x-forwarded-proto", "") or "").split(",")[0].strip().lower()
        return scheme == "https" or fwd == "https"

    @app.middleware("http")
    async def _auth_middleware(request, call_next):
        req_scheme = (request.url.scheme or "http").lower()
        if not _host_allowed(
            request.headers.get("host", ""),
            expected_port=bind_port,
            request_scheme=req_scheme,
            allowed_hosts=allowed_hosts_t,
        ):
            resp = PlainTextResponse("403 拒绝非允许的 Host 头", status_code=403)
            _apply_security_headers(resp)
            return resp
        if not _origin_allowed(
            request.headers.get("origin", ""),
            expected_port=bind_port,
            allowed_origins=allowed_origins_t,
        ):
            resp = PlainTextResponse("403 拒绝非允许来源", status_code=403)
            _apply_security_headers(resp)
            return resp
        host_name, _ = _normalize_host_port(request.headers.get("host", ""))
        has_proxy_hdr = any(
            request.headers.get(h)
            for h in (
                "x-forwarded-for",
                "forwarded",
                "x-real-ip",
                "x-forwarded-host",
                "x-forwarded-proto",
                "via",
            )
        )
        loopback_page = (
            request.method == "GET" and request.url.path == "/"
            and _peer_loopback(None if request.client is None else request.client.host)
            and _is_loopback_bind(host_name)
            and not has_proxy_hdr
        )
        if not loopback_page and not _authorized(request):
            resp = PlainTextResponse("401 未授权: 缺少或错误的看板访问令牌", status_code=401)
            _apply_security_headers(resp)
            return resp
        response = await call_next(request)
        _apply_security_headers(response)
        if loopback_page and auth_token:
            response.set_cookie(
                "akia_dashboard", auth_token, httponly=True,
                samesite="strict", secure=_is_https_request(request),
            )
        return response

    @app.get("/")
    async def index():
        return FileResponse(_STATIC)

    @app.get("/api/devices")
    async def devices():
        return {"topics": bus.topics()}

    @app.get("/api/history")
    async def history(device: str, channel: str | None = None,
                      since: float | None = None, limit: int = 500,
                      agg: str | None = None):
        """历史查询 — agg=1m 时返回分钟降采样（v3.8.0-⑥），否则原始点。"""
        limit = min(max(int(limit), 1), _HISTORY_LIMIT_MAX)
        if agg in ("1m", "1min", "minute") and store is not None:
            points = store.query_rollup(device, channel, since_ts=since, limit=limit)
            if points:
                return JSONResponse({"device": device, "agg": "1m",
                                     "samples": [p.as_dict() for p in points]})
        samples = []
        if store is not None:
            samples = store.query(device, channel, since_ts=since, limit=limit)
        if not samples:
            # 未入库(仅内存流)时回退总线缓冲
            samples = bus.recent(device, n=limit)
            if channel:
                samples = [s for s in samples if s.channel == channel]
        return JSONResponse({
            "device": device,
            "samples": [{"t": s.ts, "ch": s.channel, "v": s.value} for s in samples],
        })

    @app.get("/api/plant")
    async def plant_status():
        """产线拓扑 + 工位状态灯（绿/黄/红: 正常 / 判异·超规格 / 离线）。"""
        if plant is None:
            return JSONResponse({"lines": []})
        from core.streaming.live_spc import LiveSPC

        cfg = plant
        now = time.time()
        recent_data: dict[str, list] = {dev: bus.recent(dev, n=30) for dev in bus.topics()}
        stats = {}
        for dev, recent in recent_data.items():
            stale = bool(recent) and (now - recent[-1].ts) > 5.0
            stats[dev] = {"online": bool(recent) and not stale}
        ooc_live: dict[tuple[str, str], bool] = {}
        for line in cfg.lines:
            for st in line.stations:
                vals_by_ch: dict[str, list[float]] = {}
                for s in recent_data.get(st.device, []):
                    vals_by_ch.setdefault(s.channel, []).append(s.value)
                for ch in st.channels or []:
                    spc = LiveSPC("x", mode="imr", window=30, usl=st.usl, lsl=st.lsl)
                    frame = spc.feed(vals_by_ch.get(ch, []))
                    ooc_live[(st.device, ch)] = frame.ooc or frame.oos
        lines = []
        for line in cfg.lines:
            stations = []
            for st in line.stations:
                dev = st.device
                online = stats.get(dev, {}).get("online", False)
                alert = any(ooc_live.get((st.device, ch), False) for ch in st.channels or [])
                status = "red" if not online else ("yellow" if alert else "green")
                stations.append({"name": st.name, "device": dev,
                                 "channels": st.channels, "status": status,
                                 "online": online, "alert": alert,
                                 # v3.8.0: 规格线/节拍 → 看板控制图 USL·LSL 绘制
                                 "specs": {ch: {"usl": st.usl, "lsl": st.lsl}
                                           for ch in (st.channels or [])},
                                 "ideal_cycle_time_s": line.cycle_time_for(st)})
            lines.append({"name": line.name, "stations": stations,
                          "unit_cost": line.unit_cost,
                          "scrap_cost": line.loss_per_unit(),
                          "downtime_cost_per_min": line.downtime_cost_per_min,
                          "shift": line.shift})
        tracker = downtime if downtime is not None else getattr(oee, "downtime", None)
        return JSONResponse({
            "lines": lines,
            "downtime_reason_codes": list(getattr(tracker, "reason_codes", ()) or ()),
        })

    @app.get("/api/oee")
    async def oee_metrics():
        if oee is None:
            return JSONResponse({"lines": {}})
        payload = {"lines": oee.snapshot()}
        tracker = downtime if downtime is not None else getattr(oee, "downtime", None)
        if tracker is not None:
            window = float(getattr(oee, "window_s", 600.0))
            payload["downtime"] = tracker.snapshot(window)
        return JSONResponse(payload)

    @app.post("/api/downtime")
    async def downtime_action(payload: dict):
        """停机原因码记录（v3.8.0-⑤；v4.9.0 增加结构与产线白名单校验）。"""
        tracker = downtime if downtime is not None else getattr(oee, "downtime", None)
        if tracker is None:
            return JSONResponse({"ok": False, "error": "未启用停机追踪"}, status_code=400)
        try:
            body = _DowntimePayload.model_validate(payload)
        except ValidationError as exc:
            return JSONResponse(
                {"ok": False, "error": f"非法停机请求: {exc.errors()[0].get('msg', 'invalid')}"},
                status_code=400,
            )
        line = body.line.strip()
        if not line:
            return JSONResponse({"ok": False, "error": "缺少产线"}, status_code=400)
        if plant is not None:
            known_lines = {ln.name for ln in getattr(plant, "lines", []) or ()}
            if known_lines and line not in known_lines:
                return JSONResponse(
                    {"ok": False, "error": f"未知产线: {line}"}, status_code=400)
        if body.action == "end":
            rec = tracker.end(line)
            if rec is None:
                return JSONResponse({"ok": False, "error": "该产线未处于停机状态"},
                                    status_code=409)
            return JSONResponse({"ok": True, "ended": rec.reason,
                                 "seconds": round(rec.duration(), 2)})
        rec = tracker.start(line, body.reason.strip() or "其他",
                            device=body.device.strip())
        return JSONResponse({"ok": True, "reason": rec.reason, "start_ts": rec.start_ts})

    @app.get("/api/cost")
    async def cost_metrics():
        """成本损失估算（v3.8.0-④）— 超规格量 × 单件损失 + 停机成本。"""
        if plant is None:
            return JSONResponse({"lines": {}})
        from core.streaming.cost import CostAnalyzer

        samples_by_device = {dev: bus.recent(dev, n=5000) for dev in bus.topics()}
        snapshot = oee.snapshot() if oee is not None else None
        analyzer = CostAnalyzer(plant, downtime=getattr(oee, "downtime", None))
        return JSONResponse({"lines": analyzer.estimate(samples_by_device, snapshot)})

    @app.websocket("/ws/stream")
    async def stream(ws: WebSocket):
        nonlocal ws_slots
        ws_scheme = "https" if (ws.url.scheme or "").lower() == "wss" else "http"
        if not _host_allowed(
            ws.headers.get("host", ""),
            expected_port=bind_port,
            request_scheme=ws_scheme,
            allowed_hosts=allowed_hosts_t,
        ):
            await ws.close(code=1008)
            return
        if not _origin_allowed(
            ws.headers.get("origin", ""),
            expected_port=bind_port,
            allowed_origins=allowed_origins_t,
        ):
            await ws.close(code=1008)
            return
        if auth_token:
            supplied = _presented_token(ws.headers)
            if not (supplied and secrets.compare_digest(supplied, auth_token)):
                await ws.close(code=1008)
                return
        # 单事件循环内原子占位，防止 await ws.accept() 间隙的并发 TOCTOU
        if ws_slots >= ws_limit:
            await ws.close(code=1013)
            return
        ws_slots += 1
        unsub = None
        task = None
        try:
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue = asyncio.Queue(maxsize=ws_qmax)
            device = ws.query_params.get("device", "")

            def _enqueue_drop_oldest(item: str) -> None:
                if queue.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        queue.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(item)

            def on_batch(samples):
                if not samples:
                    return
                if device and samples[0].device != device:
                    return
                finite_rows = [
                    {"dev": s.device, "t": s.ts, "ch": s.channel, "v": s.value}
                    for s in samples
                    if math.isfinite(s.value) and math.isfinite(s.ts)
                ]
                if not finite_rows:
                    return
                payload = json.dumps(
                    {"type": "batch", "samples": finite_rows},
                    allow_nan=False,
                )
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(_enqueue_drop_oldest, payload)

            # 必须在 ws.accept() 发送 101 之前完成总线订阅，防止握手完成瞬间的 publish 漏广播。
            unsub = bus.subscribe(device or None, on_batch)
            await ws.accept()
            active_ws.add(ws)

            async def sender():
                try:
                    while True:
                        await ws.send_text(await queue.get())
                except asyncio.CancelledError:
                    raise
                except Exception:
                    with contextlib.suppress(Exception):
                        await ws.close()

            task = loop.create_task(sender())
            while True:
                await ws.receive_text()  # 客户端心跳/测试周期，断连即抛异常
        except WebSocketDisconnect:
            pass  # 客户端主动断开属正常路径
        finally:
            ws_slots -= 1
            active_ws.discard(ws)
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            if callable(unsub):
                unsub()
            with contextlib.suppress(Exception):
                await ws.close()

    return app


def start_thread(bus: StreamBus, store: TimeseriesStore | None = None,
                 host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                 plant=None, oee=None, auth_token: str | None = None,
                 downtime=None, *, allowed_hosts: list[str] | tuple[str, ...] = (),
                 allowed_origins: list[str] | tuple[str, ...] = ()):
    """在线程内启动 uvicorn — 桌面端菜单入口使用。"""
    import uvicorn

    app = create_app(bus, store, plant=plant, oee=oee, auth_token=auth_token,
                     downtime=downtime, bind_host=host, bind_port=port,
                     allowed_hosts=allowed_hosts, allowed_origins=allowed_origins)
    cfg = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(cfg)
    thread = threading.Thread(target=server.run, daemon=True,
                              name="akia-live-dashboard")
    thread.stop_server = lambda: setattr(server, "should_exit", True)  # 供外部停止
    thread.start()
    return thread


def stop_thread(thread, timeout: float = 5.0) -> None:
    if thread is None or not callable(getattr(thread, "stop_server", None)):
        return
    thread.stop_server()
    if thread.is_alive():
        thread.join(timeout=timeout)


def _read_cli_token(token_arg: str, token_file: str) -> str:
    """读取看板 CLI 令牌：优先 --token-file，其次环境变量，最后命令行参数或随机生成。"""
    if token_file:
        text = Path(token_file).read_text(encoding="utf-8").strip()
        if text:
            return text
    env_tok = os.environ.get("AKIA_DASHBOARD_TOKEN", "").strip()
    if env_tok:
        return env_tok
    if token_arg.strip():
        return token_arg.strip()
    return secrets.token_urlsafe(24)


if __name__ == "__main__":
    import uvicorn

    parser = argparse.ArgumentParser(description="AKIA 实时看板服务")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--token", default="",
                        help="访问令牌（不推荐经命令行传入；优先使用 AKIA_DASHBOARD_TOKEN 或 --token-file；留空自动生成随机令牌）")
    parser.add_argument("--token-file", default="",
                        help="从文件读取访问令牌，避免暴露于进程参数")
    parser.add_argument("--allowed-host", action="append", default=[],
                        help="额外允许的 Host 头（非回环部署可重复指定）")
    parser.add_argument("--allowed-origin", action="append", default=[],
                        help="额外允许的 Origin 来源（如 http://192.168.1.10:8765）")
    args = parser.parse_args()

    store = TimeseriesStore(default_store_path())
    bus = StreamBus()
    token = _read_cli_token(args.token, args.token_file)

    def _demo_source():
        from core.devices.driver import MockDriver
        from core.streaming.collector import IngestRunner
        runner = IngestRunner(bus, store, [MockDriver("demo-01", rate_hz=1.0)])
        runner.start()
        return runner

    _demo_source()
    print(f"AKIA 实时看板: {dashboard_url(args.host, args.port)}")
    print("访问令牌不在地址中。本机打开页面会写入 Cookie；其他客户端使用 Authorization: Bearer。")
    uvicorn.run(
        create_app(
            bus, store, auth_token=token, bind_host=args.host, bind_port=args.port,
            allowed_hosts=args.allowed_host, allowed_origins=args.allowed_origin,
        ),
        host=args.host, port=args.port, log_level="warning",
    )
