"""HTTP client for CLI commands talking to a running Team.

Loopback Runtime HTTP with no Authorization header runs as ``operator``.
The CLI relies on that, so a person has the same verbs as an Agent.

    from agentconnect.cli.client import RuntimeClient

    client = RuntimeClient("http://127.0.0.1:9000")
    snapshot = client.status()
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator, Optional, TypeVar
from types import TracebackType
from typing_extensions import TypedDict, Unpack

from agentconnect.core.base import JsonObject, JsonValue, parse_schema
from agentconnect.core.directory import FindResult
from agentconnect.core.primitives import CollectMode
from agentconnect.core.operations import (
    StatusResult,
    TraceResult,
    JoinTokenIssued,
    SendResult,
    parse_send_result,
)
from agentconnect.core.ticket import Ticket, parse_ticket
from uuid import uuid4

import httpx

from agentconnect.team.errors import TeamError

_Parsed = TypeVar("_Parsed")


class _RequestOptions(TypedDict, total=False):
    json: object
    timeout: float | None
    headers: dict[str, str]


def _parse(parser: Callable[[object], _Parsed], data: object) -> _Parsed:
    try:
        return parser(data)
    except ValueError as exc:
        raise TeamError("internal", "Runtime returned an invalid result") from exc


HTTP_PREFIX = "/agentconnect/v1"
DEFAULT_TIMEOUT = 35.0


class RuntimeClient:
    """Synchronous HTTP Client for operator CLI commands."""

    def __init__(self, origin: str, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        """Talk to the Runtime at ``origin``, for example ``http://127.0.0.1:9000``.

        ``timeout`` is the HTTP wait budget for ordinary calls. Work
        deadlines on ``ask`` are separate; streaming ``watch`` waits
        until the stream ends.
        """
        self.origin = origin.rstrip("/")
        self._client = httpx.Client(
            base_url=self.origin,
            timeout=timeout,
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._client.close()

    def __enter__(self) -> "RuntimeClient":
        """Return this client for use as a context manager."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Close on context exit."""
        self.close()

    def status(self) -> StatusResult:
        """GET /status as the loopback operator."""
        return _parse(
            lambda data: parse_schema(StatusResult, data), self._get("/status")
        )

    def find(
        self,
        query: str,
        *,
        limit: Optional[int] = None,
    ) -> FindResult:
        """POST /directory/find."""
        body: JsonObject = {"query": query}
        if limit is not None:
            body["limit"] = limit
        return _parse(
            lambda data: parse_schema(FindResult, data),
            self._post("/directory/find", body),
        )

    def ask(
        self,
        recipient: str,
        content: JsonValue,
        *,
        deadline_seconds: Optional[float] = None,
        collect: CollectMode = "wait",
    ) -> SendResult:
        """POST /messages as a reply-expected request."""
        body: JsonObject = {
            "id": str(uuid4()),
            "recipient": recipient,
            "kind": "request",
            "content": content,
            "collect": collect,
        }
        timeout = float(self._client.timeout.read or DEFAULT_TIMEOUT)
        if deadline_seconds is not None:
            deadline = datetime.now(timezone.utc) + timedelta(seconds=deadline_seconds)
            body["deadline"] = deadline.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            timeout = max(timeout, deadline_seconds + 10.0)
        else:
            timeout = max(timeout, DEFAULT_TIMEOUT)
        return _parse(parse_send_result, self._post("/messages", body, timeout=timeout))

    def get_result(self, ticket_id: str) -> Ticket:
        """GET /tickets/{ticket_id} as the loopback operator."""
        return _parse(parse_ticket, self._get(f"/tickets/{ticket_id}"))

    def get_trace(self, trace_id: str) -> TraceResult:
        """GET /traces/{trace_id}."""
        return _parse(
            lambda data: parse_schema(TraceResult, data),
            self._get(f"/traces/{trace_id}"),
        )

    def issue_token(
        self,
        *,
        name: Optional[str] = None,
        agent_did: Optional[str] = None,
        ttl_seconds: Optional[float] = None,
        single_use: bool = False,
    ) -> JoinTokenIssued:
        """POST /tokens."""
        body: JsonObject = {"single_use": single_use}
        if name is not None:
            body["name"] = name
        if agent_did is not None:
            body["agent_did"] = agent_did
        if ttl_seconds is not None:
            body["ttl_seconds"] = ttl_seconds
        return _parse(
            lambda data: parse_schema(JoinTokenIssued, data),
            self._post("/tokens", body),
        )

    def revoke_token(self, token: str) -> None:
        """POST /tokens/revoke."""
        response = self._request("POST", "/tokens/revoke", json={"token": token})
        if response.status_code == 204:
            return
        self._raise(response)

    def watch(
        self, *, on_ready: Callable[[], None] | None = None
    ) -> Iterator[JsonObject]:
        """Yield Trace events from GET /traces/events."""
        try:
            stream = self._client.stream(
                "GET",
                HTTP_PREFIX + "/traces/events",
                headers={"Accept": "text/event-stream"},
                timeout=None,
            )
        except httpx.HTTPError as exc:
            raise TeamError(
                "unavailable", f"Runtime is unreachable at {self.origin}"
            ) from exc
        try:
            with stream as response:
                if response.status_code != 200:
                    response.read()
                    self._raise(response)
                if on_ready is not None:
                    on_ready()
                current_event = "message"
                data_lines: list[str] = []
                for line in response.iter_lines():
                    if line is None:
                        continue
                    if line.startswith(":"):
                        continue
                    if line.startswith("event:"):
                        current_event = line[6:].strip() or "message"
                        continue
                    if line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
                        continue
                    if line == "":
                        if data_lines:
                            payload = "\n".join(data_lines)
                            try:
                                parsed = json.loads(payload)
                            except json.JSONDecodeError:
                                parsed = {"raw": payload}
                            yield {"type": current_event, "data": parsed}
                        current_event = "message"
                        data_lines = []
        except httpx.HTTPError as exc:
            raise TeamError(
                "unavailable", f"Runtime is unreachable at {self.origin}"
            ) from exc

    def _request(
        self, method: str, path: str, **kwargs: Unpack[_RequestOptions]
    ) -> httpx.Response:
        try:
            return self._client.request(method, HTTP_PREFIX + path, **kwargs)
        except httpx.HTTPError as exc:
            raise TeamError(
                "unavailable", f"Runtime is unreachable at {self.origin}"
            ) from exc

    def _get(self, path: str) -> JsonObject:
        return self._result(self._request("GET", path))

    def _post(
        self, path: str, body: JsonObject, *, timeout: Optional[float] = None
    ) -> JsonObject:
        kwargs: _RequestOptions = {"json": body}
        if timeout is not None:
            kwargs["timeout"] = timeout
        return self._result(self._request("POST", path, **kwargs))

    def _result(self, response: httpx.Response) -> JsonObject:
        if response.status_code in {200, 204}:
            if response.status_code == 204 or not response.content:
                return {}
            data: JsonValue = response.json()
            if isinstance(data, dict):
                return data
            raise TeamError("internal", "Runtime returned a non-object body")
        self._raise(response)
        raise AssertionError("unreachable")

    def _raise(self, response: httpx.Response) -> None:
        try:
            payload = response.json()
        except Exception:
            payload = {}
        if isinstance(payload, dict) and isinstance(payload.get("code"), str):
            raise TeamError(
                payload["code"],
                str(payload.get("message") or response.reason_phrase),
                details=(
                    payload.get("details")
                    if isinstance(payload.get("details"), dict)
                    else None
                ),
                retryable=(
                    payload.get("retryable")
                    if isinstance(payload.get("retryable"), bool)
                    else None
                ),
            )
        raise TeamError(
            "unavailable",
            f"Runtime HTTP {response.status_code} from {self.origin}",
        )
