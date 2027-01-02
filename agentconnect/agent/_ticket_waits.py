"""Local waits behind `get_result(..., wait_seconds=...)`.

One entry per awaited Ticket, shared by every caller waiting on it. Callers
do the reading in their own tasks, so cancelling one removes only its own
interest. Hints say when to read; only the authorized read supplies a result.
"""

from __future__ import annotations

import asyncio
import math
import random
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from numbers import Real

from agentconnect.agent.errors import SessionError
from agentconnect.core.ticket import Ticket

# Distinct Tickets awaited at once; matches the Runtime's interest bound.
MAX_ACTIVE_TICKETS = 1024
# Reads in flight for all waits. Several workers recovering together must not
# fill the Runtime's connection pools.
MAX_CONCURRENT_READS = 4
# Unprompted rereads back off between these, for lost hints and older Runtimes.
FIRST_RECHECK_SECONDS = 5.0
MAX_RECHECK_SECONDS = 60.0
_CUTOFF_SLACK_SECONDS = 0.05


def wait_budget(value: object) -> float:
    """Return ``value`` as seconds, or fail with `invalid_request`."""
    if isinstance(value, Real) and not isinstance(value, bool):
        try:
            seconds = float(value)
        except OverflowError:
            seconds = math.inf
        if 0 <= seconds < math.inf:
            return seconds
    raise SessionError(
        "invalid_request",
        "wait_seconds must be a finite number of seconds, zero or greater",
    )


def _not_connected() -> SessionError:
    return SessionError("unauthorized", "Agent is not connected to a Team")


def _jittered(seconds: float) -> float:
    return seconds * random.uniform(0.5, 1.0)


def _seconds_until(timestamp: str) -> float:
    try:
        instant = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        return (instant - datetime.now(timezone.utc)).total_seconds()
    except (ValueError, TypeError):
        return math.inf


class _Watch:
    """State shared by the callers waiting on one Ticket."""

    def __init__(self) -> None:
        self.callers = 0
        self.lock = asyncio.Lock()
        self.dirty = asyncio.Event()
        self.snapshot: Ticket | None = None
        self.revision = 0
        self.due = 0.0  # loop time of the next unprompted read
        self.recheck = FIRST_RECHECK_SECONDS

    def result(self, ticket: Ticket) -> Ticket:
        # Content is mutable JSON, so callers never share one object.
        return ticket.model_copy(deep=True) if self.callers > 1 else ticket

    def next_check(self, ticket: Ticket) -> float:
        delay = _jittered(self.recheck)
        self.recheck = min(self.recheck * 2, MAX_RECHECK_SECONDS)
        if ticket.state == "open":
            # Read just after the work cutoff. Only the Runtime expires work.
            cutoff = _seconds_until(ticket.deadline) + _CUTOFF_SLACK_SECONDS
            if _CUTOFF_SLACK_SECONDS < cutoff < delay:
                return cutoff
        return delay


class TicketWaits:
    """The waits of one Session."""

    def __init__(self) -> None:
        self._watches: dict[str, _Watch] = {}
        self._room = asyncio.Semaphore(MAX_ACTIVE_TICKETS)
        self._reads = asyncio.Semaphore(MAX_CONCURRENT_READS)
        self._scopes: set[asyncio.Timeout] = set()
        self._closed = False

    def hint(self, ticket_id: str) -> None:
        """Reread one Ticket if somebody is waiting for it."""
        watch = self._watches.get(ticket_id)
        if watch is not None:
            watch.dirty.set()

    def recheck(self) -> None:
        """Reread every awaited Ticket, after hints may have been missed."""
        for watch in self._watches.values():
            watch.dirty.set()

    def close(self) -> None:
        """Wake every waiting caller with `unauthorized`."""
        self._closed = True
        now = asyncio.get_running_loop().time()
        for scope in list(self._scopes):
            if not scope.expired():
                scope.reschedule(now)

    async def wait(
        self,
        ticket_id: str,
        seconds: float,
        read: Callable[[], Awaitable[Ticket]],
    ) -> Ticket:
        """Return the Ticket once terminal, or the last open one after ``seconds``."""
        if self._closed:
            raise _not_connected()
        watch: _Watch | None = None
        arrived = 0
        budget = asyncio.timeout(seconds)
        try:
            async with budget:
                self._scopes.add(budget)
                watch = await self._enter(ticket_id)
                # Share an in-progress read, never a previous caller's stale answer.
                arrived = watch.revision
                while not self._closed:
                    async with watch.lock:
                        if watch.revision == arrived or (
                            watch.snapshot is not None
                            and watch.snapshot.state == "open"
                            and (
                                watch.dirty.is_set()
                                or asyncio.get_running_loop().time() >= watch.due
                            )
                        ):
                            await self._refresh(watch, read)
                        seen = watch.snapshot
                    if seen is not None and seen.state != "open":
                        return watch.result(seen)
                    wake_at = watch.due
                    try:
                        async with asyncio.timeout_at(wake_at):
                            await watch.dirty.wait()
                    except TimeoutError:
                        # Timers may fire a clock tick early. Mark it due,
                        # unless another caller has rescheduled meanwhile.
                        if watch.due == wake_at:
                            watch.due = 0.0
                raise _not_connected()
        except TimeoutError:
            if not budget.expired():
                raise
            if self._closed:
                raise _not_connected() from None
            if (
                watch is not None
                and watch.revision > arrived
                and watch.snapshot is not None
            ):
                return watch.result(watch.snapshot)
            raise SessionError(
                "unavailable",
                "Reading the Ticket timed out before the Runtime answered",
                retryable=True,
            ) from None
        finally:
            self._scopes.discard(budget)
            if watch is not None:
                self._leave(ticket_id, watch)

    async def _enter(self, ticket_id: str) -> _Watch:
        watch = self._watches.get(ticket_id)
        if watch is None:
            await self._room.acquire()
            watch = self._watches.get(ticket_id)
            if watch is None:
                watch = self._watches[ticket_id] = _Watch()
            else:
                self._room.release()
        watch.callers += 1
        return watch

    def _leave(self, ticket_id: str, watch: _Watch) -> None:
        watch.callers -= 1
        if not watch.callers:
            del self._watches[ticket_id]
            self._room.release()

    async def _refresh(
        self,
        watch: _Watch,
        read: Callable[[], Awaitable[Ticket]],
    ) -> None:
        """One authorized read for all current waiters."""
        try:
            async with self._reads:
                # Cleared as the read starts, so a hint that arrived while it
                # was queued does not cost a second one.
                watch.dirty.clear()
                ticket = await read()
        except BaseException:
            watch.dirty.set()  # this caller stopped; another takes the read over
            raise
        watch.snapshot = ticket
        watch.revision += 1
        watch.due = asyncio.get_running_loop().time() + watch.next_check(ticket)
        if ticket.state != "open":
            watch.dirty.set()  # wake callers sleeping on an older schedule
