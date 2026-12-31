# AgentConnect CLI

Start a local Team and send it a request from one terminal. The CLI
uses the shared local `operator` identity.

```bash
agentconnect init
agentconnect up --wait
agentconnect ask assistant "What can you do?"
```

`up --wait` returns when the Runtime is responding and the configured
agents are online. The background Team keeps running. A successful
start does not test model credentials.

After changing the Team file or an agent, reload the project from
the same terminal with `agentconnect up --wait --replace`. Replacement
restarts the whole Team and loses in-memory state. It refuses visible
pending work. New work can still arrive between the check and shutdown.

For live activity in the foreground, run `agentconnect up` instead of
`up --wait`. Send work from another terminal or a desktop MCP client.
Ctrl+C stops the foreground Team. On a running Team, `agentconnect watch`
shows new activity until Ctrl+C, which only stops watching.

```bash
agentconnect status
agentconnect find "someone who can draft a summary"
agentconnect watch --agent assistant
```

If `ask` returns an open Ticket, use `agentconnect result TICKET_ID --wait`
with the printed ID. Use `agentconnect trace TRACE_ID` for one recorded
timeline. Stop the background Team with `agentconnect down`.

## Commands

- `init` - write `agentconnect.toml`, `agents/assistant.py`, and `tools/shared.py`
- `up` / `down` - start or stop the Team and hosted Agents
- `status` - members, kind, online state, Agent mailbox depths, open tickets
- `token issue` / `token revoke` - join credentials
- `find` - Directory search
- `ask` - send reply-expected work and wait; the wait can end with an open Ticket
- `result` - read an existing Ticket; `--wait` polls with a finite budget and does not resend
- `trace` - print the timeline for one causal operation
- `watch` - compact live activity; `--agent NAME` filters either endpoint; `--json` writes JSON Lines
- `doctor` - Team file, selected origin, and Runtime access
- `version` - package version

`up --detach` starts in the background without waiting for readiness.
Ordinary `up` never replaces a live process. `down` and `up --replace`
stop only the process this CLI can identify as its own for the selected
Team file.

`--url` points a client command at a Runtime that is already serving. `--file`
selects a Team file. Precedence is `--url`, then `--file`, then saved
state, then the nearest discovered Team file, then
`http://127.0.0.1:9000`. A missing or invalid `--file` fails; it does
not fall back to another Team.

`up --preview` is foreground-only trusted local diagnostics. It prints
a short sanitized excerpt under matching events for this launch's hosted
members and the operator. It refuses pipes, detach, JSON, remote hosts,
and shared stores. Use it only with trusted participants on a local
in-memory Team with join authentication. Filtering can miss secrets.
Terminal history and recording software may retain text. Trace events
contain no message bodies.

## Automation

Add `--json` to `up --wait`, `down`, `status`, `find`, `ask`, `result`,
`trace` or `token issue` for a JSON document on stdout. Runtime failures
return a nonzero exit code with a JSON error. A successful `ask` reports
the submission outcome. Check `ticket.state` for completion.

`result` exits zero only for a completed Ticket. Its 35-second local
wait can end with an open Ticket. Read it again with the same ID.

`watch --json` writes one event per line. Wait for the subscription
notice on stderr before sending work. The live feed is best effort and
has no replay. For a human view with lease and Ticket details, use
`watch --verbose`. Set `NO_COLOR` to disable terminal colors.

## Team files

Discovery walks toward the filesystem root and stops at the first Team
file. In that directory, `agentconnect.toml` beats
`[tool.agentconnect]` in `pyproject.toml`. Files are never merged. Relative `module:Name` imports resolve from
the selected file's directory.

`init` refuses when a Team file already exists. Use `--force` to replace
the starter files. Independently deployed Agents are not listed in the
file; they join with a token:

```bash
agentconnect token issue --name researcher
```

Then, in another process:

```python
await Researcher(name="researcher").join(
    "http://127.0.0.1:9000",
    join_token=issued_token,
)
```

## Hosted Agents

`agents` maps canonical Agent names to hosted entries. `up` constructs
each `entrypoint`: a `BaseAgent` subclass or a synchronous factory
`create(name, **kwargs) -> BaseAgent`. The starter uses the factory:

```toml
[agents.assistant]
entrypoint = "agents.assistant:create_assistant"
```

Optional `kwargs` belong to that class or factory. Do not put `name`
there. The Team file is not a generic constructor language.

`up` and `Team.serve` bind loopback only. To serve an authenticated Team
behind your own HTTP server, build the ASGI app with
`create_runtime_app(team)` from `agentconnect.team.http`.

## Extra MCP tools

`tools = ["tools.shared:ping"]` publishes extra callables on Team MCP.
Joining does not attach those extras to a model's tool list.
`team_tools()` and the prebuilt helper attach the six coordination
tools. Connecting a harness is a separate step: add the Team MCP URL
there, or call extras from Agent code yourself.
