"""兼容重导出层 — 实际实现已下沉至 core.sanitize（解除 config/core ↔ connectors 循环依赖）。"""
from __future__ import annotations

from core.sanitize import (
    _AUTH_HDR_RE,
    _KV_SECRET_RE,
    _NO_REDIRECT_OPENER,
    _NoRedirectHandler,
    _URL_USERONLY_RE,
    _URL_USERPASS_RE,
    SENSITIVE_EXACT_KEYS,
    SENSITIVE_SUFFIXES,
    is_nested_secret_key,
    sanitize_error_text,
    strip_secrets_from_config,
    url_has_embedded_credentials,
    urlopen_no_redirect,
)

__all__ = [
    "SENSITIVE_EXACT_KEYS",
    "SENSITIVE_SUFFIXES",
    "_AUTH_HDR_RE",
    "_KV_SECRET_RE",
    "_NO_REDIRECT_OPENER",
    "_NoRedirectHandler",
    "_URL_USERONLY_RE",
    "_URL_USERPASS_RE",
    "is_nested_secret_key",
    "sanitize_error_text",
    "strip_secrets_from_config",
    "url_has_embedded_credentials",
    "urlopen_no_redirect",
]
