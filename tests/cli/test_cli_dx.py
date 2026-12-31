"""v0.5 CLI lifecycle, result retrieval, structured errors, and live watch."""

from __future__ import annotations

import json
import re
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

from agentconnect.cli.preview import PLACEHOLDER
from agentconnect.cli.process import inspect_process
from agentconnect.config.loaders import dump_team_toml
from agentconnect.config.models import HostedAgentConfig, TeamConfig
from tests.cli.test_cli import run_cli


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_echo_team(
    root: Path, *, team: str, port: int, names: tuple[str, ...] = ("writer",)
) -> Path:
    agents = root / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "__init__.py").write_text("", encoding="utf-8")
    (agents / "echo.py").write_text(
        "from typing import Any\n"
        "from agentconnect.agent import BaseAgent\n"
        "\n"
        "class Echo(BaseAgent):\n"
        "    profile = {\n"
        '        "summary": "Echoes a request.",\n'
        '        "skills": [{"name": "echo", "description": "Return the request."}],\n'
        "    }\n"
        "    async def handle(self, message: Any, ctx: Any) -> Any:\n"
        '        if message.kind != "request":\n'
        "            return None\n"
        "        peer = None\n"
        '        if isinstance(message.content, str) and message.content.startswith("peer:"):\n'
        "            peer = message.content.split(':', 1)[1]\n"
        "            reply = await ctx.ask(peer, 'from-peer')\n"
        "            return {'from': ctx.sender, 'peer': reply.content}\n"
        "        return {'echo': message.content, 'sender': ctx.sender}\n",
        encoding="utf-8",
    )
    config = TeamConfig(
        team=team,
        embeddings="none",
        host="127.0.0.1",
        port=port,
        require_join_auth=True,
        store="memory",
        agents={
            name: HostedAgentConfig(entrypoint="agents.echo:Echo") for name in names
        },
    )
    path = root / "agentconnect.toml"
    path.write_text(dump_team_toml(config), encoding="utf-8")
    return path


def _wait_cli(
    *args: str, cwd: Path, timeout: float = 40.0
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "agentconnect.cli", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def test_help_lists_result_and_wait() -> None:
    def help_text(*args: str) -> str:
        result = run_cli(*args, "--help")
        assert result.returncode == 0, result.stderr
        # Colored help can style the two dashes of a long option separately.
        return re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)

    assert "result" in help_text()
    up_help = help_text("up")
    assert "--wait" in up_help
    assert "--replace" in up_help
    assert "--preview" in up_help
    watch_help = help_text("watch")
    assert "--agent" in watch_help
    assert "--verbose" in watch_help
    assert "--json" in watch_help


def test_ask_json_error_is_structured(tmp_path: Path) -> None:
    port = _free_port()
    _write_echo_team(tmp_path, team="demo", port=port)
    p = run_cli("ask", "writer", "hello", "--json", cwd=tmp_path)
    assert p.returncode != 0
    payload = json.loads(p.stdout)
    assert "error" in payload
    assert payload["error"]["code"]
    assert payload["error"]["message"]
    assert "\x1b[" not in p.stdout


def test_up_wait_ask_result_and_replace(tmp_path: Path) -> None:
    port = _free_port()
    config = _write_echo_team(tmp_path, team="demo", port=port)
    started = _wait_cli("up", "--wait", "--json", cwd=tmp_path, timeout=45)
    try:
        assert started.returncode == 0, started.stdout + started.stderr
        ready = json.loads(started.stdout)
        assert ready["team"] == "demo"
        assert ready["url"].endswith(str(port))
        assert "writer" in ready["online"]
        asked = run_cli("ask", "writer", "hello", "--json", cwd=tmp_path)
        assert asked.returncode == 0, asked.stdout + asked.stderr
        body = json.loads(asked.stdout)
        ticket = body["ticket"]
        assert ticket["state"] == "completed"
        collected = run_cli("result", ticket["id"], "--json", cwd=tmp_path)
        assert collected.returncode == 0
        again = json.loads(collected.stdout)
        assert again["state"] == "completed"
        assert "hello" in json.dumps(again)
        from typer.testing import CliRunner
        from agentconnect.cli.main import app

        trace = CliRunner().invoke(
            app, ["trace", ticket["trace_id"], "--file", str(config)]
        )
        assert trace.exit_code == 0, trace.output
        assert "accepted" in trace.stdout and "replied" in trace.stdout
        assert ticket["id"] in trace.stdout
        first_pid = int(ready["pid"])
        _write_echo_team(tmp_path, team="demo", port=port, names=("writer", "reader"))
        replaced = _wait_cli(
            "up", "--wait", "--replace", "--json", cwd=tmp_path, timeout=45
        )
        assert replaced.returncode == 0, replaced.stdout + replaced.stderr
        next_ready = json.loads(replaced.stdout)
        assert int(next_ready["pid"]) != first_pid
        assert set(next_ready["online"]) == {"writer", "reader"}
        assert inspect_process(first_pid)[0] == "dead"
        assert config.is_file()
    finally:
        run_cli("down", cwd=tmp_path)


def test_replace_refuses_without_flag(tmp_path: Path) -> None:
    port = _free_port()
    _write_echo_team(tmp_path, team="demo", port=port)
    started = _wait_cli("up", "--wait", "--json", cwd=tmp_path, timeout=45)
    try:
        assert started.returncode == 0, started.stdout + started.stderr
        refused = run_cli("up", "--wait", "--json", cwd=tmp_path)
        assert refused.returncode != 0
        payload = json.loads(refused.stdout)
        assert "already running" in payload["error"]["message"]
    finally:
        run_cli("down", cwd=tmp_path)


def test_same_team_name_separate_projects(tmp_path: Path) -> None:
    first = tmp_path / "one"
    second = tmp_path / "two"
    first.mkdir()
    second.mkdir()
    _write_echo_team(first, team="shared", port=_free_port())
    _write_echo_team(second, team="shared", port=_free_port())
    a = _wait_cli("up", "--wait", "--json", cwd=first, timeout=45)
    b = _wait_cli("up", "--wait", "--json", cwd=second, timeout=45)
    try:
        assert a.returncode == 0, a.stdout + a.stderr
        assert b.returncode == 0, b.stdout + b.stderr
        ra = json.loads(a.stdout)
        rb = json.loads(b.stdout)
        assert ra["pid"] != rb["pid"]
        assert ra["url"] != rb["url"]
        ask_a = run_cli("ask", "writer", "alpha", "--json", cwd=first)
        ask_b = run_cli("ask", "writer", "beta", "--json", cwd=second)
        assert json.loads(ask_a.stdout)["ticket"]["state"] == "completed"
        assert json.loads(ask_b.stdout)["ticket"]["state"] == "completed"
    finally:
        run_cli("down", cwd=first)
        run_cli("down", cwd=second)


def test_watch_json_and_concurrent_asks(tmp_path: Path) -> None:
    port = _free_port()
    _write_echo_team(tmp_path, team="demo", port=port, names=("writer", "reader"))
    started = _wait_cli("up", "--wait", "--json", cwd=tmp_path, timeout=45)
    try:
        assert started.returncode == 0, started.stdout + started.stderr
        origin = json.loads(started.stdout)["url"]
        watch = subprocess.Popen(
            [sys.executable, "-m", "agentconnect.cli", "watch", "--json"],
            cwd=str(tmp_path),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            try:
                assert watch.stderr and watch.stdout
                ready = pool.submit(watch.stderr.readline)
                assert "Watching" in ready.result(timeout=30)
                one = pool.submit(
                    run_cli, "ask", "writer", "one", "--json", cwd=tmp_path
                )
                two = pool.submit(
                    run_cli, "ask", "reader", "two", "--json", cwd=tmp_path
                )
                for future in (one, two):
                    response = future.result(timeout=40)
                    assert json.loads(response.stdout)["ticket"]["state"] == "completed"
                peer = run_cli("ask", "writer", "peer:reader", "--json", cwd=tmp_path)
                assert peer.returncode == 0, peer.stdout + peer.stderr
                ticket = json.loads(peer.stdout)["ticket"]
                assert ticket["state"] == "completed"
                events = []
                while True:
                    item = json.loads(
                        pool.submit(watch.stdout.readline).result(timeout=15)
                    )
                    events.append(item)
                    if (
                        item.get("type") == "replied"
                        and item.get("message_id") == ticket["id"]
                    ):
                        break
            finally:
                watch.terminate()
                watch.communicate(timeout=10)
        kinds = {item.get("type") for item in events}
        assert "accepted" in kinds
        assert all("actor_membership_id" not in item for item in events)
        assert all(item.get("origin") == origin for item in events)
        assert any(
            e["type"] == "accepted"
            and e["detail"]["sender"] == "writer@demo"
            and e["detail"]["recipient"] == "reader@demo"
            for e in events
        )
    finally:
        run_cli("down", cwd=tmp_path)


def test_result_wait_leaves_open_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentconnect.cli.client import RuntimeClient

    port = _free_port()
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / "__init__.py").write_text("", encoding="utf-8")
    (agents / "slow.py").write_text(
        "from typing import Any\n"
        "from agentconnect.agent import BaseAgent\n"
        "class Slow(BaseAgent):\n"
        "    profile = {'summary': 'Holds work.', 'skills': [{'name': 'hold', 'description': 'Hold'}]}\n"
        "    async def handle(self, message: Any, ctx: Any) -> Any:\n"
        "        ctx.defer()\n"
        "        return None\n",
        encoding="utf-8",
    )
    config_path = tmp_path / "agentconnect.toml"
    config_path.write_text(
        dump_team_toml(
            TeamConfig(
                team="demo",
                embeddings="none",
                host="127.0.0.1",
                port=port,
                require_join_auth=True,
                agents={"slow": HostedAgentConfig(entrypoint="agents.slow:Slow")},
            )
        ),
        encoding="utf-8",
    )
    started = _wait_cli("up", "--wait", "--json", cwd=tmp_path, timeout=45)
    try:
        assert started.returncode == 0, started.stdout + started.stderr
        origin = json.loads(started.stdout)["url"]
        monkeypatch.setattr("agentconnect.cli.main._RESULT_WAIT_SECONDS", 0.4)
        with RuntimeClient(origin, timeout=10) as client:
            body = client.ask("slow", "hold", collect="ticket")
        ticket_id = body["ticket"]["id"]
        assert body["ticket"]["state"] == "open"
        from typer.testing import CliRunner
        from agentconnect.cli.main import app

        collected = CliRunner().invoke(
            app, ["result", ticket_id, "--wait", "--json", "--file", str(config_path)]
        )
        assert collected.exit_code != 0
        payload = json.loads(collected.stdout)
        assert payload["state"] == "open"
        assert payload["id"] == ticket_id
        blocked = run_cli("up", "--wait", "--replace", "--json", cwd=tmp_path)
        assert blocked.returncode != 0
        assert json.loads(blocked.stdout)["error"]["code"] == "busy"
        with httpx.Client(timeout=2.0) as http:
            status = http.get(origin + "/agentconnect/v1/status")
            assert status.status_code == 200
    finally:
        run_cli("down", cwd=tmp_path)


def test_invalid_toml_and_port_conflict(tmp_path: Path) -> None:
    bad = tmp_path / "broken"
    bad.mkdir()
    (bad / "agentconnect.toml").write_text("team = [\n", encoding="utf-8")
    failed = run_cli("up", "--wait", "--json", cwd=bad)
    assert failed.returncode != 0
    payload = json.loads(failed.stdout)
    assert payload["error"]["code"]
    assert "Traceback" not in failed.stdout + failed.stderr

    port = _free_port()
    first = tmp_path / "a"
    second = tmp_path / "b"
    first.mkdir()
    second.mkdir()
    _write_echo_team(first, team="one", port=port)
    _write_echo_team(second, team="two", port=port)
    started = _wait_cli("up", "--wait", "--json", cwd=first, timeout=45)
    try:
        assert started.returncode == 0
        conflict = _wait_cli("up", "--wait", "--json", cwd=second, timeout=20)
        assert conflict.returncode != 0
        err = json.loads(conflict.stdout)
        assert err["error"]["message"]
    finally:
        run_cli("down", cwd=first)


@pytest.mark.asyncio
async def test_preview_tap_stays_off_trace_and_status(tmp_path: Path) -> None:
    from uuid import uuid4

    from agentconnect.cli.hosting import (
        construct_hosted_agent,
        ensure_import_path,
        team_from_config,
    )
    from agentconnect.cli.preview import (
        local_preview,
        allowed_membership_ids,
    )
    from agentconnect.config.loaders import load_selected_team
    from agentconnect.core.base import dump_public

    port = _free_port()
    config = _write_echo_team(tmp_path, team="demo", port=port)
    ensure_import_path(tmp_path)
    _, team_config = load_selected_team(config, start=tmp_path)
    team = team_from_config(team_config)
    agent = construct_hosted_agent("writer", team_config.agents["writer"])
    seen: list[str] = []
    await team.start()
    try:
        await agent.join(team)
        token = await team.ensure_operator_session()
        allowed = await allowed_membership_ids(team, [agent])

        def observe(event, message):
            if text := local_preview(message, allowed):
                seen.append(text)

        team._local_activity = observe
        secret = "token=sk-abcdefghijklmnopqrstuvwxyz"
        result = dump_public(
            await team.send(
                token,
                {
                    "id": str(uuid4()),
                    "recipient": "writer",
                    "kind": "request",
                    "content": secret,
                    "collect": "wait",
                },
            )
        )
        assert result["ticket"]["state"] == "completed"
        assert seen == [PLACEHOLDER, PLACEHOLDER]
        assert all("sk-" not in line for line in seen)
        trace = (
            await team.get_trace(token, result["message"]["trace_id"])
        ).model_dump()
        dumped = json.dumps(trace)
        assert "sk-abcdefghijklmnopqrstuvwxyz" not in dumped
        assert "token=sk-" not in dumped
        status = await team.status(token)
        assert "sk-" not in json.dumps(status.model_dump())
    finally:
        await agent.leave()
        await team.stop()


def test_machine_errors_do_not_require_scraping(tmp_path: Path) -> None:
    from typer.testing import CliRunner
    from agentconnect.cli.main import app

    for cmd in [
        ["status"],
        ["watch"],
        ["result", "bad-id"],
        ["ask", "writer", "hello"],
        ["down"],
    ]:
        result = CliRunner().invoke(
            app, [*cmd, "--file", str(tmp_path / "missing.toml"), "--json"]
        )
        assert result.exit_code == 1
        assert json.loads(result.stdout)["error"]["code"] in {
            "not_found",
            "invalid_request",
        }
