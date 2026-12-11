from __future__ import annotations

import sqlite3
import urllib.error
from pathlib import Path

from skillkeeper import notify


def make_db(path: Path, rows: list[tuple[str, str, str]]) -> Path:
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, chat_id TEXT, source TEXT)")
        connection.executemany("INSERT INTO sessions VALUES (?, ?, ?)", rows)
        connection.commit()
    finally:
        connection.close()
    return path


def test_resolve_chat_id_prefers_feishu_rows(tmp_path: Path) -> None:
    notify.reset_chat_cache()
    db = make_db(
        tmp_path / "state.db",
        [
            ("chat-session", "oc_abc123", "feishu"),
            ("cli-session", "20261207_101010_abcdef", "cli"),
            ("bad-prefix", "local-1", "feishu"),
        ],
    )
    assert notify.resolve_chat_id("chat-session", [db], home=tmp_path) == "oc_abc123"
    assert notify.resolve_chat_id("cli-session", [db], home=tmp_path) is None
    assert notify.resolve_chat_id("bad-prefix", [db], home=tmp_path) is None
    assert notify.resolve_chat_id("missing", [db], home=tmp_path) is None


def test_resolve_chat_id_survives_a_missing_db(tmp_path: Path) -> None:
    notify.reset_chat_cache()
    assert notify.resolve_chat_id("x", [tmp_path / "nope.db"], home=tmp_path) is None


def test_credentials_come_from_env_or_dotenv(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".env").write_text(
        'FEISHU_APP_ID="cli_from_file"\nFEISHU_APP_SECRET=secret_from_file\nFEISHU_DOMAIN=feishu\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    monkeypatch.delenv("FEISHU_DOMAIN", raising=False)
    assert notify.feishu_credentials(tmp_path) == ("cli_from_file", "secret_from_file", "feishu")

    # The profile .env still wins: a multiplexed gateway exports the *root* app in the
    # environment, and that app is not in this profile's chats (Feishu 230002).
    monkeypatch.setenv("FEISHU_APP_ID", "cli_from_env")
    assert notify.feishu_credentials(tmp_path)[0] == "cli_from_file"


def test_credentials_fall_back_to_the_root_dotenv_then_the_environment(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "profiles" / "coder"
    profile.mkdir(parents=True)
    (tmp_path / ".env").write_text("FEISHU_APP_ID=cli_root\nFEISHU_APP_SECRET=sec_root\n", encoding="utf-8")
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    assert notify.feishu_credentials(profile)[0] == "cli_root"

    (tmp_path / ".env").unlink()
    monkeypatch.setenv("FEISHU_APP_ID", "cli_env")
    assert notify.feishu_credentials(profile)[0] == "cli_env"


def test_send_text_posts_and_redacts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_APP_ID", "cli_x")
    monkeypatch.setenv("FEISHU_APP_SECRET", "sec")
    monkeypatch.delenv("FEISHU_DOMAIN", raising=False)
    calls: list[tuple[str, dict, dict | None]] = []

    def fake_post(url: str, payload: dict, headers: dict | None = None) -> dict:
        calls.append((url, payload, headers))
        if "tenant_access_token" in url:
            return {"code": 0, "tenant_access_token": "tok-1", "expire": 7200}
        return {"code": 0, "data": {"message_id": "om_1"}}

    token_blob = "sk-" + "a" * 24
    result = notify.send_text(
        "oc_abc", f"hello {token_blob}", home=tmp_path, post=fake_post
    )
    assert result == "om_1"
    assert len(calls) == 2
    url, payload, headers = calls[1]
    assert "im/v1/messages" in url
    assert payload["receive_id"] == "oc_abc"
    assert token_blob not in payload["content"]
    assert headers and headers["Authorization"].startswith("Bearer ")


def test_send_text_without_credentials_is_silent(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("FEISHU_APP_ID", raising=False)
    monkeypatch.delenv("FEISHU_APP_SECRET", raising=False)
    assert notify.send_text("oc_abc", "hi", home=tmp_path) is None


def test_redact_masks_long_tokens() -> None:
    raw = "token=abcdefghijklmnopqrstuvwxyz0123456789 end"
    assert "abcdefghijklmnopqrstuvwxyz0123456789" not in notify.redact(raw)


def test_redact_keeps_a_long_skill_path() -> None:
    """The path is the payload: masking it made the report useless."""
    raw = "--- a/software-development/hermes-plugin-feature-development/SKILL.md"
    assert raw == notify.redact(raw)


def test_redact_still_masks_credential_shapes() -> None:
    for raw in (
        "sk-" + "a" * 24,
        "Bearer " + "a" * 24,
        "ghp_" + "a" * 24,
        "AKIAIOSFODNN7EXAMPLE",
    ):
        assert raw not in notify.redact(f"value {raw} end")


def _http_error(code: int, msg: str) -> urllib.error.HTTPError:
    import io
    import json as _json

    body = _json.dumps({"code": code, "msg": msg}).encode()
    return urllib.error.HTTPError("https://open.feishu.cn/x", 400, "Bad Request", None, io.BytesIO(body))


def test_send_text_retries_a_throttled_message(tmp_path: Path, monkeypatch) -> None:
    """Feishu throttling arrives as HTTP 400 with code 99991400; one retry gets it through."""
    monkeypatch.setenv("FEISHU_APP_ID", "cli_x")
    monkeypatch.setenv("FEISHU_APP_SECRET", "sec")
    monkeypatch.setattr(notify.time, "sleep", lambda seconds: None)
    attempts: list[int] = []

    def fake_post(url: str, payload: dict, headers: dict | None = None) -> dict:
        if "tenant_access_token" in url:
            return {"code": 0, "tenant_access_token": "tok", "expire": 7200}
        attempts.append(1)
        if len(attempts) == 1:
            raise _http_error(99991400, "frequency limit")
        return {"code": 0, "data": {"message_id": "om_retry"}}

    assert notify.send_text("oc_abc", "hi", home=tmp_path, post=fake_post) == "om_retry"
    assert len(attempts) == 2


def test_send_text_does_not_retry_a_rejected_message(tmp_path: Path, monkeypatch, caplog) -> None:
    monkeypatch.setenv("FEISHU_APP_ID", "cli_x")
    monkeypatch.setenv("FEISHU_APP_SECRET", "sec")
    attempts: list[int] = []

    def fake_post(url: str, payload: dict, headers: dict | None = None) -> dict:
        if "tenant_access_token" in url:
            return {"code": 0, "tenant_access_token": "tok", "expire": 7200}
        attempts.append(1)
        raise _http_error(230002, "bot is not in the chat")

    assert notify.send_text("oc_abc", "hi", home=tmp_path, post=fake_post) is None
    assert len(attempts) == 1
    assert "230002" in caplog.text and "bot is not in the chat" in caplog.text
