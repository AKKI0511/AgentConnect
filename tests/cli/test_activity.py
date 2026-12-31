"""Compact activity formatting, pairing, filtering, and bounded memory."""

from __future__ import annotations

import json

from agentconnect.cli.activity import ActivityPrinter
from agentconnect.cli.output import display_width


def _event(
    *,
    kind: str,
    at: str,
    actor: str,
    message_id: str,
    sender: str | None = None,
    recipient: str | None = None,
    outcome: str | None = None,
    attempt: int | None = None,
    state: str | None = None,
    parent_id: str | None = None,
    extra_detail: dict[str, object] | None = None,
) -> dict[str, object]:
    detail: dict[str, object] = {}
    if sender is not None:
        detail["sender"] = sender
    if recipient is not None:
        detail["recipient"] = recipient
    if outcome is not None:
        detail["outcome"] = outcome
    if attempt is not None:
        detail["attempt"] = attempt
    if state is not None:
        detail["state"] = state
    if extra_detail:
        detail.update(extra_detail)
    event: dict[str, object] = {
        "at": at,
        "type": kind,
        "trace_id": "11111111-1111-4111-8111-111111111111",
        "actor": actor,
        "actor_membership_id": "internal-should-not-leak",
        "message_id": message_id,
        "detail": detail,
    }
    if parent_id:
        event["parent_id"] = parent_id
    return event


def test_compact_pairs_reply_by_message_id_not_time() -> None:
    printer = ActivityPrinter(
        team="coding-team", origin="http://127.0.0.1:9000", color=False, width=80
    )
    asked = printer.lines_for_event(
        _event(
            kind="accepted",
            at="2026-10-07T14:32:01.000Z",
            actor="operator@coding-team",
            message_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            sender="operator@coding-team",
            recipient="codex@coding-team",
        )
    )
    later = printer.lines_for_event(
        _event(
            kind="accepted",
            at="2026-10-07T14:32:03.000Z",
            actor="codex@coding-team",
            message_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            sender="codex@coding-team",
            recipient="cursor@coding-team",
        )
    )
    replied = printer.lines_for_event(
        _event(
            kind="replied",
            at="2026-10-07T14:32:14.400Z",
            actor="codex@coding-team",
            message_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            outcome="completed",
        )
    )
    assert any(
        "asked" in line and "operator" in line and "codex" in line for line in asked
    )
    assert any("asked" in line and "cursor" in line for line in later)
    assert any("replied" in line and "13.4s" in line for line in replied)
    assert any("codex" in line and "operator" in line for line in replied)
    text = " ".join(replied)
    assert text.find("codex") < text.find("operator")
    assert "parent=" not in "".join(replied)


def test_missing_recipient_is_not_invented() -> None:
    printer = ActivityPrinter(
        team="demo", origin="http://127.0.0.1:9", color=False, width=80
    )
    lines = printer.lines_for_event(
        _event(
            kind="replied",
            at="2026-10-07T14:32:08Z",
            actor="writer@demo",
            message_id="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            outcome="completed",
        )
    )
    text = " ".join(lines)
    assert "replied" in text
    assert "->" not in text and "→" not in text


def test_json_lines_keep_full_ids_and_drop_internal_fields() -> None:
    printer = ActivityPrinter(
        team="demo",
        origin="http://127.0.0.1:9000",
        json_lines=True,
        color=True,
        width=40,
    )
    message_id = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    lines = printer.lines_for_event(
        _event(
            kind="accepted",
            at="2026-10-07T14:32:01Z",
            actor="operator@demo",
            message_id=message_id,
            sender="operator@demo",
            recipient="writer@demo",
        )
    )
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["message_id"] == message_id
    assert payload["team"] == "demo"
    assert payload["origin"] == "http://127.0.0.1:9000"
    assert "actor_membership_id" not in payload
    assert "\x1b[" not in lines[0]


def test_agent_filter_keeps_both_directions() -> None:
    printer = ActivityPrinter(
        team="demo", origin="http://127.0.0.1:9", agent="writer", color=False, width=80
    )
    keep = printer.lines_for_event(
        _event(
            kind="accepted",
            at="2026-10-07T14:32:01Z",
            actor="reader@demo",
            message_id="eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
            sender="reader@demo",
            recipient="writer@demo",
        )
    )
    drop = printer.lines_for_event(
        _event(
            kind="accepted",
            at="2026-10-07T14:32:02Z",
            actor="other@demo",
            message_id="ffffffff-ffff-4fff-8fff-ffffffffffff",
            sender="other@demo",
            recipient="someone@demo",
        )
    )
    assert keep
    assert not drop


def test_narrow_width_keeps_names_distinguishable() -> None:
    printer = ActivityPrinter(
        team="demo", origin="http://127.0.0.1:9", color=False, width=40
    )
    lines = printer.lines_for_event(
        _event(
            kind="accepted",
            at="2026-10-07T14:32:01Z",
            actor="long-writer-name@demo",
            message_id="12345678-1234-4123-8123-1234567890ab",
            sender="long-writer-name@demo",
            recipient="long-reader-name@demo",
        )
    )
    assert lines
    assert max(display_width(line) for line in lines) <= 40
    text = "".join(lines)
    assert "long-" in text
    left_right = [
        part
        for part in text.replace("→", " ").replace("->", " ").split()
        if "long" in part
    ]
    assert len(set(left_right)) >= 2


def test_unicode_names_remain_distinct() -> None:
    printer = ActivityPrinter(
        team="demo", origin="http://127.0.0.1:9", color=False, width=36
    )
    lines = printer.lines_for_event(
        _event(
            kind="accepted",
            at="2026-10-07T14:32:01Z",
            actor="写手@demo",
            message_id="22345678-1234-4123-8123-1234567890ab",
            sender="写手@demo",
            recipient="读者@demo",
        )
    )
    text = "".join(lines)
    assert "写手" in text
    assert "读者" in text


def test_header_fits_narrow_width() -> None:
    printer = ActivityPrinter(
        team="coding-team", origin="http://127.0.0.1:9000", color=False, width=40
    )
    header = printer.format_header(
        [{"kind": "agent", "online": True, "name": "codex"}],
        expected=1,
    )
    assert display_width(header) <= 40
    assert "coding-team" in header
    assert "1 online" in header


def test_hundred_agents_use_bounded_memory_and_header_summary() -> None:
    printer = ActivityPrinter(
        team="swarm", origin="http://127.0.0.1:9", color=False, width=80
    )
    members = [
        {"kind": "agent", "online": True, "name": f"a{i:03d}"} for i in range(120)
    ]
    header = printer.format_header(members, expected=120)
    assert "120 online" in header
    assert "a000" not in header
    for i in range(300):
        printer.lines_for_event(
            _event(
                kind="accepted",
                at="2026-10-07T14:32:01Z",
                actor=f"a{i % 120:03d}@swarm",
                message_id=f"{i:08d}-0000-4000-8000-000000000000",
                sender=f"a{i % 120:03d}@swarm",
                recipient=f"a{(i + 1) % 120:03d}@swarm",
            )
        )
    assert len(printer._accepted) <= 256
    assert len(printer._labels) <= 256


def test_failed_and_expired_use_explicit_verbs() -> None:
    printer = ActivityPrinter(
        team="demo", origin="http://127.0.0.1:9", color=False, width=80
    )
    message_id = "33333333-3333-4333-8333-333333333333"
    printer.lines_for_event(
        _event(
            kind="accepted",
            at="2026-10-07T14:32:01Z",
            actor="operator@demo",
            message_id=message_id,
            sender="operator@demo",
            recipient="writer@demo",
        )
    )
    failed = printer.lines_for_event(
        _event(
            kind="replied",
            at="2026-10-07T14:32:09Z",
            actor="writer@demo",
            message_id=message_id,
            outcome="failed",
        )
    )
    expired = printer.lines_for_event(
        _event(
            kind="ticket_closed",
            at="2026-10-07T14:32:11Z",
            actor="writer@demo",
            message_id="44444444-4444-4444-8444-444444444444",
            state="expired",
        )
    )
    assert any("failed" in line for line in failed)
    assert any("expired" in line for line in expired)


def test_verbose_keeps_lifecycle_detail() -> None:
    printer = ActivityPrinter(
        team="demo", origin="http://127.0.0.1:9", verbose=True, color=False, width=80
    )
    lines = printer.lines_for_event(
        _event(
            kind="leased",
            at="2026-10-07T14:32:02Z",
            actor="writer@demo",
            message_id="55555555-5555-4555-8555-555555555555",
            attempt=1,
        )
    )
    assert lines
    assert "leased" in lines[0]
    assert "attempt=1" in lines[0]


def test_reply_keeps_original_label_when_prefix_collides() -> None:
    out = ActivityPrinter(team="demo", origin="http://localhost", color=True)
    first = _event(
        kind="accepted",
        message_id="abcd1111",
        actor="a@demo",
        sender="a@demo",
        recipient="b@demo",
        at="2026-10-07T14:32:01Z",
    )
    second = {**first, "message_id": "abcd1122"}
    initial = out.lines_for_event(first, "first text")
    other = out.lines_for_event(second, "second text")
    reply = out.lines_for_event(
        {**first, "type": "replied", "detail": {}, "actor": "b@demo"}, "answer"
    )
    assert "#abcd" in initial[0] and "#abcd11" in other[0]
    assert "#abcd11" not in reply[0] and "#abcd" in reply[0]
    assert "answer" in reply[1] and "first text" in initial[1]
    assert "\x1b[38;5;178m" in initial[0]


def test_verbose_and_json_filter_both_directions_and_keep_ids() -> None:
    for structured in (True, False):
        out = ActivityPrinter(
            team="demo",
            origin="http://localhost",
            agent="a",
            json_lines=structured,
            verbose=not structured,
        )
        event = _event(
            kind="accepted",
            message_id="feed0001",
            actor="a@demo",
            sender="a@demo",
            recipient="b@demo",
            at="2026-10-07T14:32:01Z",
        )
        assert out.lines_for_event(event)
        reply = {**event, "type": "replied", "actor": "b@demo", "detail": {}}
        assert "feed0001" in out.lines_for_event(reply)[0]
        assert not out.lines_for_event({**reply, "message_id": "different"})


def test_notices_and_burst_summary() -> None:
    out = ActivityPrinter(team="demo", origin="http://localhost")
    event = _event(
        kind="accepted",
        message_id="aaaa",
        actor="a@demo",
        sender="a@demo",
        recipient="b@demo",
        at="2026-10-07T14:32:01Z",
        extra_detail={"kind": "event"},
    )
    assert "sent" in out.lines_for_event(event)[0]
    for _ in range(24):
        out.lines_for_event(event)
    assert "sent" in out.flush_burst(force=True)[0]
    assert not out.flush_burst(force=True)
