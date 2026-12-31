"""Start a Team and talk to it as the operator.

Use `up --wait` to start in the background and return when hosted agents
are online. After edits, `up --wait --replace` restarts the selected Team
and discards in-memory state. `up --detach` returns before readiness.

Run `up` for foreground activity. Ctrl+C stops the Team. For a running
Team, `watch --agent NAME` follows one agent until Ctrl+C without stopping
the Team. Only use `up --preview` on a trusted local terminal. Message
excerpts can expose sensitive text.

Origin selection is `--url`, then `--file`, then saved `up` state, then a
discovered Team file, then loopback port 9000. A missing or invalid `--file`
fails. Revoking a join token drops Sessions created from it; it does not
stop an OS process. Run `--help` on a command for complete options.

| Command | Outcome |
| --- | --- |
| `agentconnect init` | Writes `agentconnect.toml`, `agents/assistant.py`, and `tools/shared.py`. |
| `agentconnect up` | Starts the Runtime and hosted Agents. |
| `agentconnect down` | Stops the process this CLI started for that Team file. |
| `agentconnect status` | Members, online state, Mailbox depths, and open Tickets. |
| `agentconnect token issue` | Prints a join token secret, then `expires_at`. |
| `agentconnect token revoke -- TOKEN` | Revokes the token and drops Sessions created from it. |
| `agentconnect find QUERY` | Ranked Directory matches. |
| `agentconnect ask ADDRESS QUESTION` | Sends reply-expected work and waits. The wait can end with an open Ticket. |
| `agentconnect result TICKET_ID` | Reads a Ticket this operator already requested. `--wait` polls with a finite budget. |
| `agentconnect trace TRACE_ID` | Timeline for one causal operation. |
| `agentconnect watch` | Compact live activity until interrupted. `--json` writes one event per line. |
| `agentconnect doctor` | Checks the Team file, selected origin, and Runtime access. |
| `agentconnect version` | Prints the installed package version. |
"""
