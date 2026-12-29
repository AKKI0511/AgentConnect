"""Tests for `BaseAgent.team_mcp()` and `TeamMcp` over real Streamable HTTP MCP."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import pickle
import socket
from typing import Any

from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS
import pytest
import uvicorn

from agentconnect.agent import BaseAgent, Context, SessionError, TeamMcp
from agentconnect.core.message import MailboxMessage
from agentconnect.team import Team
from agentconnect.team.http import create_runtime_app
from agentconnect.transport.agent_http import derive_mcp_url, validate_mcp_url


class RecordingPeer(BaseAgent):
    """Records sender attribution and Thread history on each incoming request."""

    profile = {
        "summary": "Reviews code drafts and tracks sender attribution.",
        "skills": [
            {
                "name": "review",
                "description": "Review a draft and report sender and history.",
            }
        ],
        "tags": ["review"],
    }

    async def handle(self, message: MailboxMessage, ctx: Context) -> Any:
        if message.kind != "request":
            return None
        return {
            "seen_sender": ctx.sender,
            "seen_sender_did": ctx.sender_did,
            "history_count": len(ctx.history),
            "echo": message.content,
        }


async def _extra_ping() -> dict[str, str]:
    """Extra Team MCP tool used to verify member Session boundaries."""
    return {"pong": "ok"}


def _tool_body(result: Any) -> dict[str, Any]:
    if result.structured_content:
        return dict(result.structured_content)
    if result.content:
        return json.loads(result.content[0].text)
    raise AssertionError("empty tool result")


async def _until(predicate: Any, *, timeout: float = 5.0) -> None:
    async def wait() -> None:
        while not predicate():
            await asyncio.sleep(0.02)

    await asyncio.wait_for(wait(), timeout=timeout)


@asynccontextmanager
async def _mcp_client(
    url: str,
    headers: dict[str, str],
    *,
    mode: str = "auto",
):
    async with create_mcp_http_client(headers=headers) as http:
        async with Client(
            streamable_http_client(url, http_client=http, terminate_on_close=False),
            mode=mode,
        ) as client:
            yield client


_AUTH_ERROR_MESSAGE = "Session is missing or invalid"


def _parse_utc(timestamp: str) -> datetime:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def _flatten_mcp_errors(exc: BaseException) -> list[MCPError]:
    if isinstance(exc, MCPError):
        return [exc]
    if isinstance(exc, BaseExceptionGroup):
        found: list[MCPError] = []
        for sub in exc.exceptions:
            found.extend(_flatten_mcp_errors(sub))
        return found
    return []


async def _assert_mcp_auth_rejected(
    url: str,
    headers: dict[str, str],
    *,
    mode: str = "auto",
    tool: str = "find",
    arguments: dict[str, Any] | None = None,
    read_roster: bool = False,
) -> None:
    caught: list[MCPError] = []
    try:
        async with _mcp_client(url, headers, mode=mode) as client:
            if read_roster:
                await client.read_resource("agentconnect://team/roster")
            else:
                await client.call_tool(
                    tool,
                    arguments if arguments is not None else {"query": "review"},
                )
    except* MCPError as exc_group:
        caught = _flatten_mcp_errors(exc_group)
    if not caught:
        raise AssertionError("expected an MCP authentication error")
    for err in caught:
        assert err.error.code == INVALID_PARAMS, (
            f"expected INVALID_PARAMS ({INVALID_PARAMS}), got {err.error!r}"
        )
        assert err.error.message == _AUTH_ERROR_MESSAGE, (
            f"expected Session authentication failure, got {err.error!r}"
        )


@asynccontextmanager
async def _serve_mounted_base_path(team: Team, base_path: str):
    """Serve `create_runtime_app(team)` under a non-root base path over loopback HTTP."""
    runtime_app = create_runtime_app(team)

    @asynccontextmanager
    async def parent_lifespan(_app: FastAPI):
        async with runtime_app.router.lifespan_context(runtime_app):
            yield

    parent = FastAPI(docs_url=None, redoc_url=None, lifespan=parent_lifespan)
    parent.mount(base_path, runtime_app)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]

    config = uvicorn.Config(
        parent,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="on",
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        await _until(lambda: server.started or task.done(), timeout=5.0)
        if task.done():
            exc = task.exception()
            raise RuntimeError(f"mounted server failed to start: {exc}")
        yield f"http://127.0.0.1:{port}{base_path}"
    finally:
        server.should_exit = True
        await task
        sock.close()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://127.0.0.1:9000", "http://127.0.0.1:9000/mcp"),
        ("http://127.0.0.1:9000/", "http://127.0.0.1:9000/mcp"),
        ("http://127.0.0.1:9000/agentconnect/v1", "http://127.0.0.1:9000/mcp"),
        ("http://127.0.0.1:9000/agentconnect/v1/", "http://127.0.0.1:9000/mcp"),
        ("https://teams.example.com/prod", "https://teams.example.com/prod/mcp"),
        ("https://teams.example.com/prod/", "https://teams.example.com/prod/mcp"),
        (
            "https://teams.example.com/prod/agentconnect/v1",
            "https://teams.example.com/prod/mcp",
        ),
        (
            "https://teams.example.com/prod/agentconnect/v1/",
            "https://teams.example.com/prod/mcp",
        ),
        ("http://[::1]:9000/agentconnect/v1/", "http://[::1]:9000/mcp"),
        ("  HTTP://127.0.0.1:9000/  ", "http://127.0.0.1:9000/mcp"),
    ],
)
def test_derive_mcp_url_normalizes_target(raw: str, expected: str) -> None:
    assert derive_mcp_url(raw) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "127.0.0.1:9000",
        "ftp://127.0.0.1:9000",
        "ws://127.0.0.1:9000",
        "http://user:pass@127.0.0.1:9000",
        "http://127.0.0.1:9000?token=secret",
        "http://127.0.0.1:9000#frag",
        "http://127.0.0.1:9000\r\nX-Injected: 1",
        "http://127.0.0.1:99999",
        "http:///mcp",
    ],
)
def test_validate_and_derive_mcp_url_rejects_invalid(bad: str) -> None:
    with pytest.raises(ValueError):
        derive_mcp_url(bad)
    with pytest.raises(ValueError):
        validate_mcp_url(bad)


@pytest.mark.asyncio
async def test_team_mcp_lifecycle_failures_redaction_and_protection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PREEXISTING_UNRELATED_VAR", "keep-me")
    monkeypatch.setenv("TEAM_MCP_TOKEN", "preexisting-ambient-token")
    team = await Team("alpha", max_instances=1).start()
    caller = BaseAgent("caller")
    try:
        # Before join -> unauthorized, no localhost fallback.
        with pytest.raises(SessionError) as before_join:
            caller.team_mcp()
        assert before_join.value.code == "unauthorized"

        # Joined to an unserved in-process Team -> unavailable, no localhost fallback.
        await caller.join(team)
        with pytest.raises(SessionError) as unserved:
            caller.team_mcp()
        assert unserved.value.code == "unavailable"

        # Serving starts AFTER join -> live mcp_url is picked up.
        origin = await team.serve()
        mcp = caller.team_mcp()
        assert isinstance(mcp, TeamMcp)
        assert mcp.url == f"{origin}/mcp"
        assert mcp.address == "caller@alpha"
        assert mcp.current is True
        assert caller.team_mcp() == mcp

        # No raw secret property on agent or TeamMcp; redacted repr/str; unpicklable; read-only.
        headers = mcp.headers()
        raw_token = headers["Authorization"].removeprefix("Bearer ")
        assert raw_token
        assert not hasattr(caller, "mcp_token")
        assert not hasattr(caller, "session_token")
        assert not hasattr(mcp, "token")
        assert raw_token not in repr(mcp)
        assert raw_token not in str(mcp)
        assert mcp.url in repr(mcp)
        assert mcp.address in repr(mcp)
        for slot in mcp.__slots__:
            val = getattr(mcp, slot)
            if isinstance(val, str):
                assert raw_token not in val
        with pytest.raises(AttributeError):
            mcp.url = "https://other.example/mcp"  # type: ignore[misc]
        with pytest.raises(AttributeError):
            mcp.address = "other@alpha"  # type: ignore[misc]
        for protocol in range(pickle.HIGHEST_PROTOCOL + 1):
            with pytest.raises(TypeError):
                pickle.dumps(mcp, protocol=protocol)
        with pytest.raises(TypeError):
            hash(mcp)

        # Fresh dict copies; bearer_env validates names and preserves process environment.
        headers["Authorization"] = "mutated"
        assert mcp.headers() == {"Authorization": f"Bearer {raw_token}"}
        env_before = dict(os.environ)
        env = mcp.bearer_env("TEAM_MCP_TOKEN")
        assert env == {"TEAM_MCP_TOKEN": raw_token}
        assert os.environ == env_before
        assert os.environ["PREEXISTING_UNRELATED_VAR"] == "keep-me"
        assert os.environ["TEAM_MCP_TOKEN"] == "preexisting-ambient-token"
        env["TEAM_MCP_TOKEN"] = "mutated"
        assert mcp.bearer_env("TEAM_MCP_TOKEN") == {"TEAM_MCP_TOKEN": raw_token}

        for bad_var in (
            "",
            "1BAD",
            "BAD-VAR",
            "BAD VAR",
            "A=B",
            "AGENTCONNECT_JOIN_TOKEN",
            "agentconnect_join_token",
            "AgentConnect_Join_Token",
            "aGeNtCoNnEcT_jOiN_tOkEn",
        ):
            with pytest.raises(ValueError) as bad_exc:
                mcp.bearer_env(bad_var)
            assert raw_token not in str(bad_exc.value)
        assert os.environ == env_before

        # Locally disconnected -> stale binding and team_mcp() fail clearly.
        assert caller._session is not None
        caller._session._connected = False
        try:
            assert mcp.current is False
            with pytest.raises(SessionError) as disc_bind:
                caller.team_mcp()
            assert disc_bind.value.code == "unauthorized"
            with pytest.raises(SessionError) as disc_headers:
                mcp.headers()
            assert disc_headers.value.code == "unauthorized"
            assert raw_token not in str(disc_headers.value)
            with pytest.raises(SessionError) as disc_env:
                mcp.bearer_env("TEAM_MCP_TOKEN")
            assert disc_env.value.code == "unauthorized"
        finally:
            caller._session._connected = True
        assert mcp.current is True

        # stop_serving() makes binding stale and team_mcp() unavailable; re-serve changes binding.
        await team.stop_serving()
        assert mcp.current is False
        with pytest.raises(SessionError) as stopped_headers:
            mcp.headers()
        assert stopped_headers.value.code == "unavailable"
        with pytest.raises(SessionError) as stopped_bind:
            caller.team_mcp()
        assert stopped_bind.value.code == "unavailable"

        new_origin = await team.serve()
        mcp_rebound = caller.team_mcp()
        assert mcp_rebound.url == f"{new_origin}/mcp"
        assert mcp_rebound.current is True
        if new_origin != origin:
            assert mcp.current is False
            assert mcp != mcp_rebound

        # After leave -> stale and unauthorized.
        await caller.leave()
        assert mcp_rebound.current is False
        with pytest.raises(SessionError) as left_headers:
            mcp_rebound.headers()
        assert left_headers.value.code == "unauthorized"
        with pytest.raises(SessionError) as left_bind:
            caller.team_mcp()
        assert left_bind.value.code == "unauthorized"

        # Re-joining creates a new Session; prior binding remains stale and unequal.
        await caller.join(team)
        mcp_rejoined = caller.team_mcp()
        assert mcp_rebound.current is False
        assert mcp_rejoined.current is True
        assert mcp_rejoined != mcp_rebound
        with pytest.raises(SessionError) as old_after_rejoin:
            mcp_rebound.headers()
        assert old_after_rejoin.value.code == "unauthorized"
    finally:
        await caller.leave()
        await team.stop()


@pytest.mark.asyncio
async def test_team_mcp_rejects_target_without_valid_mcp_url() -> None:
    team = await Team("custom-target").start()

    class _NoMcpProxy:
        def __getattr__(self, name: str) -> Any:
            if name == "mcp_url":
                raise AttributeError(name)
            return getattr(team, name)

    class _BadMcpProxy:
        mcp_url = "http://127.0.0.1:9000/mcp?token=bad"

        def __getattr__(self, name: str) -> Any:
            return getattr(team, name)

    agent = BaseAgent("caller")
    try:
        await agent.join(_NoMcpProxy())  # type: ignore[arg-type]
        with pytest.raises(SessionError) as no_url:
            agent.team_mcp()
        assert no_url.value.code == "unavailable"

        await agent.join(_BadMcpProxy())  # type: ignore[arg-type]
        with pytest.raises(SessionError) as bad_url:
            agent.team_mcp()
        assert bad_url.value.code == "unavailable"
        assert "token=bad" not in str(bad_url.value)
    finally:
        await agent.leave()
        await team.stop()


@pytest.mark.asyncio
async def test_real_http_mcp_called_from_inside_handle_with_max_instances_one() -> None:
    team = await Team("relay-team", require_join_auth=True, max_instances=1).start()
    specialist = RecordingPeer("specialist")
    requester = BaseAgent("requester")

    class RelayHarnessAgent(BaseAgent):
        profile = {
            "summary": "Delegates incoming requests to specialist via Team MCP.",
            "skills": [
                {
                    "name": "relay",
                    "description": "Consult specialist over HTTP MCP and return its result.",
                }
            ],
        }

        async def handle(self, message: MailboxMessage, ctx: Context) -> Any:
            del ctx
            if message.kind != "request":
                return None
            mcp = self.team_mcp()
            async with _mcp_client(mcp.url, mcp.headers(), mode="2026-07-28") as client:
                ticket = _tool_body(
                    await client.call_tool(
                        "ask",
                        {
                            "recipient": "specialist",
                            "content": {"forwarded": message.content},
                            "deadline_seconds": 30,
                        },
                    )
                )
            return ticket

    relay = RelayHarnessAgent("relay")
    try:
        origin = await team.serve()
        for member in (specialist, relay, requester):
            tok = await team.issue_join_token(
                name=member.name, agent_did=member.agent_did
            )
            await member.join(origin, join_token=tok.token)

        result = await requester.ask("relay", "audit-patch", deadline_seconds=30)
        assert result.state == "completed"
        assert isinstance(result.content, dict)
        assert result.content["state"] == "completed"
        assert result.content["content"]["seen_sender"] == "relay@relay-team"
        assert result.content["content"]["seen_sender_did"] == relay.agent_did
        assert result.content["content"]["echo"] == {"forwarded": "audit-patch"}
        assert await team._session_count("relay") == 1
    finally:
        await requester.leave()
        await relay.leave()
        await specialist.leave()
        await team.stop()


@pytest.mark.asyncio
async def test_real_http_mcp_served_team_max_instances_one_and_env_injection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEAM_MCP_TOKEN", raising=False)
    team = await Team(
        "squad",
        require_join_auth=True,
        max_instances=1,
        tools=[_extra_ping],
    ).start()
    peer = RecordingPeer("reviewer")
    caller = BaseAgent("caller")
    duplicate = BaseAgent("caller", identity=caller.identity)
    try:
        # Join embedded Team before serve() starts; serve() afterwards.
        await peer.join(team)
        await caller.join(team)
        origin = await team.serve()

        # Verify max_instances=1 is genuinely occupied by the single live Session.
        status = await team.status(await team.ensure_operator_session())
        caller_status = next(m for m in status.members if m.address == "caller@squad")
        assert caller_status.online is True
        assert await team._session_count("caller") == 1
        with pytest.raises(SessionError) as busy_exc:
            await duplicate.join(team)
        assert busy_exc.value.code == "busy"

        mcp = caller.team_mcp()
        assert mcp.url == f"{origin}/mcp"

        # Header-based harness path (Cursor / Claude / generic HTTP MCP).
        async with _mcp_client(mcp.url, mcp.headers(), mode="2026-07-28") as client:
            found = _tool_body(await client.call_tool("find", {"query": "code review"}))
            addresses = [item["address"] for item in found["matches"]]
            assert "reviewer@squad" in addresses
            assert "caller@squad" not in addresses

            profiles = _tool_body(
                await client.call_tool("get_profiles", {"addresses": ["reviewer"]})
            )
            assert profiles["items"][0]["status"] == "ok"

            first = _tool_body(
                await client.call_tool(
                    "ask",
                    {
                        "recipient": "reviewer",
                        "content": "turn-1",
                        "deadline_seconds": 30,
                    },
                )
            )
            assert first["state"] == "completed"
            assert first["content"]["seen_sender"] == "caller@squad"
            assert first["content"]["seen_sender_did"] == caller.agent_did
            assert first["content"]["history_count"] == 0
            thread_id = first["thread_id"]
            assert thread_id

            # Runtime-only bearer env injection path (Codex-style bearer_token_env_var).
            runtime_env = mcp.bearer_env("TEAM_MCP_TOKEN")
            assert "TEAM_MCP_TOKEN" not in os.environ
            env_headers = {"Authorization": f"Bearer {runtime_env['TEAM_MCP_TOKEN']}"}

            async with _mcp_client(
                mcp.url, env_headers, mode="2026-07-28"
            ) as env_client:
                second = _tool_body(
                    await env_client.call_tool(
                        "ask",
                        {
                            "recipient": "reviewer",
                            "content": "turn-2",
                            "thread_id": thread_id,
                            "deadline_seconds": 30,
                        },
                    )
                )
                assert second["state"] == "completed"
                assert second["content"]["seen_sender"] == "caller@squad"
                assert second["content"]["seen_sender_did"] == caller.agent_did
                assert second["content"]["history_count"] == 2

                history = _tool_body(
                    await env_client.call_tool("get_history", {"thread_id": thread_id})
                )
                assert len(history["messages"]) == 4

                extra = _tool_body(await env_client.call_tool("_extra_ping", {}))
                assert extra["pong"] == "ok"

                roster = await env_client.read_resource("agentconnect://team/roster")
                roster_body = json.loads(roster.contents[0].text)
                names = [m["address"].split("@", 1)[0] for m in roster_body["members"]]
                assert "reviewer" in names
                assert "caller" in names
                assert "operator" not in names

        # Still only one active Instance for caller after all MCP calls.
        assert await team._session_count("caller") == 1
    finally:
        await duplicate.leave()
        await caller.leave()
        await peer.leave()
        await team.stop()


@pytest.mark.asyncio
async def test_real_http_mcp_url_join_base_path_and_protocol_interop() -> None:
    team = await Team("interop", require_join_auth=True, max_instances=1).start()
    peer = RecordingPeer("reviewer")
    caller = BaseAgent("caller")
    try:
        async with _serve_mounted_base_path(team, "/nested/team") as base_url:
            peer_tok = await team.issue_join_token(
                name=peer.name, agent_did=peer.agent_did
            )
            caller_tok = await team.issue_join_token(
                name=caller.name, agent_did=caller.agent_did
            )
            await peer.join(f"{base_url}/", join_token=peer_tok.token)
            await caller.join(
                f"{base_url}/agentconnect/v1/", join_token=caller_tok.token
            )

            mcp = caller.team_mcp()
            assert mcp.url == f"{base_url}/mcp"
            assert mcp.address == "caller@interop"

            # Verify auto-negotiation, explicit 2026-07-28, and legacy handshake (2025-11-25).
            for mode, expected_version in (
                ("auto", "2026-07-28"),
                ("2026-07-28", "2026-07-28"),
                ("legacy", "2025-11-25"),
            ):
                async with _mcp_client(mcp.url, mcp.headers(), mode=mode) as client:
                    assert client.protocol_version == expected_version
                    ticket = _tool_body(
                        await client.call_tool(
                            "ask",
                            {
                                "recipient": "reviewer",
                                "content": f"hello-{mode}",
                                "deadline_seconds": 30,
                            },
                        )
                    )
                    assert ticket["state"] == "completed"
                    assert ticket["content"]["seen_sender"] == "caller@interop"
                    assert ticket["content"]["echo"] == f"hello-{mode}"

            # A valid Session must never satisfy the authentication failure check.
            for tool, arguments, expected in (
                ("find", {"query": "review"}, "expected an MCP authentication error"),
                (
                    "does_not_exist",
                    {},
                    r"expected Session authentication failure.*does_not_exist",
                ),
                ("find", {"query": ""}, "expected Session authentication failure"),
            ):
                with pytest.raises(AssertionError, match=expected):
                    await _assert_mcp_auth_rejected(
                        mcp.url,
                        mcp.headers(),
                        mode="2026-07-28",
                        tool=tool,
                        arguments=arguments,
                    )

            stale_headers = mcp.headers()
            await caller.leave()
            assert mcp.current is False

            # After leave, old bearer must be rejected (never operator) on modern & legacy modes.
            await _assert_mcp_auth_rejected(mcp.url, stale_headers, mode="2026-07-28")
            await _assert_mcp_auth_rejected(mcp.url, stale_headers, mode="legacy")
            await _assert_mcp_auth_rejected(
                mcp.url, stale_headers, mode="2026-07-28", read_roster=True
            )
    finally:
        await caller.leave()
        await peer.leave()
        await team.stop()


@pytest.mark.asyncio
async def test_real_http_mcp_survives_admission_and_initial_session_ttl() -> None:
    team = await Team(
        "ttl-team",
        require_join_auth=True,
        max_instances=1,
        join_token_ttl_seconds=3.0,
        session_ttl_seconds=3.0,
        sweep_interval_seconds=0.1,
    ).start()
    peer = RecordingPeer("reviewer")
    caller = BaseAgent("caller")
    expired_probe = BaseAgent("caller", identity=caller.identity)
    try:
        origin = await team.serve()
        peer_tok = await team.issue_join_token(
            name=peer.name, agent_did=peer.agent_did, ttl_seconds=60.0
        )
        await peer.join(origin, join_token=peer_tok.token)
        caller_tok = await team.issue_join_token(
            name=caller.name, agent_did=caller.agent_did, ttl_seconds=3.0
        )
        admission_expires_at = _parse_utc(caller_tok.expires_at)
        await caller.join(origin, join_token=caller_tok.token)

        assert caller._session is not None
        assert caller._session.session_expires_at is not None
        initial_session_expires_at = _parse_utc(caller._session.session_expires_at)

        mcp = caller.team_mcp()
        async with _mcp_client(mcp.url, mcp.headers(), mode="2026-07-28") as client:
            first = _tool_body(
                await client.call_tool(
                    "ask",
                    {
                        "recipient": "reviewer",
                        "content": "before-expiry",
                        "deadline_seconds": 30,
                    },
                )
            )
            assert first["state"] == "completed"
            thread_id = first["thread_id"]

        # Wait until wall clock is strictly past both the original admission deadline and
        # the original Session deadline, plus a margin past the sweep interval.
        cutoff = max(admission_expires_at, initial_session_expires_at) + timedelta(
            seconds=0.35
        )
        remaining = (cutoff - datetime.now(timezone.utc)).total_seconds()
        if remaining > 0:
            await asyncio.sleep(remaining)

        now = datetime.now(timezone.utc)
        assert now > admission_expires_at
        assert now > initial_session_expires_at
        assert caller.connected is True
        assert caller._session is not None
        assert caller._session.session_expires_at is not None
        renewed_session_expires_at = _parse_utc(caller._session.session_expires_at)
        assert renewed_session_expires_at > initial_session_expires_at
        assert mcp.current is True
        assert caller.team_mcp() == mcp

        # Prove the original admission token genuinely expired on the Runtime.
        with pytest.raises(SessionError) as expired_join:
            await expired_probe.join(origin, join_token=caller_tok.token)
        assert expired_join.value.code == "unauthorized"

        async with _mcp_client(mcp.url, mcp.headers(), mode="2026-07-28") as client:
            follow_up = _tool_body(
                await client.call_tool(
                    "ask",
                    {
                        "recipient": "reviewer",
                        "content": "after-expiry",
                        "thread_id": thread_id,
                        "deadline_seconds": 30,
                    },
                )
            )
            assert follow_up["state"] == "completed"
            assert follow_up["content"]["seen_sender"] == "caller@ttl-team"
            assert follow_up["content"]["history_count"] == 2
    finally:
        await expired_probe.leave()
        await caller.leave()
        await peer.leave()
        await team.stop()


@pytest.mark.asyncio
async def test_real_http_mcp_credential_replacement_and_revocation() -> None:
    # Keep Session TTL long so rotation and revocation are never confounded with incidental expiry.
    team = await Team(
        "rotate-team",
        require_join_auth=True,
        max_instances=1,
        session_ttl_seconds=60.0,
    ).start()
    peer = RecordingPeer("reviewer")
    caller = BaseAgent("caller")
    try:
        origin = await team.serve()
        peer_tok = await team.issue_join_token(name=peer.name, agent_did=peer.agent_did)
        caller_tok = await team.issue_join_token(
            name=caller.name, agent_did=caller.agent_did
        )
        await peer.join(origin, join_token=peer_tok.token)
        await caller.join(origin, join_token=caller_tok.token)

        mcp1 = caller.team_mcp()
        headers1 = mcp1.headers()
        old_token = headers1["Authorization"].removeprefix("Bearer ")

        # Invalidate current Session on Runtime; valid join token lets SDK reconnect and replace Session.
        await team.disconnect(old_token)

        # Already-copied old headers must fail with Session auth error immediately (never operator fallback),
        # even before local detection clears `mcp1.current`.
        await _assert_mcp_auth_rejected(mcp1.url, headers1, mode="2026-07-28")

        # Wait for the SDK Session to reconnect with a replacement bearer token.
        await _until(
            lambda: caller.connected and not mcp1.current,
            timeout=10.0,
        )
        assert mcp1.current is False
        with pytest.raises(SessionError) as stale_exc:
            mcp1.headers()
        assert stale_exc.value.code == "unauthorized"
        with pytest.raises(SessionError) as stale_env_exc:
            mcp1.bearer_env("TEAM_MCP_TOKEN")
        assert stale_env_exc.value.code == "unauthorized"

        # Rebinding detects the replacement and works over real HTTP MCP.
        mcp2 = caller.team_mcp()
        assert mcp2 != mcp1
        assert mcp2.current is True
        headers2 = mcp2.headers()
        assert headers2 != headers1

        async with _mcp_client(mcp2.url, headers2, mode="2026-07-28") as client:
            ticket = _tool_body(
                await client.call_tool(
                    "ask",
                    {
                        "recipient": "reviewer",
                        "content": "after-replacement",
                        "deadline_seconds": 30,
                    },
                )
            )
            assert ticket["state"] == "completed"
            assert ticket["content"]["seen_sender"] == "caller@rotate-team"

        # Revoke join token -> drops active Session and blocks reconnect; no operator fallback.
        await team.revoke_join_token(caller_tok.token)

        await _assert_mcp_auth_rejected(mcp2.url, headers2, mode="2026-07-28")

        await _until(lambda: not caller.connected, timeout=10.0)
        assert mcp2.current is False
        with pytest.raises(SessionError) as revoked_headers:
            mcp2.headers()
        assert revoked_headers.value.code == "unauthorized"
        with pytest.raises(SessionError) as revoked_bind:
            caller.team_mcp()
        assert revoked_bind.value.code == "unauthorized"
    finally:
        await caller.leave()
        await peer.leave()
        await team.stop()
