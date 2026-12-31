"""Operator commands for one Team.

`up` starts the Runtime from `agentconnect.toml` or
`[tool.agentconnect]` in `pyproject.toml`, then joins the hosted
Agents. The other commands call that Runtime over loopback HTTP as the
reserved `operator` Membership.

    agentconnect init
    agentconnect up
    agentconnect up --wait
    agentconnect find "someone who can draft a summary"
    agentconnect ask writer "Draft two paragraphs"
    agentconnect result <ticket-id> --wait
    agentconnect trace <trace-id>
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import sys
import threading
import traceback
import time
from typing import Any, Mapping
from uuid import UUID
import math
from pathlib import Path
from typing import Annotated, NoReturn, Optional

import typer

from agentconnect import __version__
from agentconnect.agent import BaseAgent
from agentconnect.cli import doctor as doctor_cmds
from agentconnect.cli.activity import ActivityPrinter
from agentconnect.cli.client import RuntimeClient
from agentconnect.cli.hosting import (
    construct_hosted_agent,
    ensure_import_path,
    team_from_config,
)
from agentconnect.cli.launch import (
    LAUNCH_KEY_ENV,
    LaunchError,
    replace_owned,
    stop_owned,
    spawn_detached,
    wait_until_ready,
)
from agentconnect.cli.origin import resolve_runtime_origin
from agentconnect.cli.output import (
    emit_json,
    enable_windows_vt,
    fail,
    fail_error,
    progress,
    sanitize_field,
    use_color,
)
from agentconnect.cli.preview import (
    local_preview,
    PreviewError,
    allowed_membership_ids,
    refuse_preview,
)
from agentconnect.cli.process import (
    is_owned_team_process,
    process_created_token,
)
from agentconnect.cli.state import (
    clear_owned_state,
    publish_state,
    read_state,
)
from agentconnect.cli.templates import (
    AGENTS_INIT_PY,
    ASSISTANT_PY,
    SHARED_PY,
    TOOLS_INIT_PY,
)
from agentconnect.config.loaders import (
    TOML_FILENAME,
    dump_team_toml,
    find_config_file,
    load_selected_team,
)
from agentconnect.config.models import HostedAgentConfig, TeamConfig
from agentconnect.core.base import JsonValue
from agentconnect.core.ticket import Ticket
from agentconnect.team.errors import TeamError
from agentconnect.team.runtime import Team

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Start a Team, send work, and follow agent activity. Start with init, then up --wait.",
)

_RESULT_WAIT_SECONDS = 35.0
_RESULT_POLL_SECONDS = 0.25


def _die(message: str, code: int = 1) -> NoReturn:
    progress(message)
    raise typer.Exit(code=code)


def _concise(exc: BaseException, *, limit: int = 400) -> str:
    text = str(exc).strip() or type(exc).__name__
    text = " ".join(part.strip() for part in text.splitlines() if part.strip())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _die_exc(exc: BaseException) -> NoReturn:
    _die(_concise(exc))


def _die_startup(config_path: Path, exc: BaseException) -> NoReturn:
    if os.environ.get("AGENTCONNECT_CLI_TRACE"):
        traceback.print_exc()
    _die(f"{config_path}: {_concise(exc)}")


def _resolve_url(
    url: Optional[str],
    *,
    file: Optional[Path] = None,
    root: Optional[Path] = None,
) -> str:
    try:
        return resolve_runtime_origin(url=url, file=file, start=root)
    except (FileNotFoundError, ValueError, OSError) as exc:
        raise TeamError("invalid_request", _concise(exc)) from exc


def _client(
    url: Optional[str],
    *,
    file: Optional[Path] = None,
    timeout: float = 35.0,
) -> RuntimeClient:
    try:
        return RuntimeClient(_resolve_url(url, file=file), timeout=timeout)
    except ValueError as exc:
        raise TeamError("invalid_request", "Expected an HTTP Runtime URL") from exc


def _handle_team_error(exc: TeamError, *, as_json: bool = False) -> NoReturn:
    fail_error(exc, as_json=as_json)


@app.command("version")
def version() -> None:
    """Print the installed AgentConnect version."""
    typer.echo(__version__)


@app.command("init")
def init(
    name: Annotated[str, typer.Option("--name", help="Team name.")] = "content-squad",
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Replace existing Team files and the starter Agent.",
        ),
    ] = False,
) -> None:
    """Scaffold agentconnect.toml, one hosted Agent, and a shared MCP tool.

    Writes `agentconnect.toml`, `agents/assistant.py`, and `tools/shared.py`
    in the current directory. Existing files are left alone unless
    `--force` is set.

    Examples:
        ```bash
        agentconnect init --name content-squad
        ```
    """
    root = Path.cwd()
    try:
        existing = find_config_file(root)
    except ValueError as exc:
        if not force:
            _die_exc(exc)
        existing = None
    if existing is not None and not force:
        _die(
            f"Team configuration already exists at {existing}. "
            "Start it with 'agentconnect up', or replace starter files with "
            "'agentconnect init --force'."
        )
    try:
        config = TeamConfig(
            team=name,
            store="memory",
            embeddings="auto",
            host="127.0.0.1",
            port=9000,
            require_join_auth=True,
            tools=["tools.shared:ping"],
            agents={
                "assistant": HostedAgentConfig(
                    entrypoint="agents.assistant:create_assistant",
                )
            },
        )
    except Exception as exc:
        _die_exc(exc)
    toml_path = root / TOML_FILENAME
    toml_path.write_text(
        "# Scaffold from `agentconnect init`. Secrets stay in the environment.\n"
        "# Extra tools are published on Team MCP; connecting a harness is a\n"
        "# separate step. Independently deployed Agents join by URL/token.\n"
        + dump_team_toml(config),
        encoding="utf-8",
    )
    agents_dir = root / "agents"
    agents_dir.mkdir(exist_ok=True)
    tools_dir = root / "tools"
    tools_dir.mkdir(exist_ok=True)
    init_py = agents_dir / "__init__.py"
    assistant_py = agents_dir / "assistant.py"
    tools_init_py = tools_dir / "__init__.py"
    shared_py = tools_dir / "shared.py"
    if not init_py.exists() or force:
        init_py.write_text(AGENTS_INIT_PY, encoding="utf-8")
    if not tools_init_py.exists() or force:
        tools_init_py.write_text(TOOLS_INIT_PY, encoding="utf-8")
    if not shared_py.exists() or force:
        shared_py.write_text(SHARED_PY, encoding="utf-8")
        typer.echo(f"Wrote {shared_py}")
    if assistant_py.exists() and not force:
        typer.echo(f"Wrote {toml_path} (left existing {assistant_py})")
    else:
        assistant_py.write_text(ASSISTANT_PY, encoding="utf-8")
        typer.echo(f"Wrote {toml_path}")
        typer.echo(f"Wrote {assistant_py}")
    typer.echo(
        "Next: agentconnect up --wait (background) or agentconnect up (live activity)"
    )


@app.command("up")
def up(
    file: Annotated[
        Optional[Path],
        typer.Option(
            "--file",
            help="Team file. Overrides saved state and discovery.",
        ),
    ] = None,
    detach: Annotated[
        bool,
        typer.Option(
            "--detach", help="Start in the background and return immediately."
        ),
    ] = False,
    wait: Annotated[
        bool,
        typer.Option(
            "--wait",
            help="Start in the background and wait until this launch is ready.",
        ),
    ] = False,
    replace: Annotated[
        bool,
        typer.Option(
            "--replace",
            help="Stop the CLI-owned Team for this file, then start from current files.",
        ),
    ] = False,
    preview: Annotated[
        bool,
        typer.Option(
            "--preview",
            help="Foreground only. Print short local message text under matching events.",
        ),
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print JSON. Requires --wait.")
    ] = False,
) -> None:
    """Start the Team and its hosted Agents from a Team file.

    Foreground `up` binds loopback HTTP, joins hosted Agents, prints a
    readiness summary, and streams compact live activity until
    interrupted. `--detach` starts a background process and returns
    before the Runtime is ready. `--wait` also starts in the background
    but waits until this launch is ready. `--replace` is the only way
    `up` will stop a Team this CLI started for the same file.

    Examples:
        ```bash
        agentconnect up
        agentconnect up --wait --json
        agentconnect up --wait --replace
        agentconnect up --preview
        ```
    """
    if as_json and not wait:
        fail("--json on up requires --wait", code="invalid_request", as_json=True)
    if wait:
        detach = True
    root = Path.cwd()
    try:
        config_path, config = load_selected_team(file, start=root)
    except FileNotFoundError:
        fail(
            "Team file was not found. Run 'agentconnect init'.",
            code="not_found",
            as_json=as_json,
        )
    except (ValueError, OSError) as exc:
        fail(_concise(exc), code="invalid_request", as_json=as_json)
    if preview:
        try:
            refuse_preview(config, detach=detach, wait=wait, as_json=as_json)
        except PreviewError as exc:
            fail(str(exc), code="invalid_request", as_json=as_json)
    if not as_json:
        progress(f"using {config_path}")
    if replace:
        try:
            replace_owned(config_path, warn=progress)
        except LaunchError as exc:
            fail(str(exc), code=exc.code, as_json=as_json)
    else:
        existing = read_state(config_path)
        if existing and is_owned_team_process(existing, config_path):
            fail(
                f"Team {config.team} already running at {existing.get('url')} "
                f"(pid {existing.get('pid')}). Use 'agentconnect watch' or 'agentconnect up --wait --replace' after edits.",
                as_json=as_json,
            )
    if detach:
        _run_detached(config_path, config, wait=wait, as_json=as_json)
        return
    try:
        asyncio.run(_run_up(config, config_path, preview=preview))
    except KeyboardInterrupt:
        raise typer.Exit(code=0)
    except (SystemExit, typer.Exit):
        raise
    except Exception as exc:
        _die_startup(config_path, exc)


def _run_detached(
    config_path: Path,
    config: TeamConfig,
    *,
    wait: bool,
    as_json: bool,
) -> None:
    try:
        child, launch_key = spawn_detached(config_path)
    except OSError as exc:
        fail(_concise(exc), code="unavailable", as_json=as_json)
    if not wait:
        typer.echo(
            "starting Team in the background. Check readiness with agentconnect status"
        )
        return
    if not as_json:
        progress(
            f"Starting {config.team} in the background and waiting for hosted agents..."
        )
    try:
        ready = wait_until_ready(config_path, config, child, launch_key=launch_key)
    except LaunchError as exc:
        fail(str(exc), code=exc.code, as_json=as_json)
    except KeyboardInterrupt:
        fail(
            "Stopped waiting. Startup may continue. Check agentconnect status.",
            as_json=as_json,
            exit_code=130,
        )
    if as_json:
        emit_json(ready)
        return
    printer = ActivityPrinter(
        team=str(ready["team"]),
        origin=str(ready["url"]),
        color=use_color(stream=sys.stdout),
    )
    typer.echo(
        printer.format_header(
            [
                {"kind": "agent", "online": True, "name": name}
                for name in ready["online"]
            ],
            expected=len(config.agents),
        ),
        color=printer.color,
    )
    progress(
        "Ready. Use agentconnect watch for live activity or agentconnect down to stop."
    )


async def _run_up(
    config: TeamConfig,
    config_path: Path,
    *,
    preview: bool = False,
) -> None:
    launch_key = os.environ.pop(LAUNCH_KEY_ENV, None)
    try:
        ensure_import_path(config_path.parent)
        team = team_from_config(config)
        agents = [
            construct_hosted_agent(name, spec) for name, spec in config.agents.items()
        ]
    except (KeyboardInterrupt, SystemExit, typer.Exit):
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        _die_startup(config_path, exc)
    joined: list[BaseAgent] = []
    pid = os.getpid()
    published: Optional[str] = None
    try:
        await team.start()
        try:
            url = await team.serve(host=config.host, port=config.port)
            for agent in agents:
                await agent.join(team)
                joined.append(agent)
        except KeyboardInterrupt:
            raise
        except SystemExit as exc:
            if exc.code in {0, None}:
                raise
            _die_startup(config_path, RuntimeError(f"HTTP serving failed ({exc.code})"))
        except typer.Exit:
            raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _die_startup(config_path, exc)
        created = process_created_token(pid)
        if not created:
            _die_startup(config_path, RuntimeError("could not read process identity"))
        try:
            publish_state(
                config_path,
                pid=pid,
                url=url,
                team=config.team,
                created=created,
                launch=launch_key,
            )
        except RuntimeError as exc:
            _die_startup(config_path, exc)
        published = created
        if launch_key:
            await asyncio.Event().wait()
        else:
            await _live_foreground(team, config, url, joined, preview=preview)
    finally:
        team._local_activity = None
        for agent in joined:
            leave = getattr(agent, "leave", None)
            if leave is not None:
                try:
                    await leave()
                except Exception:
                    pass
        await team.stop()
        if published is not None:
            clear_owned_state(config_path, pid=pid, created=published)


async def _live_foreground(
    team: Team, config: TeamConfig, url: str, hosted: list[BaseAgent], *, preview: bool
) -> None:
    enable_windows_vt()
    snapshot = await team.status(await team.ensure_operator_session())
    printer = ActivityPrinter(
        team=config.team, origin=url, color=use_color(stream=sys.stdout)
    )
    allowed = await allowed_membership_ids(team, hosted) if preview else frozenset()
    display: asyncio.Queue[tuple[Mapping[str, Any], str]] = asyncio.Queue(maxsize=256)
    lost = 0

    def observe(event: Mapping[str, Any], message: Mapping[str, Any] | None) -> None:
        nonlocal lost
        if display.full():
            lost += 1
            return
        display.put_nowait((event, local_preview(message, allowed) if allowed else ""))

    team._local_activity = observe
    if preview:
        progress(
            "Local previews on. Terminal history, sharing and recording can expose message text."
        )
    typer.echo(
        printer.format_header(
            [m.model_dump() for m in snapshot.members], expected=len(config.agents)
        ),
        color=printer.color,
    )
    progress(
        "Live activity. Ctrl+C stops this Team. Use another terminal to send work."
    )
    while True:
        try:
            event, text = await asyncio.wait_for(display.get(), timeout=0.5)
        except asyncio.TimeoutError:
            lines = printer.flush_burst()
        else:
            lines = printer.lines_for_event(event, text)
        if lost:
            lines.insert(0, f"  {lost} events skipped (display busy)")
            lost = 0
        if lines:
            try:
                await asyncio.to_thread(
                    typer.echo, "\n".join(lines), color=printer.color
                )
            except OSError:
                team._local_activity = None
                await asyncio.Event().wait()


@app.command("down")
def down(
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Team file. Overrides saved state and discovery."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Stop the process this CLI started for the selected Team file.

    A Runtime you started in Python keeps running. If this CLI cannot
    confirm that it owns the process, it leaves the process and the
    saved record alone.

    Examples:
        ```bash
        agentconnect down
        ```
    """
    try:
        config_path, _ = load_selected_team(file, start=Path.cwd())
        stop_owned(config_path)
    except FileNotFoundError:
        fail("no running Team in this directory", code="not_found", as_json=as_json)
    except (ValueError, OSError) as exc:
        fail(_concise(exc), code="invalid_request", as_json=as_json)
    except LaunchError as exc:
        fail(str(exc), code=exc.code, as_json=as_json)
    if as_json:
        emit_json({"stopped": True, "config_file": str(config_path)})
    else:
        typer.echo("stopped")


@app.command("status")
def status(
    url: Annotated[
        Optional[str],
        typer.Option(
            "--url",
            help="Runtime origin. Overrides --file, saved state, and discovery.",
        ),
    ] = None,
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Team file. Overrides saved state and discovery."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Show members, online state, Mailbox depths, and open Tickets.

    Talks to the running Runtime as the reserved `operator` Membership.
    `--url` overrides `--file`, saved state, and discovery.

    Examples:
        ```bash
        agentconnect status
        agentconnect status --json
        ```
    """
    try:
        with _client(url, file=file) as client:
            snapshot = client.status()
    except TeamError as exc:
        _handle_team_error(exc, as_json=as_json)
    if as_json:
        emit_json(snapshot)
        return
    typer.echo(
        f"{snapshot['team_name']}  persistence={snapshot['persistence']}  "
        f"open_tickets={snapshot['open_tickets']}"
    )
    origin = snapshot.get("origin")
    if origin:
        typer.echo(f"origin {origin}")
    for member in snapshot.get("members") or []:
        flag = "online" if member.get("online") else "offline"
        kind = member.get("kind") or "agent"
        if kind == "principal":
            typer.echo(f"  {member['address']:28} {flag:7}  principal")
            continue
        typer.echo(
            f"  {member['address']:28} {flag:7}  "
            f"mailbox={member['mailbox_depth']}  tickets={member['open_tickets']}"
        )


token_app = typer.Typer(no_args_is_help=True, help="Issue and revoke join tokens.")
app.add_typer(token_app, name="token")


@token_app.command("issue")
def token_issue(
    name: Annotated[
        Optional[str], typer.Option("--name", help="Bind the token to this Agent name.")
    ] = None,
    did: Annotated[
        Optional[str], typer.Option("--did", help="Bind the token to this Agent DID.")
    ] = None,
    ttl: Annotated[
        Optional[float], typer.Option("--ttl", help="Lifetime in seconds.")
    ] = None,
    single_use: Annotated[
        bool, typer.Option("--single-use", help="Consume the token on the first join.")
    ] = False,
    url: Annotated[Optional[str], typer.Option("--url")] = None,
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Team file. Overrides saved state and discovery."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Issue a join token for a network Agent.

    `--did` binds the token to that identity. `--name` restricts the
    requested name. Omit both for an invite that any proving Agent can
    consume. Prints the token secret, then `expires_at`.

    Examples:
        ```bash
        agentconnect token issue --name writer
        ```
    """
    try:
        with _client(url, file=file) as client:
            issued = client.issue_token(
                name=name, agent_did=did, ttl_seconds=ttl, single_use=single_use
            )
    except TeamError as exc:
        _handle_team_error(exc, as_json=as_json)
    if as_json:
        emit_json(issued)
        return
    typer.echo(issued["token"])
    typer.echo(f"expires_at {issued['expires_at']}")


@token_app.command("revoke")
def token_revoke(
    token: Annotated[str, typer.Argument(help="Token secret to revoke.")],
    url: Annotated[Optional[str], typer.Option("--url")] = None,
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Team file. Overrides saved state and discovery."),
    ] = None,
) -> None:
    """Revoke a join token and drop Sessions created from it.

    A later join with this token fails. Waiting sends from those
    Sessions return unauthorized.

    Examples:
        ```bash
        agentconnect token revoke TOKEN
        ```
    """
    try:
        with _client(url, file=file) as client:
            client.revoke_token(token)
    except TeamError as exc:
        _handle_team_error(exc)
    typer.echo("revoked")


@app.command("find")
def find(
    query: Annotated[str, typer.Argument(help="Natural-language need.")],
    limit: Annotated[Optional[int], typer.Option("--limit", min=1, max=100)] = None,
    url: Annotated[Optional[str], typer.Option("--url")] = None,
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Team file. Overrides saved state and discovery."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Search this Team's Directory.

    Prints ranked Addresses and summaries. The operator is excluded from
    results. Omit `--limit` for every other member, at most 100.

    Examples:
        ```bash
        agentconnect find "someone who can draft a summary"
        ```
    """
    try:
        with _client(url, file=file) as client:
            result = client.find(query, limit=limit)
    except TeamError as exc:
        _handle_team_error(exc, as_json=as_json)
    if as_json:
        emit_json(result)
        return
    matches = result.get("matches") or []
    if not matches:
        typer.echo("no matches")
        return
    for match in matches:
        summary = match.get("summary") or ""
        typer.echo(f"{match['address']}  {sanitize_field(summary, limit=400)}")


@app.command("ask")
def ask(
    address: Annotated[str, typer.Argument(help="Recipient Address.")],
    question: Annotated[str, typer.Argument(help="Request content.")],
    deadline: Annotated[
        Optional[float],
        typer.Option(
            "--deadline",
            help="Seconds until the Ticket expires. Omit to use the Runtime work lifetime.",
        ),
    ] = None,
    url: Annotated[Optional[str], typer.Option("--url")] = None,
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Team file. Overrides saved state and discovery."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Send reply-expected work and wait for the Ticket.

    The wait can end with an open Ticket. This command does not send the
    request again to collect a later reply. Use `result` with the Ticket
    id to collect it.

    Content that looks like JSON is parsed as JSON. `--deadline` is
    seconds until the Ticket expires; omit it to use the Runtime work
    lifetime. Prints the trace id, Ticket state, and any response then
    available.

    Examples:
        ```bash
        agentconnect ask writer "Draft two paragraphs"
        ```
    """
    if deadline is not None and (not math.isfinite(deadline) or deadline <= 0):
        fail(
            "--deadline requires a positive number of seconds",
            code="invalid_request",
            as_json=as_json,
        )
    content: JsonValue = question
    stripped = question.strip()
    if stripped[:1] in "{[":
        try:
            content = json.loads(stripped)
        except json.JSONDecodeError:
            content = question
    try:
        with _client(
            url, file=file, timeout=max(35.0, (deadline or 0.0) + 10.0)
        ) as client:
            result = client.ask(address, content, deadline_seconds=deadline)
    except TeamError as exc:
        _handle_team_error(exc, as_json=as_json)
    except OverflowError:
        fail(
            "--deadline exceeds the supported date range",
            code="invalid_request",
            as_json=as_json,
        )
    message = result.get("message") or {}
    ticket = result.get("ticket") or {}
    if as_json:
        emit_json(result)
        return
    trace_id = message.get("trace_id")
    if trace_id:
        typer.echo(f"trace {trace_id}")
    state = ticket.get("state")
    if state:
        typer.echo(f"ticket {ticket.get('id')} {state}")
    if ticket.get("response"):
        typer.echo(json.dumps(ticket["response"].get("content"), indent=2))
    elif ticket.get("error"):
        error = ticket["error"]
        typer.echo(
            f"{error.get('code')}: {sanitize_field(error.get('message'), limit=500)}"
        )
    elif result.get("status") == "accepted":
        typer.echo("accepted")
    if state == "open" and ticket.get("id"):
        typer.echo(f"agentconnect result {ticket['id']} --wait")


@app.command("result")
def result_cmd(
    ticket_id: Annotated[str, typer.Argument(help="Ticket id from ask or a Message.")],
    wait: Annotated[
        bool,
        typer.Option(
            "--wait",
            help="Poll this Ticket until it is terminal or the local wait budget ends.",
        ),
    ] = False,
    url: Annotated[Optional[str], typer.Option("--url")] = None,
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Team file. Overrides saved state and discovery."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Read a Ticket this operator already requested.

    Does not send the work again. `--wait` uses a finite budget and paced
    reads. Interruption or a local timeout leaves the job running.

    Examples:
        ```bash
        agentconnect result TICKET_ID
        agentconnect result TICKET_ID --wait --json
        ```
    """
    try:
        ticket_id = str(UUID(ticket_id))
    except ValueError:
        fail("Use the Ticket UUID from ask.", code="invalid_request", as_json=as_json)
    try:
        with _client(url, file=file) as client:
            ticket = _collect_ticket(client, ticket_id, wait=wait)
    except KeyboardInterrupt:
        fail(
            f"Stopped waiting. Check agentconnect result {ticket_id} --wait.",
            as_json=as_json,
            exit_code=130,
        )
    except TeamError as exc:
        _handle_team_error(exc, as_json=as_json)
    if as_json:
        emit_json(ticket)
    else:
        _print_ticket(ticket)
        if ticket.state == "open":
            typer.echo(f"agentconnect result {ticket.id} --wait")
    if ticket.state != "completed":
        raise typer.Exit(code=1)


def _collect_ticket(client: RuntimeClient, ticket_id: str, *, wait: bool) -> Ticket:
    ticket = client.get_result(ticket_id)
    if not wait or ticket.state != "open":
        return ticket
    deadline = time.monotonic() + _RESULT_WAIT_SECONDS
    while time.monotonic() < deadline and ticket.state == "open":
        time.sleep(_RESULT_POLL_SECONDS)
        ticket = client.get_result(ticket_id)
    return ticket


def _print_ticket(ticket: Ticket) -> None:
    typer.echo(f"ticket {ticket.id} {ticket.state}")
    if ticket.state == "completed":
        typer.echo(json.dumps(ticket.content, indent=2))
        return
    error = getattr(ticket, "error", None)
    if error is not None:
        typer.echo(f"{error.code}: {sanitize_field(error.message, limit=500)}")


@app.command("trace")
def trace_cmd(
    trace_id: Annotated[str, typer.Argument(help="Trace UUID.")],
    url: Annotated[Optional[str], typer.Option("--url")] = None,
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Team file. Overrides saved state and discovery."),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Print the timeline for one causal operation.

    Pass a `trace_id` from `ask` or a Message. The operator sees every
    event on that trace.

    Examples:
        ```bash
        agentconnect trace TRACE_ID
        ```
    """
    try:
        with _client(url, file=file) as client:
            result = client.get_trace(trace_id)
    except TeamError as exc:
        _handle_team_error(exc, as_json=as_json)
    if as_json:
        emit_json(result)
        return
    printer = ActivityPrinter(
        team="",
        origin=client.origin,
        verbose=True,
        color=use_color(stream=sys.stdout),
    )
    typer.echo(f"trace {result['trace_id']}")
    for event in result.events:
        for line in printer.lines_for_event(event.to_public_dict()):
            typer.echo(line, color=printer.color)


@app.command("watch")
def watch(
    agent: Annotated[
        Optional[str],
        typer.Option(
            "--agent", help="Show events where this Agent is sender or recipient."
        ),
    ] = None,
    verbose: Annotated[
        bool, typer.Option("--verbose", help="Print every Trace event type.")
    ] = False,
    url: Annotated[Optional[str], typer.Option("--url")] = None,
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Team file. Overrides saved state and discovery."),
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print JSON Lines with complete ids.")
    ] = False,
) -> None:
    """Print new Trace events until interrupted.

    Ctrl+C stops observation only. `--agent` filters either endpoint
    locally. `--json` writes one event per line and does not coalesce.

    Examples:
        ```bash
        agentconnect watch
        agentconnect watch --agent writer
        agentconnect watch --json
        ```
    """
    enable_windows_vt()
    try:
        with _client(url, file=file) as client:
            snapshot = client.status()
            printer = ActivityPrinter(
                team=snapshot.team_name,
                origin=client.origin,
                verbose=verbose,
                json_lines=as_json,
                agent=agent,
                color=use_color(stream=sys.stdout),
            )
            if not as_json:
                typer.echo(
                    printer.format_header([m.model_dump() for m in snapshot.members]),
                    color=printer.color,
                )
            _watch_events(client, printer)
    except KeyboardInterrupt:
        raise typer.Exit(code=0)
    except TeamError as exc:
        fail_error(exc, as_json=as_json)


def _watch_events(client: RuntimeClient, printer: ActivityPrinter) -> None:
    # Keep Ctrl+C responsive even during an idle socket read on Windows.
    inbox: queue.Queue[dict[str, Any] | Exception | None] = queue.Queue(maxsize=256)

    def reader() -> None:
        try:
            for item in client.watch(
                on_ready=lambda: progress(
                    "Watching new activity. Ctrl+C stops watching and leaves the Team running."
                )
            ):
                data = item.get("data")
                if isinstance(data, dict):
                    inbox.put(data)
        except Exception as exc:
            inbox.put(exc)
        else:
            inbox.put(None)

    threading.Thread(target=reader, name="agentconnect-watch", daemon=True).start()
    while True:
        try:
            event = inbox.get(timeout=0.5)
        except queue.Empty:
            lines = printer.flush_burst()
        else:
            if isinstance(event, TeamError):
                raise event
            if isinstance(event, Exception) or event is None:
                raise TeamError(
                    "unavailable",
                    "Activity stream closed. Check agentconnect status and restart watch.",
                )
            lines = printer.lines_for_event(event)
        for line in lines:
            typer.echo(line, color=printer.color)


@app.command("doctor")
def doctor(
    url: Annotated[Optional[str], typer.Option("--url")] = None,
    file: Annotated[
        Optional[Path],
        typer.Option("--file", help="Team file. Overrides saved state and discovery."),
    ] = None,
) -> None:
    """Check the Team file, selected origin, and Runtime access.

    Does not start or stop the Team. `--url` overrides `--file`, saved
    state, and discovery.

    Examples:
        ```bash
        agentconnect doctor
        ```
    """
    doctor_cmds.doctor(url=url, file=file)


def main() -> None:
    """Entry point for the ``agentconnect`` console script."""
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
