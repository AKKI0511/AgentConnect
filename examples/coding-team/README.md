# Coding Team (Codex + Cursor + Claude Code)

Runnable companion project for the [Coding Team walkthrough](https://docs.agentconnect.dev/examples/coding-team).

Use one desktop chat to ask Codex, Cursor and Claude to work together in your project. Your desktop chat applies their proposals and runs the tests.

## Layout

| Path | Role |
| --- | --- |
| `agentconnect.toml` | Local Team Runtime (`127.0.0.1:9000`, `require_join_auth = true`, in-memory store) and hosted member entrypoints with `max_in_flight = 4` |
| `agents/codex.py` | Plans changes and consults peers through a shared Codex client |
| `agents/cursor.py` | Inspects the workspace and proposes edits through a local Cursor bridge |
| `agents/claude.py` | Reviews changes and designs tests in a resumable Claude session |

The hosted agents have read-only workspace tools. To run fewer agents, remove their entries from `agentconnect.toml` and adjust the requests below. Each file is an independent `BaseAgent` subclass.

## Prerequisites

- **Python 3.11+** and [`uv`](https://docs.astral.sh/uv/getting-started/installation/)
- **OpenAI Codex (`codex`):** `OPENAI_API_KEY` in your shell (uses `cli_auth_credentials_store="ephemeral"` so `~/.codex/auth.json` stays untouched), or an existing local Codex CLI sign-in
- **Cursor (`cursor`):** `CURSOR_API_KEY` in your shell (optional `CURSOR_MODEL`, defaults to `composer-2.5`)
- **Claude Code (`claude`):** `ANTHROPIC_API_KEY` in your shell (or Bedrock, Vertex, or Foundry per [Anthropic's Agent SDK authentication guide](https://code.claude.com/docs/en/agent-sdk/quickstart))

## 1. Install and start the Team

```bash
cd examples/coding-team
uv sync
uv run agentconnect up --detach
uv run agentconnect status
```

Wait until `codex@coding-team`, `cursor@coding-team`, and `claude@coding-team` all report `online`. In a second terminal, stream live Runtime events (restart `watch` whenever you restart the Team):

```bash
uv run agentconnect watch
```

## 2. Verify peer collaboration from the CLI

```bash
uv run agentconnect ask codex "Use find to locate a teammate who proposes implementations, then ask them to review agents/codex.py and suggest two improvements. Summarize their reply with their address and ticket_id." --deadline 180
```

Watch the second terminal confirm `codex@coding-team -> cursor@coding-team` sender attribution.

> **If `agentconnect ask` prints `ticket <id> open`, do not resend.** The CLI waits up to 25 seconds by default while work continues until `--deadline`. Collect the finished Ticket over loopback:
>
> ```bash
> curl http://127.0.0.1:9000/agentconnect/v1/tickets/<ticket-id>
> ```
>
> On Windows PowerShell: `Invoke-RestMethod http://127.0.0.1:9000/agentconnect/v1/tickets/<ticket-id>`.

## 3. Connect one desktop client (single writer)

Pick **one** desktop client and add the `team` MCP server inside `examples/coding-team/`, then open this folder in that app. Using the same `team` server name keeps every hosted worker bound to one authenticated member connection instead of duplicating operator tools.

- **Cursor (`.cursor/mcp.json`):** `{"mcpServers": {"team": {"url": "http://127.0.0.1:9000/mcp"}}}`
- **Claude Code (`.mcp.json`):** `{"mcpServers": {"team": {"type": "http", "url": "http://127.0.0.1:9000/mcp"}}}` (approve the server when prompted)
- **Codex (`.codex/config.toml`):** `[mcp_servers.team]` followed by `url = "http://127.0.0.1:9000/mcp"` (trust the project and reload)

Give the Team any task in your desktop chat, asking `codex` to consult `cursor` and `claude` and reusing their `thread_id` values on follow-ups while your desktop chat applies the agreed edits.

## 4. Optional verification: build and extend a duration converter

To run a self-contained reproducible check end to end, send this prompt in your configured desktop chat:

```text
Use the team MCP tools to build a dependency-free Python duration
converter CLI in work/duration.py with unit tests in
work/test_duration.py.

Contract:
- Accept non-negative integer seconds or case-insensitive d/h/m/s
  tokens, such as 5445 or 1h30m45s.
- Print "<seconds>s (<canonical>)" for valid inputs (for example
  "5445s (1h 30m 45s)" and "0s (0s)").
- Exit non-zero with a clear stderr message on empty, negative,
  unknown-unit, or malformed input.

Workflow:
1. Call find and ask codex (deadline_seconds=180) to coordinate:
   have codex ask cursor for the parsing and formatting logic,
   ask claude for independent unittest boundary tests against the
   contract above, and return the combined plan with each consulted
   teammate's address, ticket_id, and thread_id.
2. If any ask returns state="open", keep the ticket_id and poll
   get_result instead of calling ask again.
3. Write work/duration.py and work/test_duration.py yourself,
   then run these two checks and report their output:
   - python work/duration.py 5445
   - python -m unittest discover -s work -v
```

Confirm both checks pass:

```bash
python work/duration.py 5445
# Expected: 5445s (1h 30m 45s)

python -m unittest discover -s work -v
```

Then send a follow-up in the **same desktop chat** to verify scoped native session continuation:

```text
Continue our existing thread_id with codex (deadline_seconds=180)
to add week support (1w = 7d = 604800s) so 777600 prints
"777600s (1w 2d)".

Have codex follow up with cursor and claude on their existing
thread_ids rather than starting fresh. Then update work/duration.py
and work/test_duration.py, run both checks below, and report output:
- python work/duration.py 777600
- python -m unittest discover -s work -v
```

Confirm the updated CLI and extended test suite pass:

```bash
python work/duration.py 777600
# Expected: 777600s (1w 2d)

python -m unittest discover -s work -v
```

## 5. Clean up

```bash
uv run agentconnect down
```

Remove only the `team` server entry you added from `.cursor/mcp.json`, `.mcp.json`, or `.codex/config.toml` (or delete the file if you created it only for this Team).
