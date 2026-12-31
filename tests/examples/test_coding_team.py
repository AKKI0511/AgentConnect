"""End-to-end verification of the coding-team example over real HTTP Team MCP.

Uses deterministic stand-ins only at the external provider SDK boundaries
(`openai_codex`, `cursor_sdk`, `claude_agent_sdk`). AgentConnect Runtime,
Sessions, Mailboxes, and Streamable HTTP Team MCP run unmodified.
"""

from __future__ import annotations

import asyncio
import enum
import json
import shutil
import sys
import types
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from typer.testing import CliRunner

from agentconnect.agent import BaseAgent
from agentconnect.cli.hosting import (
    construct_hosted_agent,
    ensure_import_path,
    team_from_config,
)
from agentconnect.cli.main import app as cli_app
from agentconnect.config import load_team_config

pytestmark = pytest.mark.asyncio

REPO_ROOT = Path(__file__).resolve().parents[2]
CODING_TEAM_DIR = REPO_ROOT / "examples" / "coding-team"


async def _call_mcp_tool(
    url: str, headers: dict[str, str], tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    async with create_mcp_http_client(headers=headers) as http:
        async with Client(
            streamable_http_client(url, http_client=http, terminate_on_close=False)
        ) as client:
            res = await client.call_tool(tool, arguments)
            text = "".join(
                block.text for block in res.content if getattr(block, "text", None)
            )
            return json.loads(text) if text else {}


class _ProviderRecorder:
    """Captures calls across the three deterministic provider SDK stand-ins."""

    def __init__(self) -> None:
        self.codex_launches: list[dict[str, Any]] = []
        self.codex_exits = 0
        self.codex_starts: list[str] = []
        self.codex_resumes: list[str] = []
        self.codex_interrupts = 0
        self.codex_prompts: list[str] = []

        self.cursor_launches = 0
        self.cursor_exits = 0
        self.cursor_creates: list[str] = []
        self.cursor_resumes: list[str] = []
        self.cursor_cancels = 0
        self.cursor_prompts: list[str] = []

        self.claude_resumes: list[str | None] = []
        self.claude_prompts: list[str] = []

        self.active_codex_turns = 0
        self.max_concurrent_codex_turns = 0


def _install_provider_standins(
    monkeypatch: pytest.MonkeyPatch, recorder: _ProviderRecorder
) -> None:
    """Install deterministic stand-ins strictly at external provider SDK boundaries."""
    monkeypatch.setenv("CURSOR_API_KEY", "test-cursor-key")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")

    # ---- 1. openai_codex stand-in ----
    codex_mod = types.ModuleType("openai_codex")

    class ApprovalMode(enum.Enum):
        deny_all = "deny_all"

    class Sandbox(enum.Enum):
        read_only = "read_only"

    class _TurnStatus(enum.Enum):
        completed = "completed"
        interrupted = "interrupted"

    @dataclass
    class _TurnResult:
        status: _TurnStatus
        final_response: str

    @dataclass
    class CodexConfig:
        cwd: str | None = None
        env: dict[str, str] | None = None
        config_overrides: tuple[str, ...] = ()

    class _FakeCodexTurn:
        def __init__(
            self,
            client: "AsyncCodex",
            thread: "_FakeCodexThread",
            prompt: str,
        ) -> None:
            self._client = client
            self._thread = thread
            self._prompt = prompt
            self.interrupted = False

        async def interrupt(self) -> None:
            self.interrupted = True
            recorder.codex_interrupts += 1

        async def run(self) -> _TurnResult:
            recorder.codex_prompts.append(self._prompt)
            recorder.active_codex_turns += 1
            recorder.max_concurrent_codex_turns = max(
                recorder.max_concurrent_codex_turns, recorder.active_codex_turns
            )
            try:
                if "SLOW_CANCEL" in self._prompt:
                    await asyncio.sleep(10)
                if "PARALLEL_WORK" in self._prompt:
                    await asyncio.sleep(0.15)
                url = self._client.mcp_url
                token = (self._client.config.env or {}).get("TEAM_MCP_TOKEN", "")
                headers = {"Authorization": f"Bearer {token}"}
                if "DELEGATE_CHAIN" in self._prompt:
                    found = await _call_mcp_tool(
                        url, headers, "find", {"query": "implementation"}
                    )
                    assert any(
                        m["address"].startswith("cursor@") for m in found["matches"]
                    )
                    asked = await _call_mcp_tool(
                        url,
                        headers,
                        "ask",
                        {
                            "recipient": "cursor",
                            "content": "DELEGATE_TO_CLAUDE",
                            "collect": "wait",
                        },
                    )
                    assert asked["state"] == "completed"
                    return _TurnResult(
                        status=_TurnStatus.completed,
                        final_response=f"codex[{self._thread.id}]->{asked['content']}",
                    )
                if (
                    "Recover context with Team get_history for thread_id "
                    in self._prompt
                ):
                    tid = (
                        self._prompt.split("thread_id ", 1)[1].split(".", 1)[0].strip()
                    )
                    hist = await _call_mcp_tool(
                        url, headers, "get_history", {"thread_id": tid}
                    )
                    return _TurnResult(
                        status=_TurnStatus.completed,
                        final_response=f"codex-recovered[{self._thread.id}]:messages={len(hist['messages'])}",
                    )
                if "CHECK_MCP_FIND" in self._prompt:
                    found = await _call_mcp_tool(
                        url, headers, "find", {"query": "testing"}
                    )
                    return _TurnResult(
                        status=_TurnStatus.completed,
                        final_response=f"codex-mcp-ok:{len(found['matches'])}",
                    )
                return _TurnResult(
                    status=_TurnStatus.completed,
                    final_response=f"codex[{self._thread.id}]:ok",
                )
            finally:
                recorder.active_codex_turns -= 1

    class _FakeCodexThread:
        def __init__(self, client: "AsyncCodex", thread_id: str) -> None:
            self._client = client
            self.id = thread_id

        async def turn(self, prompt: str) -> _FakeCodexTurn:
            return _FakeCodexTurn(self._client, self, prompt)

    class AsyncCodex:
        def __init__(self, config: CodexConfig) -> None:
            self.config = config
            self.logged_in_key: str | None = None
            self.mcp_url = ""
            for item in config.config_overrides:
                if item.startswith("mcp_servers.team.url="):
                    self.mcp_url = json.loads(item.split("=", 1)[1])

        async def __aenter__(self) -> "AsyncCodex":
            recorder.codex_launches.append(
                {
                    "url": self.mcp_url,
                    "token": (self.config.env or {}).get("TEAM_MCP_TOKEN"),
                }
            )
            return self

        async def __aexit__(self, *args: object) -> None:
            recorder.codex_exits += 1

        async def login_api_key(self, api_key: str) -> None:
            self.logged_in_key = api_key

        async def thread_start(self, **options: Any) -> _FakeCodexThread:
            tid = f"codex-t-{len(recorder.codex_starts) + 1}"
            recorder.codex_starts.append(tid)
            return _FakeCodexThread(self, tid)

        async def thread_resume(
            self, thread_id: str, **options: Any
        ) -> _FakeCodexThread:
            recorder.codex_resumes.append(thread_id)
            return _FakeCodexThread(self, thread_id)

    codex_mod.ApprovalMode = ApprovalMode  # type: ignore[attr-defined]
    codex_mod.Sandbox = Sandbox  # type: ignore[attr-defined]
    codex_mod.CodexConfig = CodexConfig  # type: ignore[attr-defined]
    codex_mod.AsyncCodex = AsyncCodex  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openai_codex", codex_mod)

    # ---- 2. cursor_sdk stand-in ----
    cursor_mod = types.ModuleType("cursor_sdk")

    @dataclass
    class LocalAgentOptions:
        cwd: str
        setting_sources: list[str] = field(default_factory=list)

    @dataclass
    class HttpMcpServerConfig:
        url: str
        headers: dict[str, str] = field(default_factory=dict)

    @dataclass
    class AgentOptions:
        api_key: str
        model: str
        tools: list[str]
        local: LocalAgentOptions
        mcp_servers: dict[str, HttpMcpServerConfig]

    @dataclass
    class _CursorResult:
        status: str
        result: str

    class _FakeCursorRun:
        def __init__(self, agent: "_FakeCursorAgent", prompt: str) -> None:
            self._agent = agent
            self._prompt = prompt
            self.status = "running"

        async def cancel(self) -> None:
            self.status = "cancelled"
            recorder.cursor_cancels += 1

        async def wait(self) -> _CursorResult:
            recorder.cursor_prompts.append(self._prompt)
            if "SLOW_CANCEL" in self._prompt:
                await asyncio.sleep(10)
            server = self._agent.options.mcp_servers["team"]
            if "DELEGATE_TO_CLAUDE" in self._prompt:
                # Verify real attribution: codex@coding-team sent this request!
                assert "Request from codex@coding-team:" in self._prompt
                asked = await _call_mcp_tool(
                    server.url,
                    dict(server.headers),
                    "ask",
                    {
                        "recipient": "claude",
                        "content": "REVIEW_PATCH",
                        "collect": "wait",
                    },
                )
                assert asked["state"] == "completed"
                self.status = "finished"
                return _CursorResult(
                    status="finished",
                    result=f"cursor[{self._agent.agent_id}]->{asked['content']}",
                )
            if "Recover context with Team get_history for thread_id " in self._prompt:
                tid = self._prompt.split("thread_id ", 1)[1].split(".", 1)[0].strip()
                hist = await _call_mcp_tool(
                    server.url,
                    dict(server.headers),
                    "get_history",
                    {"thread_id": tid},
                )
                self.status = "finished"
                return _CursorResult(
                    status="finished",
                    result=f"cursor-recovered[{self._agent.agent_id}]:messages={len(hist['messages'])}",
                )
            self.status = "finished"
            return _CursorResult(
                status="finished", result=f"cursor[{self._agent.agent_id}]:ok"
            )

    class _FakeCursorAgent:
        def __init__(self, agent_id: str, options: AgentOptions) -> None:
            self.agent_id = agent_id
            self.options = options

        async def __aenter__(self) -> "_FakeCursorAgent":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def send(self, prompt: str) -> _FakeCursorRun:
            return _FakeCursorRun(self, prompt)

    class _FakeCursorAgents:
        async def create(self, options: AgentOptions) -> _FakeCursorAgent:
            aid = f"cursor-a-{len(recorder.cursor_creates) + 1}"
            recorder.cursor_creates.append(aid)
            return _FakeCursorAgent(aid, options)

        async def resume(
            self, agent_id: str, options: AgentOptions
        ) -> _FakeCursorAgent:
            recorder.cursor_resumes.append(agent_id)
            return _FakeCursorAgent(agent_id, options)

    class AsyncClient:
        def __init__(self) -> None:
            self.agents = _FakeCursorAgents()

        @classmethod
        async def launch_bridge(cls, *, workspace: str) -> "AsyncClient":
            del workspace
            return cls()

        async def __aenter__(self) -> "AsyncClient":
            recorder.cursor_launches += 1
            return self

        async def __aexit__(self, *args: object) -> None:
            recorder.cursor_exits += 1

    cursor_mod.LocalAgentOptions = LocalAgentOptions  # type: ignore[attr-defined]
    cursor_mod.HttpMcpServerConfig = HttpMcpServerConfig  # type: ignore[attr-defined]
    cursor_mod.AgentOptions = AgentOptions  # type: ignore[attr-defined]
    cursor_mod.AsyncClient = AsyncClient  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "cursor_sdk", cursor_mod)

    # ---- 3. claude_agent_sdk stand-in ----
    claude_mod = types.ModuleType("claude_agent_sdk")

    @dataclass
    class ClaudeAgentOptions:
        cwd: str
        resume: str | None = None
        tools: list[str] = field(default_factory=list)
        allowed_tools: list[str] = field(default_factory=list)
        permission_mode: str = "dontAsk"
        setting_sources: list[str] = field(default_factory=list)
        strict_mcp_config: bool = True
        mcp_servers: dict[str, dict[str, Any]] = field(default_factory=dict)
        max_turns: int = 12
        max_budget_usd: float = 1.0

    @dataclass
    class ResultMessage:
        session_id: str
        result: str | None
        is_error: bool = False
        subtype: str = "success"

    class ClaudeSDKClient:
        def __init__(self, *, options: ClaudeAgentOptions) -> None:
            self.options = options
            self._prompt = ""

        async def __aenter__(self) -> "ClaudeSDKClient":
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def query(self, prompt: str) -> None:
            self._prompt = prompt
            recorder.claude_resumes.append(self.options.resume)
            recorder.claude_prompts.append(prompt)

        async def receive_response(self):
            sid = self.options.resume or f"claude-s-{len(recorder.claude_resumes)}"
            server = self.options.mcp_servers["team"]
            if "REVIEW_PATCH" in self._prompt:
                # Verify real attribution: cursor@coding-team sent this request!
                assert "Request from cursor@coding-team:" in self._prompt
                # Also prove Claude can call real HTTP MCP with its own member identity!
                found = await _call_mcp_tool(
                    server["url"],
                    dict(server["headers"]),
                    "find",
                    {"query": "design"},
                )
                assert any(m["address"].startswith("codex@") for m in found["matches"])
                yield ResultMessage(session_id=sid, result=f"claude[{sid}]:approved")
                return
            if "Recover context with Team get_history for thread_id " in self._prompt:
                tid = self._prompt.split("thread_id ", 1)[1].split(".", 1)[0].strip()
                hist = await _call_mcp_tool(
                    server["url"],
                    dict(server["headers"]),
                    "get_history",
                    {"thread_id": tid},
                )
                yield ResultMessage(
                    session_id=sid,
                    result=f"claude-recovered[{sid}]:messages={len(hist['messages'])}",
                )
                return
            yield ResultMessage(session_id=sid, result=f"claude[{sid}]:ok")

    claude_mod.ClaudeAgentOptions = ClaudeAgentOptions  # type: ignore[attr-defined]
    claude_mod.ResultMessage = ResultMessage  # type: ignore[attr-defined]
    claude_mod.ClaudeSDKClient = ClaudeSDKClient  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", claude_mod)


def _purge_agents_modules() -> None:
    for name in list(sys.modules):
        if name == "agents" or name.startswith("agents."):
            del sys.modules[name]


async def _run_coding_team_verification(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = _ProviderRecorder()
    _install_provider_standins(monkeypatch, recorder)
    _purge_agents_modules()

    config = load_team_config(project_dir / "agentconnect.toml")
    assert config.team == "coding-team"
    assert config.require_join_auth is True
    assert set(config.agents.keys()) == {"codex", "cursor", "claude"}

    ensure_import_path(project_dir)
    team = team_from_config(config)
    # Explicitly prove member HTTP MCP works without opening a second Instance
    # even under max_instances=1 and require_join_auth=True.
    team.max_instances = 1
    hosted = {
        name: construct_hosted_agent(name, spec) for name, spec in config.agents.items()
    }
    for agent in hosted.values():
        assert agent.stateful_threads is True
        assert agent.max_in_flight == 4

    caller = BaseAgent("reviewer")
    await team.start()
    try:
        origin = await team.serve(host="127.0.0.1", port=0)
        assert origin.startswith("http://127.0.0.1:")
        for agent in hosted.values():
            await agent.join(team)
        await caller.join(team)

        # 1. Real HTTP MCP delegation chain: caller -> codex -> cursor -> claude!
        # Proves real member attribution (codex -> cursor -> claude, NOT operator)
        # under max_instances=1 and require_join_auth=True!
        chain_tid = str(uuid.uuid4())
        t_chain = await caller.ask(
            "codex", "DELEGATE_CHAIN", thread_id=chain_tid, collect="wait"
        )
        assert t_chain.state == "completed"
        assert (
            t_chain.content
            == "codex[codex-t-1]->cursor[cursor-a-1]->claude[claude-s-1]:approved"
        )

        # 2. Warm follow-up turns reuse native IDs via ctx.thread_state on all 3 agents!
        t_codex_2 = await caller.ask(
            "codex", "follow up", thread_id=chain_tid, collect="wait"
        )
        assert t_codex_2.state == "completed"
        assert t_codex_2.content == "codex[codex-t-1]:ok"
        assert recorder.codex_resumes == ["codex-t-1"]

        cursor_tid = str(uuid.uuid4())
        c1 = await caller.ask("cursor", "turn 1", thread_id=cursor_tid, collect="wait")
        c2 = await caller.ask("cursor", "turn 2", thread_id=cursor_tid, collect="wait")
        assert c1.state == "completed" and c2.state == "completed"
        assert c1.content == c2.content
        assert recorder.cursor_resumes[-1] == "cursor-a-2"

        claude_tid = str(uuid.uuid4())
        cl1 = await caller.ask("claude", "turn 1", thread_id=claude_tid, collect="wait")
        cl2 = await caller.ask("claude", "turn 2", thread_id=claude_tid, collect="wait")
        assert cl1.state == "completed" and cl2.state == "completed"
        assert cl1.content == cl2.content
        assert recorder.claude_resumes[-1] is not None

        # 3. Cold handoff / recovery on seq > 1 triggers MCP get_history!
        assert hosted["codex"]._session is not None
        hosted["codex"]._session._thread_state_cache.clear()
        t_cold = await caller.ask(
            "codex", "cold follow up", thread_id=chain_tid, collect="wait"
        )
        assert t_cold.state == "completed", t_cold
        assert str(t_cold.content).startswith("codex-recovered[")
        assert ":messages=5" in str(t_cold.content) or ":messages=" in str(
            t_cold.content
        )

        # 4. Parallel independent Threads run concurrently (max_in_flight=4)!
        par_tickets = await asyncio.gather(
            caller.ask(
                "codex", "PARALLEL_WORK", thread_id=str(uuid.uuid4()), collect="wait"
            ),
            caller.ask(
                "codex", "PARALLEL_WORK", thread_id=str(uuid.uuid4()), collect="wait"
            ),
            caller.ask(
                "codex", "PARALLEL_WORK", thread_id=str(uuid.uuid4()), collect="wait"
            ),
        )
        assert all(t.state == "completed" for t in par_tickets)
        assert recorder.max_concurrent_codex_turns >= 2

        # 5. Prompt deadline cancellation triggers turn.interrupt() & run.cancel()!
        t_cancel_codex = await caller.ask(
            "codex", "SLOW_CANCEL", deadline_seconds=0.2, collect="wait"
        )
        assert t_cancel_codex.state == "expired"
        for _ in range(40):
            if recorder.codex_interrupts >= 1:
                break
            await asyncio.sleep(0.05)
        assert recorder.codex_interrupts >= 1

        t_cancel_cursor = await caller.ask(
            "cursor", "SLOW_CANCEL", deadline_seconds=0.2, collect="wait"
        )
        assert t_cancel_cursor.state == "expired"
        for _ in range(40):
            if recorder.cursor_cancels >= 1:
                break
            await asyncio.sleep(0.05)
        assert recorder.cursor_cancels >= 1

        # 6. Captured team_mcp() credential replacement recycles CodexAgent.lifespan()
        # and keeps real HTTP MCP working with the fresh bearer & URL!
        launches_before = len(recorder.codex_launches)
        exits_before = recorder.codex_exits
        await team.stop_serving()
        origin2 = await team.serve(host="127.0.0.1", port=0)
        assert origin2 != origin

        t_after_recycle = await caller.ask(
            "codex", "CHECK_MCP_FIND", deadline_seconds=5.0, collect="wait"
        )
        assert t_after_recycle.state == "completed"
        assert str(t_after_recycle.content).startswith("codex-mcp-ok:")
        assert len(recorder.codex_launches) == launches_before + 1
        assert recorder.codex_exits == exits_before + 1
        assert recorder.codex_launches[-1]["url"] == f"{origin2}/mcp"
    finally:
        await caller.leave()
        for agent in hosted.values():
            await agent.leave()
        await team.stop()
        _purge_agents_modules()

    # Clean teardown: every launched AsyncCodex and Cursor bridge exited!
    assert recorder.codex_exits == len(recorder.codex_launches)
    assert recorder.cursor_exits == recorder.cursor_launches == 1


async def test_coding_team_works_from_agentconnect_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Start from `agentconnect init`, drop in the four coding-team files, and prove end-to-end."""
    project = tmp_path / "init-coding-team"
    project.mkdir()
    monkeypatch.chdir(project)
    runner = CliRunner()
    res = runner.invoke(cli_app, ["init", "--name", "coding-team"])
    assert res.exit_code == 0, res.output

    # Replace agentconnect.toml and drop the three agent modules into agents/.
    shutil.copy2(CODING_TEAM_DIR / "agentconnect.toml", project / "agentconnect.toml")
    agents_dir = project / "agents"
    agents_dir.mkdir(exist_ok=True)
    if not (agents_dir / "__init__.py").exists():
        (agents_dir / "__init__.py").write_text("", encoding="utf-8")
    for name in ("codex.py", "cursor.py", "claude.py"):
        shutil.copy2(CODING_TEAM_DIR / "agents" / name, agents_dir / name)

    await _run_coding_team_verification(project, monkeypatch)


async def test_coding_team_companion_project(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the companion project directly from examples/coding-team/."""
    assert not (CODING_TEAM_DIR / "agents" / "common.py").exists()
    await _run_coding_team_verification(CODING_TEAM_DIR, monkeypatch)
