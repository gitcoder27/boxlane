"""Security utilities: secret redaction, chmod 600 credential storage, and input sanitization."""
from __future__ import annotations

import fcntl
import json
import os
import pathlib
import re
import threading
from typing import Any

from boxlane.paths import credentials_dir, ensure_dirs

SECRET_NAME = r"[\w.-]*(?:pass(?:word|wd)?|secret|token|api[_-]?key|private[_-]?key|credentials?)[\w.-]*"
SECRET_ASSIGNMENT_RE = re.compile(
    rf"""(?ix)((?<![\w.-]){SECRET_NAME}["']?[ \t]*[:=][ \t]*|--{SECRET_NAME}[ \t]+)"""
    r"""(?:"(?:\\.|[^"\n])*"|'[^'\n]*'|[^\s&;,}]+)"""
)
AUTH_HEADER_RE = re.compile(r"(?i)(\b(?:proxy-)?authorization[\"']?\s*[:=][ \t]*)[^\r\n]+")
URL_USERINFO_RE = re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/@]+@")
KEY_PREFIX_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|e2b_[A-Za-z0-9_-]{12,}|dtn_[A-Za-z0-9_-]{12,}|"
    r"sbx_[A-Za-z0-9_-]{12,}|fs_[A-Za-z0-9_-]{12,}|ib_[A-Za-z0-9_-]{12,}|"
    r"ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]{16,}|"
    r"ghu_[A-Za-z0-9]{16,}|ghr_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"glpat-[A-Za-z0-9_-]{12,}|npm_[A-Za-z0-9_-]{12,}|pypi-[A-Za-z0-9_-]{12,}|"
    r"AKIA[0-9A-Z]{16}|"
    r"ak-[A-Za-z0-9_-]{12,}|as-[A-Za-z0-9_-]{12,})\b"
)


def safe_key(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(name or "default")).strip("._-")
    return cleaned or "default"


def redact(
    text: str | None,
    max_len: int = 400,
    extra_secrets: list[str] | None = None,
    strip: bool = True,
) -> str:
    """Scrub tokens, API keys, auth headers, and URL credentials from untrusted strings."""
    s = str(text or "")
    if strip:
        s = s.strip()
    if not s:
        return ""
    if extra_secrets:
        for sec in extra_secrets:
            if sec and len(sec) >= 6:
                s = s.replace(sec, "[redacted]")
    s = AUTH_HEADER_RE.sub(r"\1[redacted]", s)
    s = URL_USERINFO_RE.sub(r"\1[redacted]@", s)
    s = SECRET_ASSIGNMENT_RE.sub(r"\1[redacted]", s)
    s = KEY_PREFIX_RE.sub("[redacted]", s)
    return s[:max_len]


def mask_secret(value: str | None) -> str:
    """Return a non-reversible masked preview for UI display (never leaks the full key)."""
    if not value:
        return ""
    v = value.strip()
    if len(v) <= 8:
        return "••••••••"
    return f"{v[:4]}••••{v[-4:]}"


def _cred_path(provider: str) -> pathlib.Path:
    return credentials_dir() / f"{safe_key(provider)}.json"


def save_credentials(provider: str, data: dict[str, Any]) -> pathlib.Path:
    """Atomically save provider credentials with mode 0600 inside ~/.config/boxlane/credentials/."""
    ensure_dirs()
    path = _cred_path(provider)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f".{path.name}.lock")
    lfd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lfd, fcntl.LOCK_EX)
        existing = load_credentials(provider)
        merged = dict(existing)
        for k, v in data.items():
            if v is None:
                merged.pop(k, None)
            elif isinstance(v, str):
                v = v.strip()
                if v:
                    merged[k] = v
                else:
                    merged.pop(k, None)
            else:
                merged[k] = v

        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            fd = os.open(str(tmp), os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_CLOEXEC, 0o600)
            try:
                os.write(fd, (json.dumps(merged, indent=2) + "\n").encode("utf-8"))
            finally:
                os.close(fd)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return path
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(lfd)
        except OSError:
            pass


def load_credentials(provider: str) -> dict[str, Any]:
    path = _cred_path(provider)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def delete_credentials(provider: str) -> bool:
    path = _cred_path(provider)
    if not path.parent.is_dir():
        return False
    lock_path = path.with_name(f".{path.name}.lock")
    try:
        lfd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(lfd, fcntl.LOCK_EX)
        if path.is_file():
            try:
                path.unlink()
                return True
            except OSError:
                return False
        return False
    finally:
        try:
            fcntl.flock(lfd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(lfd)
        except OSError:
            pass


def redacted_credentials_summary(provider: str, secret_fields: set[str] | None = None) -> dict[str, Any]:
    """Return credential presence and masked previews safe to send to the web UI."""
    creds = load_credentials(provider)
    secrets = secret_fields or {"api_key", "token", "password", "secret", "token_secret"}
    out: dict[str, Any] = {}
    for k, v in creds.items():
        if any(sf in k.lower() for sf in ("key", "token", "secret", "pass")) or k in secrets:
            out[k] = {"set": bool(v), "preview": mask_secret(str(v)) if v else ""}
        else:
            out[k] = {"set": bool(v), "value": v}
    return out
