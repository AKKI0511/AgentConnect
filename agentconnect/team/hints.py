"""Process-local Session hints: pending events and interest in open Tickets.

Everything here is bounded and disposable. A lost hint costs latency only,
because the authorized Ticket read stays authoritative.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict

from agentconnect.core.base import JsonObject

# One Membership holds at most 1,000 open Tickets by default.
MAX_PENDING_EVENTS = 1024
MAX_SESSION_INTEREST = 1024
# Longer than the SDK's slowest recheck, so a live wait stays registered.
INTEREST_TTL_SECONDS = 180.0


class EventStream:
    """Pending hints for one open Session event stream, coalesced by key."""

    def __init__(self) -> None:
        self._pending: OrderedDict[str, JsonObject] = OrderedDict()
        self._ready = asyncio.Event()
        self._closed = False

    def put(self, key: str, event: JsonObject) -> None:
        """Queue ``event`` unless one with the same ``key`` is already pending."""
        if self._closed:
            return
        if key not in self._pending:
            if len(self._pending) >= MAX_PENDING_EVENTS:
                # The reader is not keeping up. Ending the stream makes it
                # reopen and reread, which recovers whatever was dropped.
                self.close()
                return
            self._pending[key] = event
        self._ready.set()

    def close(self) -> None:
        """End the stream and drop what was pending."""
        self._closed = True
        self._pending.clear()
        self._ready.set()

    async def get(self) -> JsonObject | None:
        """Return the oldest pending event, or None once the stream has closed."""
        while not self._pending and not self._closed:
            self._ready.clear()
            await self._ready.wait()
        if self._closed:
            return None
        return self._pending.popitem(last=False)[1]


class TicketInterest:
    """Sessions that recently read a Ticket as open, bounded per Session."""

    def __init__(self) -> None:
        self._tickets: dict[str, set[str]] = {}
        self._sessions: dict[str, OrderedDict[str, float]] = {}

    def add(self, token: str, ticket_id: str, now: float) -> None:
        """Remember or refresh one Session's interest, dropping its oldest first."""
        mine = self._sessions.setdefault(token, OrderedDict())
        mine[ticket_id] = now + INTEREST_TTL_SECONDS
        mine.move_to_end(ticket_id)
        self._tickets.setdefault(ticket_id, set()).add(token)
        while mine:
            oldest, expires = next(iter(mine.items()))
            if len(mine) <= MAX_SESSION_INTEREST and expires > now:
                return
            self._discard(token, oldest)

    def take(self, ticket_id: str, now: float) -> list[str]:
        """Remove a Ticket and return the Sessions still interested in it."""
        live: list[str] = []
        for token in self._tickets.pop(ticket_id, ()):
            mine = self._sessions[token]
            if mine.pop(ticket_id) > now:
                live.append(token)
            if not mine:
                del self._sessions[token]
        return live

    def drop_session(self, token: str) -> None:
        """Forget everything one Session asked about."""
        for ticket_id in list(self._sessions.get(token, ())):
            self._discard(token, ticket_id)

    def expire(self, now: float) -> None:
        """Drop interest that was not refreshed in time."""
        for token, mine in list(self._sessions.items()):
            while mine and next(iter(mine.values())) <= now:
                self._discard(token, next(iter(mine)))

    def clear(self) -> None:
        self._tickets.clear()
        self._sessions.clear()

    def _discard(self, token: str, ticket_id: str) -> None:
        mine = self._sessions[token]
        del mine[ticket_id]
        if not mine:
            del self._sessions[token]
        tokens = self._tickets[ticket_id]
        tokens.discard(token)
        if not tokens:
            del self._tickets[ticket_id]
