"""凭据脱敏与安全校验辅助（v4.9.0 Phase 0 & 复审加固；v4.9.1 下沉至 core 解除循环依赖）。

集中处理 URL 凭据拦截、无重定向安全 HTTP 请求、日志/健康快照错误脱敏和
嵌套配置敏感键识别，避免密码、令牌或私钥明文落盘或经健康对话框/日志泄漏。
"""
from __future__ import annotations

import re
import urllib.error
import urllib.request
from urllib.parse import urlparse

# 顶层与嵌套配置中均需加密保护的敏感键（后缀或精确裸键名）
SENSITIVE_EXACT_KEYS = frozenset({
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "passphrase",
    "private_key",
    "access_token",
    "refresh_token",
    "auth_token",
    "hmac_secret",
    "client_secret",
    "authorization",
})
SENSITIVE_SUFFIXES = (
    "_password",
    "_passwd",
    "_secret",
    "_token",
    "_api_key",
    "_passphrase",
    "_private_key",
)

# 脱敏正则：仅匹配 authority 段内的 user:pass@ 与 user@（不跨越 ?/#，贪婪吃掉密码中的 @）
_URL_USERPASS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://)([^/\s?#@:]+):([^/\s?#]+)@")
_URL_USERONLY_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.\-]*://)([^/\s?#]+)@")
_AUTH_HDR_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/]+=*")
_KV_SECRET_RE = re.compile(
    r"""(?i)(["']?\b[A-Za-z0-9_]*(?:password|passwd|token|secret|api_key|apikey|passphrase|private_key|authorization)\b["']?)"""
    r"""(\s*[:=]\s*["']?)([^\s,;\"'&}]+)"""
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """禁用自动 3xx 重定向，防止绕过 scheme 校验或跨源泄漏 Authorization 头。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"安全策略禁止自动跟随 HTTP 重定向 ({code})",
            headers,
            fp,
        )


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def urlopen_no_redirect(req, timeout: float = 5.0):
    """发起禁止自动重定向的 HTTP(S) 请求（测试直接 patch 本函数作为接缝）。"""
    return _NO_REDIRECT_OPENER.open(req, timeout=timeout)


def is_nested_secret_key(key: str) -> bool:
    """判断配置键名（含连接器嵌套键）是否为敏感凭据键。"""
    k = str(key or "").strip().lower()
    if not k or k.endswith(("_enc", "_ref")):
        return False
    return k in SENSITIVE_EXACT_KEYS or any(k.endswith(s) for s in SENSITIVE_SUFFIXES)


def url_has_embedded_credentials(url: str) -> bool:
    """检测 URL/端点字符串 authority 段是否携带明文 `user:pass@` 或 `user@` 用户信息。"""
    text = str(url or "").strip()
    if not text:
        return False
    try:
        parsed = urlparse(text)
    except ValueError:
        return bool(_URL_USERPASS_RE.search(text) or _URL_USERONLY_RE.search(text))
    if parsed.scheme and parsed.netloc:
        return bool(parsed.username is not None or parsed.password is not None or "@" in parsed.netloc)
    return bool(_URL_USERPASS_RE.search(text) or _URL_USERONLY_RE.search(text))


def sanitize_error_text(text: object, max_len: int = 300) -> str:
    """脱敏异常或诊断文本中的凭据片段并截断长度。"""
    raw = str(text or "")
    cleaned = _URL_USERPASS_RE.sub(r"\1***:***@", raw)
    cleaned = _URL_USERONLY_RE.sub(r"\1***@", cleaned)
    cleaned = _AUTH_HDR_RE.sub(r"\1 ***", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1\2***", cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len] + "…"
    return cleaned


def strip_secrets_from_config(obj):
    """递归移除/遮蔽配置字典中的敏感键、密文及 URL 凭据，用于脱敏模板导出。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if is_nested_secret_key(kl) or kl.endswith("_enc"):
                continue
            out[k] = strip_secrets_from_config(v)
        return out
    if isinstance(obj, list):
        return [strip_secrets_from_config(item) for item in obj]
    if isinstance(obj, str) and url_has_embedded_credentials(obj):
        return sanitize_error_text(obj, max_len=len(obj) + 16)
    return obj
