"""Local preview eligibility, sanitization, and provenance."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from agentconnect.cli.preview import (
    PLACEHOLDER,
    local_preview,
    excerpt,
    refuse_preview,
)
from agentconnect.config.models import TeamConfig
from tests.cli.test_cli import run_cli


def _config(**kwargs: object) -> TeamConfig:
    values: dict[str, object] = {
        "team": "demo",
        "store": "memory",
        "embeddings": "none",
        "host": "127.0.0.1",
        "port": 9000,
        "require_join_auth": True,
    }
    values.update(kwargs)
    return TeamConfig(**values)  # type: ignore[arg-type]


def test_excerpt_hides_secrets_and_structured_data() -> None:
    assert excerpt("hello from the writer") == "hello from the writer"
    assert excerpt("token=sk-abcdefghijklmnopqrstuvwxyz") == PLACEHOLDER
    assert excerpt("-----BEGIN PRIVATE KEY-----\nMIIB") == PLACEHOLDER
    assert excerpt({"task": "draft"}) == PLACEHOLDER
    assert excerpt(["a", "b"]) == PLACEHOLDER
    assert excerpt("x" * 9000) == PLACEHOLDER


def test_excerpt_neutralizes_control_and_bidi() -> None:
    text = excerpt("hello\x1b[31mSECRET\u202eworld")
    assert "\x1b" not in text
    assert "\u202e" not in text
    assert "hello" in text


def test_preview_buffer_requires_both_membership_ids() -> None:
    allowed = frozenset({"m-op", "m-writer"})
    message = {
        "kind": "request",
        "sender_membership_id": "m-op",
        "recipient_membership_id": "external",
        "content": "hello",
    }
    assert not local_preview(message, allowed)
    message["recipient_membership_id"] = "m-writer"
    assert local_preview(message, allowed) == "hello"
    message["sender_membership_id"] = "replacement"
    assert not local_preview(message, allowed)
    assert not local_preview(None, allowed)


def test_hide_secret_even_after_display_cutoff() -> None:
    for suffix in [
        " password: sensitive",
        " bearer abcdef123",
        " token=private",
        " https://user:pass@example.org",
    ]:
        assert excerpt("hello world " * 10 + suffix) == PLACEHOLDER
    assert excerpt('{"password":"test"}') == PLACEHOLDER


def test_refuse_preview_rejects_incompatible_modes() -> None:
    config = _config()
    with pytest.raises(ValueError, match="foreground only"):
        refuse_preview(config, detach=True, wait=False, as_json=False)
    with pytest.raises(ValueError, match="--json"):
        refuse_preview(config, detach=False, wait=False, as_json=True)
    with pytest.raises(ValueError, match="in-memory"):
        refuse_preview(
            _config(store="redis://127.0.0.1:6379/0"),
            detach=False,
            wait=False,
            as_json=False,
        )
    with pytest.raises(ValueError, match="require_join_auth"):
        refuse_preview(
            _config(require_join_auth=False),
            detach=False,
            wait=False,
            as_json=False,
        )


def test_up_json_requires_wait() -> None:
    p = run_cli("up", "--json")
    assert p.returncode != 0
    payload = p.stdout.strip()
    assert payload.startswith("{")
    assert "wait" in payload.lower()
    assert "\x1b[" not in p.stdout


def test_up_preview_with_detach_is_refused(tmp_path: Path) -> None:
    from agentconnect.config.loaders import dump_team_toml

    (tmp_path / "agentconnect.toml").write_text(
        dump_team_toml(_config()), encoding="utf-8"
    )
    p = run_cli("up", "--preview", "--detach", cwd=tmp_path)
    assert p.returncode != 0
    assert "foreground" in (p.stdout + p.stderr).lower()


def test_preview_refuses_non_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    with pytest.raises(ValueError, match="interactive terminal"):
        refuse_preview(_config(), detach=False, wait=False, as_json=False)
