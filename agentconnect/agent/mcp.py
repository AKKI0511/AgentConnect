"""Authenticated Streamable HTTP Team MCP binding for a joined Agent."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import TYPE_CHECKING, NoReturn, Optional, Protocol, runtime_checkable

from agentconnect.agent.errors import SessionError
from agentconnect.transport.agent_http import derive_mcp_url, validate_mcp_url

if TYPE_CHECKING:
    from agentconnect.agent.base import BaseAgent
    from agentconnect.agent.session import Session

__all__ = ["TeamMcp"]

_ENV_VAR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@runtime_checkable
class _McpEndpointTarget(Protocol):
    @property
    def mcp_url(self) -> Optional[str]: ...


def _token_digest(token: str) -> bytes:
    """Return a non-reversible digest used to detect Session token replacement."""
    return hashlib.sha256(token.encode("utf-8")).digest()


def _resolve_session_mcp_url(session: Session) -> str:
    """Resolve the current Streamable HTTP Team MCP URL for a connected Session."""
    target = session._target
    try:
        if isinstance(target, str):
            return derive_mcp_url(target)
        if isinstance(target, _McpEndpointTarget) and (url := target.mcp_url):
            return validate_mcp_url(url)
    except ValueError:
        raise SessionError("unavailable", "Invalid Team MCP endpoint URL") from None
    raise SessionError("unavailable", "Team is not serving an HTTP MCP endpoint")


class TeamMcp:
    """Streamable HTTP MCP endpoint and credentials for a joined Agent.

    Get the binding from [`BaseAgent.team_mcp`][agentconnect.agent.base.BaseAgent.team_mcp].
    The bearer grants the full authority of the Agent's Session, including
    operations outside MCP. Share it only with a trusted harness.

    Get fresh headers each turn. For a subprocess that reads credentials
    at startup, call `team_mcp()` in
    [`BaseAgent.lifespan`][agentconnect.agent.base.BaseAgent.lifespan].
    If you manage the client yourself, rebind it when `current` is false
    or the binding changes. Check the outcome before retrying a call
    the Team may have accepted.

    Examples:
        Inside `BaseAgent.handle`, pass the URL and headers to the harness:

        ```python
        mcp = self.team_mcp()
        server = {"url": mcp.url, "headers": mcp.headers()}
        ```

        If the harness reads a bearer from its environment, use
        [`bearer_env`][agentconnect.agent.mcp.TeamMcp.bearer_env] instead.
    """

    __slots__ = ("_agent", "_session", "_url", "_address", "_token_digest")

    def __init__(
        self,
        *,
        agent: BaseAgent,
        session: Session,
        url: str,
        address: str,
        token_digest: bytes,
    ) -> None:
        self._agent = agent
        self._session = session
        self._url = url
        self._address = address
        self._token_digest = token_digest

    @property
    def url(self) -> str:
        """Canonical Streamable HTTP Team MCP endpoint URL."""
        return self._url

    @property
    def address(self) -> str:
        """Qualified Address of the member Session bound to this endpoint."""
        return self._address

    @property
    def current(self) -> bool:
        """Whether the binding matches the Agent's local Session and endpoint.

        This check makes no request. The Runtime can reject an expired or
        revoked credential before the Agent detects the change.
        """
        try:
            self._resolve_live_token()
        except SessionError:
            return False
        return True

    def headers(self) -> dict[str, str]:
        """Return an `Authorization: Bearer <session_token>` header for this URL.

        Pass the mapping only to the trusted MCP client. Keep it out of
        prompts, logs and files. Request fresh headers after reconnecting.

        Raises:
            SessionError: `unauthorized` for a stale Session, or `unavailable`
                if the endpoint stopped or changed.
        """
        token = self._resolve_live_token()
        return {"Authorization": f"Bearer {token}"}

    def bearer_env(self, name: str) -> dict[str, str]:
        """Return `{name: <session_token>}` for a trusted harness subprocess.

        Pass the mapping to the subprocess at launch. This method leaves
        `os.environ` unchanged. Keep the bearer out of files, command lines,
        prompts and logs.

        Args:
            name: Bearer variable the harness reads, such as `TEAM_MCP_TOKEN`.

        Raises:
            ValueError: The name is not a POSIX identifier or matches
                `AGENTCONNECT_JOIN_TOKEN` in any casing.
            SessionError: `unauthorized` for a stale Session, or `unavailable`
                if the endpoint stopped or changed.
        """
        if not isinstance(name, str) or _ENV_VAR_NAME.fullmatch(name) is None:
            raise ValueError(
                "environment variable name must match ^[A-Za-z_][A-Za-z0-9_]*$"
            )
        if name.upper() == "AGENTCONNECT_JOIN_TOKEN":
            raise ValueError(
                f"{name} is reserved for join invitations, not Session bearers"
            )
        token = self._resolve_live_token()
        return {name: token}

    def _resolve_live_token(self) -> str:
        session = self._agent._session
        if (
            session is None
            or session is not self._session
            or not session.connected
            or not session.session_token
            or session.address != self._address
        ):
            raise SessionError(
                "unauthorized",
                "Team MCP binding is no longer current; call team_mcp() again",
            )
        token = session.session_token
        if not hmac.compare_digest(_token_digest(token), self._token_digest):
            raise SessionError(
                "unauthorized",
                "Team MCP binding is stale after Session replacement; call team_mcp() again",
            )
        current_url = _resolve_session_mcp_url(session)
        if current_url != self._url:
            raise SessionError(
                "unavailable",
                "Team MCP endpoint changed; call team_mcp() again",
            )
        return token

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, TeamMcp):
            return NotImplemented
        return (
            self._agent is other._agent
            and self._session is other._session
            and self._url == other._url
            and self._address == other._address
            and hmac.compare_digest(self._token_digest, other._token_digest)
        )

    def __repr__(self) -> str:
        return (
            f"TeamMcp(url={self._url!r}, address={self._address!r}, "
            f"current={self.current!r})"
        )

    def __getstate__(self) -> NoReturn:
        raise TypeError("TeamMcp bindings cannot be serialized")


def _bind_team_mcp(agent: BaseAgent) -> TeamMcp:
    """Create a `TeamMcp` binding from `agent`'s current live Session."""
    session = agent._session
    if session is None:
        raise SessionError("unauthorized", "Agent has not joined a Team")
    if not session.connected or not session.session_token or not session.address:
        raise SessionError(
            "unauthorized",
            "Agent Session is not currently connected",
        )
    url = _resolve_session_mcp_url(session)
    return TeamMcp(
        agent=agent,
        session=session,
        url=url,
        address=session.address,
        token_digest=_token_digest(session.session_token),
    )
