"""Send a report to the session's Feishu chat (direct API, no Hermes imports)."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable

LOGGER = logging.getLogger(__name__)

_FEISHU_PREFIXES = ("oc_", "ou_", "on_")
_TIMEOUT = 10.0
_REDACTIONS = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{10,}"),
    re.compile(r"\b(?:gh[pousr]|github_pat)_[A-Za-z0-9_]{16,}"),
    re.compile(r"\bxox[abpro]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
)
# A skills diff is mostly long kebab-case paths. A blanket "32+ word chars" rule masked
# ``hermes-plugin-feature-development`` (33 chars) as ``***`` and the reader could no longer
# tell which skill changed — the path *is* the payload. Keep the guard for bare tokens but
# let a lowercase hyphenated slug through: credentials are mixed-case and digit-heavy.
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9_\-]{32,}\b")
_KEBAB_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)+")

_chat_lock = threading.Lock()
_chat_cache: dict[str, str | None] = {}
_token_lock = threading.Lock()
_token: dict[str, Any] = {"value": None, "expires": 0.0, "key": ""}


def candidate_state_dbs(home: Path | str) -> list[Path]:
    home = Path(home)
    candidates = [home / "state.db", home.parent / "state.db"]
    try:
        candidates += sorted((home.parent).glob("profiles/*/state.db"))
    except OSError:
        pass
    seen: set[str] = set()
    found: list[Path] = []
    for path in candidates:
        key = str(path)
        if key not in seen and path.exists():
            seen.add(key)
            found.append(path)
    return found


def resolve_chat_id(session_id: str, dbs: Iterable[Path] | None = None, *, home: Path | str) -> str | None:
    """Map a Hermes session id to a Feishu conversation id (None for CLI sessions)."""
    if not session_id:
        return None
    with _chat_lock:
        if session_id in _chat_cache:
            return _chat_cache[session_id]
    for db in dbs if dbs is not None else candidate_state_dbs(home):
        try:
            connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.0)
            try:
                row = connection.execute(
                    "SELECT chat_id, source FROM sessions WHERE id = ? LIMIT 1", (session_id,)
                ).fetchone()
            finally:
                connection.close()
        except (sqlite3.Error, OSError) as exc:
            LOGGER.debug("skillkeeper: chat lookup failed in %s: %s", db, exc)
            continue
        if row and str(row[1] or "") == "feishu" and str(row[0] or "").startswith(_FEISHU_PREFIXES):
            with _chat_lock:
                _chat_cache[session_id] = str(row[0])
            return str(row[0])
    return None


def reset_chat_cache() -> None:
    with _chat_lock:
        _chat_cache.clear()


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def feishu_credentials(home: Path | str) -> tuple[str, str, str]:
    """``(app_id, app_secret, domain)`` for this profile.

    The profile ``.env`` wins. A multiplexed gateway inherits the *root* ``FEISHU_APP_ID`` in
    ``os.environ``, and that app is not a member of the per-profile chats: posting with it
    fails with ``230002 Bot/User can NOT be out of the chat`` even though the chat id is
    right. Only when no ``.env`` names an app do we fall back to the environment.
    """
    home = Path(home)
    file_values: dict[str, str] = {}
    # <profile>/.env, then the Hermes root .env (<root>/.env), whichever names an app.
    for candidate in (home / ".env", home.parent / ".env", home.parent.parent / ".env"):
        if not candidate.exists():
            continue
        values = read_env_file(candidate)
        if values.get("FEISHU_APP_ID"):
            file_values = values
            break
    app_id = file_values.get("FEISHU_APP_ID") or os.environ.get("FEISHU_APP_ID", "")
    secret = file_values.get("FEISHU_APP_SECRET") or os.environ.get("FEISHU_APP_SECRET", "")
    domain = file_values.get("FEISHU_DOMAIN") or os.environ.get("FEISHU_DOMAIN", "feishu")
    return app_id, secret, domain


def _base_url(domain: str) -> str:
    return "https://open.larksuite.com" if domain.strip().lower() == "lark" else "https://open.feishu.cn"


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8", **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


def tenant_token(home: Path | str, *, post: Callable[..., dict[str, Any]] = _post_json) -> str | None:
    app_id, secret, domain = feishu_credentials(home)
    if not (app_id and secret):
        LOGGER.warning("skillkeeper: FEISHU_APP_ID/FEISHU_APP_SECRET missing; cannot notify")
        return None
    key = f"{app_id}:{domain}"
    with _token_lock:
        if _token["value"] and _token["key"] == key and time.time() < _token["expires"]:
            return str(_token["value"])
    try:
        data = post(
            f"{_base_url(domain)}/open-apis/auth/v3/tenant_access_token/internal",
            {"app_id": app_id, "app_secret": secret},
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        LOGGER.warning("skillkeeper: tenant token request failed: %s", exc)
        return None
    token = data.get("tenant_access_token")
    if data.get("code") != 0 or not token:
        LOGGER.warning("skillkeeper: tenant token rejected: %s", data.get("msg"))
        return None
    with _token_lock:
        _token.update(value=str(token), expires=time.time() + max(60, int(data.get("expire", 7200)) - 60), key=key)
    return str(token)


def _mask_long_token(match: re.Match[str]) -> str:
    """``***`` for a bare 32+ char token, unless it is a hyphenated lowercase slug."""
    token = match.group(0)
    return token if _KEBAB_SLUG.fullmatch(token) else "***"


def redact(text: str) -> str:
    out = text
    for pattern in _REDACTIONS:
        out = pattern.sub("***", out)
    return _LONG_TOKEN.sub(_mask_long_token, out)


# Feishu answers 400 with these codes when it is throttling, not when the payload is bad.
_RETRY_CODES = {99991400, 11232}


def _http_detail(exc: urllib.error.HTTPError) -> tuple[int | None, str]:
    """The ``code``/``msg`` Feishu put in the body, which the exception message drops."""
    try:
        body = json.loads(exc.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None, str(exc)
    return body.get("code"), str(body.get("msg") or exc)


def send_text(
    chat_id: str,
    text: str,
    *,
    home: Path | str,
    post: Callable[..., dict[str, Any]] = _post_json,
) -> str | None:
    """Post a plain-text message; returns the message id, or None (never raises)."""
    if not chat_id or not text.strip():
        return None
    token = tenant_token(home, post=post)
    if not token:
        return None
    _, _, domain = feishu_credentials(home)
    payload = {
        "receive_id": chat_id,
        "msg_type": "text",
        "content": json.dumps({"text": redact(text)[:4000]}, ensure_ascii=False),
    }
    url = f"{_base_url(domain)}/open-apis/im/v1/messages?receive_id_type=chat_id"
    headers = {"Authorization": f"Bearer {token}"}
    try:
        data = post(url, payload, headers)
    except urllib.error.HTTPError as exc:
        code, msg = _http_detail(exc)
        if code not in _RETRY_CODES:
            LOGGER.warning(
                "skillkeeper: send failed: chat=%s app=%s HTTP %s code=%s msg=%s",
                chat_id, feishu_credentials(home)[0][:12], exc.code, code, msg,
            )
            return None
        time.sleep(2.0)
        try:
            data = post(url, payload, headers)
        except Exception as retry_exc:  # noqa: BLE001 - a report must never break the pipeline
            LOGGER.warning("skillkeeper: send failed: HTTP %s code=%s msg=%s; retry: %s",
                           exc.code, code, msg, retry_exc)
            return None
    except Exception as exc:  # noqa: BLE001 - HTTPException must not escape into a pipeline
        LOGGER.warning("skillkeeper: send failed: %s", exc)
        return None
    if data.get("code") != 0:
        LOGGER.warning("skillkeeper: send rejected: %s", data.get("msg"))
        return None
    return str((data.get("data") or {}).get("message_id") or "")
