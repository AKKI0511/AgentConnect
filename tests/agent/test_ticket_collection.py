"""`get_result(..., wait_seconds=...)`: hints, recovery, rights and cleanup."""

from __future__ import annotations

import asyncio
import math

import pytest
import pytest_asyncio
from tests.support.runtime import start_team
from tests.support.stores import open_store

from agentconnect.agent import BaseAgent, Context, SessionError
from agentconnect.agent import _ticket_waits as waits_mod
from agentconnect.core.message import MailboxMessage
from agentconnect.team import hints as hints_mod

pytestmark = pytest.mark.asyncio


class Holder(BaseAgent):
    """Defers every request so the test decides when and how it finishes."""

    def __init__(self, name: str = "holder") -> None:
        super().__init__(name, max_in_flight=20)
        self.held: asyncio.Queue = asyncio.Queue()

    async def handle(self, message: MailboxMessage, ctx: Context) -> None:
        self.held.put_nowait(ctx.defer())


@pytest.fixture
def no_fallback(monkeypatch):
    """Only hints and stream rechecks can finish a wait promptly."""
    monkeypatch.setattr(waits_mod, "FIRST_RECHECK_SECONDS", 60.0)


@pytest_asyncio.fixture(
    loop_scope="function",
    params=[
        "embedded-memory",
        "http-memory",
        pytest.param("embedded-redis", marks=pytest.mark.redis),
        pytest.param("http-redis", marks=pytest.mark.redis),
    ],
)
async def world(request):
    """A Team, its join target, a worker, and a factory for connected agents."""
    transport, store_kind = request.param.split("-")
    team = await start_team(await open_store(store_kind), lease_ttl_seconds=10.0)
    target = await team.serve() if transport == "http" else team
    agents: list[BaseAgent] = []

    async def connect(agent: BaseAgent) -> BaseAgent:
        await agent.join(target)
        agents.append(agent)
        return agent

    holder = await connect(Holder())
    try:
        yield team, connect, holder
    finally:
        for agent in agents:
            await agent.leave()
        await team.stop()


async def _until(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


def _idle(team, agent: BaseAgent) -> bool:
    session = agent._session
    return (session is None or not session._ticket_waits._watches) and not (
        team._ticket_interest._tickets
    )


async def test_hint_finishes_the_wait_and_rights_stay_with_the_requester(
    world, no_fallback
):
    team, connect, holder = world
    caller = await connect(BaseAgent("caller"))
    sibling = await connect(BaseAgent("caller", identity=caller.identity))
    outsider = await connect(BaseAgent("outsider"))
    hinted: list[str] = []
    send = team._hint_ticket
    team._hint_ticket = lambda token, ticket_id: (
        hinted.append(token),
        send(token, ticket_id),
    )

    pending = await caller.ask("holder", "work", collect="ticket")
    handle = await holder.held.get()
    await caller.leave()
    # Another worker of the same Membership collects; the sender is gone.
    waiting = asyncio.create_task(sibling.get_result(pending.id, wait_seconds=30))
    await _until(lambda: team._ticket_interest._tickets)
    with pytest.raises(SessionError) as denied:
        await outsider.get_result(pending.id, wait_seconds=30)
    assert denied.value.code == "not_found"

    await handle.reply("done")
    ticket = await asyncio.wait_for(waiting, 5)
    assert (ticket.state, ticket.content) == ("completed", "done")
    assert hinted == [sibling._session.session_token]
    assert _idle(team, sibling) and _idle(team, outsider)


async def test_every_terminal_state_ends_the_wait(world, no_fallback):
    team, connect, holder = world
    caller = await connect(BaseAgent("caller"))
    finish = {
        "completed": lambda handle: handle.reply("ok"),
        "declined": lambda handle: handle.decline(),
        "failed": lambda handle: handle.fail("broke"),
    }
    for state, act in finish.items():
        pending = await caller.ask("holder", state, collect="ticket")
        handle = await holder.held.get()
        waiting = asyncio.create_task(caller.get_result(pending.id, wait_seconds=30))
        await _until(lambda: pending.id in team._ticket_interest._tickets)
        await act(handle)
        assert (await asyncio.wait_for(waiting, 5)).state == state

    pending = await caller.ask("holder", "slow", collect="ticket", deadline_seconds=1)
    ticket = await asyncio.wait_for(caller.get_result(pending.id, wait_seconds=30), 10)
    assert ticket.state == "expired"
    # The Runtime commits expiry before it notifies, so cleanup can trail.
    await _until(lambda: _idle(team, caller))


@pytest.mark.parametrize("world", ["embedded-memory", "http-memory"], indirect=True)
async def test_budgets_are_local_independent_and_cancellable(world):
    team, connect, holder = world
    caller = await connect(BaseAgent("caller"))
    pending = await caller.ask("holder", "work", collect="ticket")
    handle = await holder.held.get()

    assert (await caller.get_result(pending.id)).state == "open"
    for bad in (True, -1, math.nan, math.inf, "5"):
        with pytest.raises(SessionError) as invalid:
            await caller.get_result(pending.id, wait_seconds=bad)
        assert invalid.value.code == "invalid_request"

    long = asyncio.create_task(caller.get_result(pending.id, wait_seconds=30))
    cancelled = asyncio.create_task(caller.get_result(pending.id, wait_seconds=30))
    short = await caller.get_result(pending.id, wait_seconds=0.3)
    assert (short.state, short.deadline) == ("open", pending.deadline)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled

    await handle.reply({"n": 1})
    assert (await asyncio.wait_for(long, 5)).content == {"n": 1}
    await _until(lambda: _idle(team, caller))


async def test_lost_hints_and_replaced_sessions_are_recovered(world, monkeypatch):
    team, connect, holder = world
    monkeypatch.setattr(waits_mod, "FIRST_RECHECK_SECONDS", 0.2)
    monkeypatch.setattr(team, "_hint_ticket", lambda token, ticket_id: None)
    caller = await connect(BaseAgent("caller"))
    pending = await caller.ask("holder", "work", collect="ticket")
    handle = await holder.held.get()
    waiting = asyncio.create_task(caller.get_result(pending.id, wait_seconds=30))
    await _until(lambda: team._ticket_interest._tickets)

    old_token = caller._session.session_token
    await team.disconnect(old_token)
    await _until(lambda: caller._session.session_token not in (None, old_token))
    await handle.reply("after reconnect")
    assert (await asyncio.wait_for(waiting, 10)).content == "after reconnect"


@pytest.mark.parametrize("world", ["embedded-memory", "http-memory"], indirect=True)
async def test_stalled_reads_and_leave_release_callers(world):
    team, connect, holder = world
    caller = await connect(BaseAgent("caller"))
    pending = await caller.ask("holder", "work", collect="ticket")
    await holder.held.get()

    read = team.get_result
    released = asyncio.Event()

    async def stall(token, ticket_id):
        try:
            await asyncio.sleep(2)
            return await read(token, ticket_id)
        finally:
            released.set()

    team.get_result = stall
    started = asyncio.get_running_loop().time()
    with pytest.raises(SessionError) as timed_out:
        await caller.get_result(pending.id, wait_seconds=0.3)
    assert timed_out.value.code == "unavailable" and timed_out.value.retryable
    assert asyncio.get_running_loop().time() - started < 1.5
    if team.url is None:
        assert released.is_set()
    team.get_result = read

    waiting = asyncio.create_task(caller.get_result(pending.id, wait_seconds=30))
    await _until(lambda: team._ticket_interest._tickets)
    session = caller._session
    await caller.leave()
    with pytest.raises(SessionError) as left:
        await asyncio.wait_for(waiting, 5)
    assert left.value.code == "unauthorized"
    assert not session._ticket_waits._watches
    await _until(lambda: not team._ticket_interest._tickets)


@pytest.mark.parametrize("world", ["embedded-memory"], indirect=True)
async def test_overlapping_reads_share_one_result_but_not_mutable_content(world):
    team, connect, holder = world
    caller = await connect(BaseAgent("caller"))
    pending = await caller.ask("holder", "work", collect="ticket")
    await (await holder.held.get()).reply({"items": []})
    read = team.get_result
    calls = 0

    async def slow_read(token, ticket_id):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return await read(token, ticket_id)

    team.get_result = slow_read
    a, b = await asyncio.gather(
        *(caller.get_result(pending.id, wait_seconds=5) for _ in range(2))
    )
    assert calls == 1
    a.content["items"].append(1)
    assert b.content == {"items": []}


async def test_hint_state_is_bounded_and_disposable(monkeypatch):
    monkeypatch.setattr(hints_mod, "MAX_PENDING_EVENTS", 2)
    monkeypatch.setattr(hints_mod, "MAX_SESSION_INTEREST", 2)
    stream = hints_mod.EventStream()
    for key in ("a", "a", "b"):
        stream.put(key, {"key": key})
    assert await stream.get() == {"key": "a"}
    stream.put("c", {})
    stream.put("d", {})  # overflow ends the stream so the reader rechecks
    assert await stream.get() is None

    interest = hints_mod.TicketInterest()
    for ticket_id in ("1", "2", "3"):
        interest.add("s", ticket_id, now=0.0)
    interest.add("t", "3", now=0.0)
    assert interest.take("1", now=1.0) == []  # evicted as the oldest
    assert sorted(interest.take("3", now=1.0)) == ["s", "t"]
    interest.expire(now=hints_mod.INTEREST_TTL_SECONDS)
    assert not interest._tickets and not interest._sessions
