"""Start, wait for, replace, and stop a CLI-owned Team process."""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from collections.abc import Callable
from typing import TypedDict

from agentconnect.cli.client import RuntimeClient
from agentconnect.cli.output import origin_host
from agentconnect.cli.process import (
    inspect_process,
    is_owned_team_process,
    terminate_pid,
)
from agentconnect.cli.state import clear_owned_state, read_state
from agentconnect.config.models import TeamConfig
from agentconnect.team.errors import TeamError

LAUNCH_WAIT_SECONDS = 60.0
READY_POLL_SECONDS = 0.15
LAUNCH_KEY_ENV = "AGENTCONNECT_LAUNCH_KEY"


class ReadyTeam(TypedDict):
    team: str
    url: str
    mcp: str
    pid: int
    config_file: str
    online: list[str]
    host: str


class LaunchError(RuntimeError):
    """Launch, wait, or replacement failed."""

    def __init__(self, message: str, *, code: str = "unavailable") -> None:
        super().__init__(message)
        self.code = code


def spawn_detached(config_path: Path) -> tuple[subprocess.Popen[bytes], str]:
    """Start ``agentconnect up --file`` without inheriting the caller's stdio.

    Returns the child handle and a launch key. On Windows a venv
    ``python.exe`` is a launcher that re-execs the base interpreter, so
    the published Team PID may be a descendant of this handle. The key
    identifies this start in published state.
    """
    command = [
        sys.executable,
        "-m",
        "agentconnect.cli",
        "up",
        "--file",
        str(config_path.resolve()),
    ]
    key = secrets.token_hex(16)
    env = os.environ.copy()
    env[LAUNCH_KEY_ENV] = key
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(
        command,
        cwd=config_path.parent,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        start_new_session=sys.platform != "win32",
    ), key


def stop_owned(config_path: Path, *, expected: dict[str, object] | None = None) -> None:
    """Stop the CLI-owned process for ``config_path``, matching ``down``.

    Raises:
        LaunchError: Ownership cannot be verified, or the process did not stop.
    """
    state = read_state(config_path)
    if expected is not None and state != expected:
        raise LaunchError(
            "Team changed during replacement; check status and retry", code="busy"
        )
    if state is None or not isinstance(state.get("pid"), int):
        raise LaunchError(f"no running Team for {config_path}", code="not_found")
    pid = state["pid"]
    assert isinstance(pid, int)
    if pid == os.getpid():
        raise LaunchError(
            "refusing to stop the current process", code="invalid_request"
        )
    recorded = state.get("created")
    recorded_token = recorded if isinstance(recorded, str) and recorded else None
    if state.get("config_file") != str(config_path.resolve()):
        raise LaunchError("cannot verify Team file; not killed", code="forbidden")
    status, _live = inspect_process(pid)
    if status == "dead":
        clear_owned_state(config_path, pid=pid, created=recorded_token)
        return
    if not is_owned_team_process(state, config_path):
        if status == "unknown" or recorded_token is None:
            raise LaunchError(
                "cannot verify process identity; not killed", code="forbidden"
            )
        raise LaunchError(
            f"pid {pid} is not the Team started from {config_path}; not killed",
            code="forbidden",
        )
    if recorded_token is None:
        raise LaunchError(
            "cannot verify process identity; not killed", code="forbidden"
        )
    try:
        terminate_pid(pid, recorded_token)
    except Exception as exc:
        raise LaunchError(str(exc) or "could not stop Team process") from exc
    if inspect_process(pid)[0] != "dead":
        raise LaunchError(f"pid {pid} is still running")
    clear_owned_state(config_path, pid=pid, created=recorded_token)


def replace_owned(config_path: Path, *, warn: Callable[[str], None]) -> None:
    """Check the specific running Team again before interrupting it."""
    existing = read_state(config_path)
    if existing is None:
        return
    pid = existing.get("pid")
    if not is_owned_team_process(existing, config_path):
        if isinstance(pid, int) and inspect_process(pid)[0] == "dead":
            return
        raise LaunchError(
            "cannot verify process identity; not replaced", code="forbidden"
        )
    origin = existing.get("url")
    if (
        not isinstance(origin, str)
        or not origin
        or existing.get("config_file") != str(config_path.resolve())
    ):
        raise LaunchError("cannot verify running Team; not replaced", code="forbidden")
    try:
        with RuntimeClient(origin, timeout=5.0) as client:
            snapshot = client.status()
    except (TeamError, OSError, ValueError) as exc:
        raise LaunchError(
            "cannot check active work; use 'agentconnect down' to stop explicitly"
        ) from exc
    if snapshot.team_name != existing.get("team"):
        raise LaunchError("running Team does not match launch state; not replaced")
    if snapshot.open_tickets or any(m.get("mailbox_depth") for m in snapshot.members):
        raise LaunchError(
            f"Team {snapshot.team_name} has pending work ({snapshot.open_tickets} open tickets). "
            "Wait or use 'agentconnect down' to interrupt it.",
            code="busy",
        )
    warn(
        f"replacing Team {snapshot.team_name} (pid {pid}) at {origin}. In-memory state will be lost."
    )
    stop_owned(config_path, expected=existing)


def wait_until_ready(
    config_path: Path,
    config: TeamConfig,
    child: subprocess.Popen[bytes],
    *,
    launch_key: str,
    timeout: float = LAUNCH_WAIT_SECONDS,
) -> ReadyTeam:
    """Block until this launch is ready, or fail with the residual state.

    Readiness is this start's published state, the worker's live identity,
    a matching Runtime, and configured Agents online. The worker is left
    running on timeout. The Popen handle may be a Windows venv launcher
    whose descendant published the Team PID.
    """
    deadline = time.monotonic() + timeout
    last_reason = "the Runtime has not published launch state yet"
    while time.monotonic() < deadline:
        exit_code = child.poll()
        if exit_code is not None:
            raise LaunchError(
                f"Team exited during startup (exit {exit_code}). "
                "Run 'agentconnect up' in the foreground to see the startup error."
            )
        state = read_state(config_path)
        if not state or state.get("launch") != launch_key:
            time.sleep(READY_POLL_SECONDS)
            continue
        pid = state.get("pid")
        if not isinstance(pid, int) or state.get("config_file") != str(
            config_path.resolve()
        ):
            raise LaunchError("cannot verify launch state for this Team file")
        status, token = inspect_process(pid)
        created = state.get("created")
        if status == "dead":
            raise LaunchError(
                "Team process exited before it was ready", code="unavailable"
            )
        if (
            status != "live"
            or not isinstance(created, str)
            or not created
            or token != created
        ):
            last_reason = "process identity is not yet published"
            time.sleep(READY_POLL_SECONDS)
            continue
        origin = state.get("url")
        if not isinstance(origin, str) or not origin:
            last_reason = "published state has no origin"
            time.sleep(READY_POLL_SECONDS)
            continue
        try:
            with RuntimeClient(origin, timeout=2.0) as client:
                snapshot = client.status()
        except TeamError as exc:
            last_reason = exc.message
            time.sleep(READY_POLL_SECONDS)
            continue
        if snapshot.get("team_name") != config.team:
            last_reason = f"Runtime team {snapshot.get('team_name')!r} does not match {config.team!r}"
            time.sleep(READY_POLL_SECONDS)
            continue
        online_names = [
            str(member.get("name"))
            for member in snapshot.get("members") or []
            if member.get("kind") != "principal" and member.get("online")
        ]
        missing = [name for name in config.agents if name not in online_names]
        if missing:
            last_reason = "waiting for hosted Agents: " + ", ".join(missing)
            time.sleep(READY_POLL_SECONDS)
            continue
        if read_state(config_path) != state or not is_owned_team_process(
            state, config_path
        ):
            raise LaunchError("Team changed while checking readiness")
        return {
            "team": config.team,
            "url": origin,
            "mcp": f"{origin.rstrip('/')}/mcp",
            "pid": pid,
            "config_file": str(config_path),
            "online": online_names,
            "host": origin_host(origin),
        }
    raise LaunchError(
        f"Team was not ready within {timeout:g}s ({last_reason}). "
        "Startup may still be in progress. Check 'agentconnect status' before retrying.",
        code="unavailable",
    )
