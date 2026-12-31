"""SDK tests for stateful_threads, ctx.thread_state, lifespan, and deadline cancellation."""

from __future__ import annotations

import asyncio
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

import pytest

from agentconnect.agent import BaseAgent, Context, SessionError
from agentconnect.core.identity import AgentIdentity
from agentconnect.agent._thread_state import (
    MAX_ENTRY_BYTES,
    MAX_IDLE_ENTRIES,
    ThreadStateCache,
    validate_thread_state,
)
from agentconnect.core.message import MailboxMessage
from agentconnect.core.operations import JoinRequest, JoinResult
from agentconnect.core.profile import AgentProfile, Skill
from agentconnect.team import Team
from agentconnect.transport.inprocess import InProcessTransport

pytestmark = pytest.mark.asyncio


def _profile(name: str = "worker") -> AgentProfile:
    return AgentProfile(
        summary=f"{name} agent",
        skills=[Skill(name="work", description="Handle incoming requests.")],
    )


async def test_thread_state_requires_stateful_threads_opt_in():
    team = await Team("opt-in-team").start()

    class StatelessAgent(BaseAgent):
        profile = _profile("stateless")

        def __init__(self, name: str) -> None:
            super().__init__(name)
            self.error: Exception | None = None

        async def handle(self, message: MailboxMessage, ctx: Context) -> str:
            try:
                _ = ctx.thread_state
            except Exception as exc:
                self.error = exc
                return "caught"
            return "unexpected"

    worker = StatelessAgent("worker")
    caller = BaseAgent("caller")
    await worker.join(team)
    await caller.join(team)
    try:
        ticket = await caller.ask("worker", "hello", collect="wait")
        assert ticket.state == "completed"
        assert ticket.content == "caught"
        assert isinstance(worker.error, RuntimeError)
        assert "stateful_threads" in str(worker.error)
    finally:
        await worker.leave()
        await caller.leave()
        await team.stop()


async def test_stateful_threads_fails_closed_against_incompatible_runtime():
    team = await Team("compat-team").start()
    disconnected_tokens: list[str] = []
    closed = asyncio.Event()

    class LegacyRuntimeTransport(InProcessTransport):
        async def close(self) -> None:
            await super().close()
            closed.set()

        async def join(self, request: JoinRequest) -> JoinResult:
            res = await super().join(request)
            # Simulate an older Runtime that ignores stateful_threads and omits it on JoinResult.
            data = res.to_public_dict()
            data.pop("stateful_threads", None)
            return JoinResult.model_validate(data)

        async def disconnect(self, session_token: str) -> None:
            disconnected_tokens.append(session_token)
            await super().disconnect(session_token)

    class StatefulWorker(BaseAgent):
        stateful_threads = True
        profile = _profile("stateful")

        async def handle(self, message: MailboxMessage, ctx: Context) -> str:
            return "ok"

    worker = StatefulWorker("worker")
    from agentconnect.agent.session import Session

    session = Session(
        worker,
        team,
        instance_id=worker.instance_id,
        agent_did=worker.agent_did,
        profile=worker.profile,
        max_in_flight=1,
        stateful_threads=True,
    )
    session._transport = LegacyRuntimeTransport(team)
    try:
        with pytest.raises(SessionError) as exc_info:
            await session.start()
        assert exc_info.value.code == "unsupported_version"
        assert len(disconnected_tokens) == 1
        assert closed.is_set()
    finally:
        await team.stop()


async def test_w1_w2_w1_discontinuity_and_warm_event_continuation():
    team = await Team("w1-w2-w1-team", lease_ttl_seconds=1.0).start()

    class StatefulWorker(BaseAgent):
        stateful_threads = True
        profile = _profile("stateful")

        def __init__(self, name: str, label: str, **kwargs) -> None:
            super().__init__(name, **kwargs)
            self.label = label
            self.seen: list[tuple[object, str | None]] = []

        async def handle(self, message: MailboxMessage, ctx: Context) -> str | None:
            prev = ctx.thread_state.get("native")
            self.seen.append((message.content, prev))
            if message.kind != "request":
                return None
            if prev is None:
                ctx.thread_state["native"] = f"{self.label}-session-{len(self.seen)}"
            return f"{self.label}:prev={prev}"

    shared_id = BaseAgent("seed").identity
    w1 = StatefulWorker("worker", "W1", identity=shared_id, max_in_flight=2)
    w2 = StatefulWorker("worker", "W2", identity=shared_id, max_in_flight=2)
    caller = BaseAgent("caller")
    await caller.join(team)
    await w1.join(team)
    try:
        tid = str(uuid.uuid4())
        # Turn 1 on W1 -> cold start, commits W1-session-1.
        t1 = await caller.ask("worker", "M1", thread_id=tid, collect="wait")
        assert t1.state == "completed"
        assert t1.content == "W1:prev=None"

        # Event turn on W1 -> warm hit, keeps W1-session-1 across event completion!
        await caller.tell("worker", "E1", thread_id=tid)
        for _ in range(50):
            if len(w1.seen) >= 2:
                break
            await asyncio.sleep(0.02)
        assert w1.seen[1] == ("E1", "W1-session-1")

        # Turn 2 on W1 -> warm hit!
        t2 = await caller.ask("worker", "M2", thread_id=tid, collect="wait")
        assert t2.state == "completed"
        assert t2.content == "W1:prev=W1-session-1"

        # Now W2 joins while W1 pauses (by occupying W1's slots or via direct W2 lease).
        # Cleanest deterministic W1 -> W2 -> W1: pause W1 pull briefly while W2 handles M3!
        await w2.join(team)
        assert w1._session is not None
        assert w2._session is not None
        # Hold W1 busy on other Threads so W2 deterministically handles M3.
        w1._session.max_in_flight = 0
        t3 = await caller.ask("worker", "M3", thread_id=tid, collect="wait")
        assert t3.state == "completed"
        assert t3.content == "W2:prev=None"  # W2 starts cold!

        # Now hand back to W1 (pause W2) for M4: W1 MUST start COLD (NOT resume W1-session-1)!
        w2._session.max_in_flight = 0
        w1._session.max_in_flight = 2
        w1._session._capacity.set()
        w1._session._wake.set()
        t4 = await caller.ask("worker", "M4", thread_id=tid, collect="wait")
        assert t4.state == "completed"
        assert t4.content == "W1:prev=None"  # Stale W1 state rejected!
    finally:
        await w1.leave()
        await w2.leave()
        await caller.leave()
        await team.stop()


async def test_thread_state_isolation_unthreaded_and_failure_discard():
    team = await Team("iso-team").start()
    leaked_refs: list[object] = []

    class StatefulWorker(BaseAgent):
        stateful_threads = True
        profile = _profile("stateful")

        async def handle(self, message: MailboxMessage, ctx: Context) -> str | None:
            leaked_refs.append(ctx.thread_state)
            assert "secret-val" not in repr(ctx.thread_state)
            prev = ctx.thread_state.get("k")
            cmd = str(message.content)
            if cmd == "set":
                ctx.thread_state["k"] = "secret-val"
                return f"set:{prev}"
            if cmd == "decline":
                ctx.thread_state["k"] = "should-not-commit"
                return None
            if cmd == "fail":
                ctx.thread_state["k"] = "should-not-commit"
                raise RuntimeError("boom")
            if cmd == "oversized":
                ctx.thread_state["k"] = "x" * (MAX_ENTRY_BYTES + 100)
                return "should-fail-before-ack"
            if cmd == "badtype":
                ctx.thread_state["k"] = 123  # type: ignore[assignment]
                return "unreachable"
            if cmd == "defer":
                ctx.thread_state["k"] = "deferred-no-commit"
                handle = ctx.defer()
                asyncio.create_task(handle.reply("deferred-ok"))
                return None
            return f"read:{prev}"

    worker = StatefulWorker("worker")
    alice = BaseAgent("alice")
    bob = BaseAgent("bob")
    await worker.join(team)
    await alice.join(team)
    await bob.join(team)
    try:
        tid_a = str(uuid.uuid4())
        tid_b = str(uuid.uuid4())

        # Set state in tid_a for alice.
        r1 = await alice.ask("worker", "set", thread_id=tid_a, collect="wait")
        assert r1.state == "completed" and r1.content == "set:None"

        # Late write to leaked ctx.thread_state handle raises RuntimeError!
        with pytest.raises(RuntimeError):
            leaked_refs[-1]["k"] = "mutated-late"  # type: ignore[index]

        # Same thread tid_a reads warm state; different thread tid_b starts cold; bob starts cold!
        r2 = await alice.ask("worker", "read", thread_id=tid_a, collect="wait")
        assert r2.state == "completed" and r2.content == "read:secret-val"
        r_other_thread = await alice.ask(
            "worker", "read", thread_id=tid_b, collect="wait"
        )
        assert (
            r_other_thread.state == "completed"
            and r_other_thread.content == "read:None"
        )
        r_bob = await bob.ask(
            "worker", "read", thread_id=str(uuid.uuid4()), collect="wait"
        )
        assert r_bob.state == "completed" and r_bob.content == "read:None"

        # Unthreaded writes are discarded.
        ru1 = await alice.ask("worker", "set", collect="wait")
        assert ru1.state == "completed" and ru1.content == "set:None"
        ru2 = await alice.ask("worker", "read", collect="wait")
        assert ru2.state == "completed" and ru2.content == "read:None"

        # Decline discards state.
        rd = await alice.ask("worker", "decline", thread_id=tid_a, collect="wait")
        assert rd.state == "declined"
        r_after_decline = await alice.ask(
            "worker", "read", thread_id=tid_a, collect="wait"
        )
        assert r_after_decline.content == "read:None"

        # Exception discards state.
        await alice.ask("worker", "set", thread_id=tid_a, collect="wait")
        rf = await alice.ask("worker", "fail", thread_id=tid_a, collect="wait")
        assert rf.state == "failed"
        r_after_fail = await alice.ask(
            "worker", "read", thread_id=tid_a, collect="wait"
        )
        assert r_after_fail.content == "read:None"

        # Oversized write fails turn BEFORE acknowledging and discards state!
        await alice.ask("worker", "set", thread_id=tid_a, collect="wait")
        ro = await alice.ask("worker", "oversized", thread_id=tid_a, collect="wait")
        assert ro.state == "failed"
        r_after_over = await alice.ask(
            "worker", "read", thread_id=tid_a, collect="wait"
        )
        assert r_after_over.content == "read:None"

        # Non-string write raises TypeError and fails turn!
        r_bad = await alice.ask("worker", "badtype", thread_id=tid_a, collect="wait")
        assert r_bad.state == "failed"

        # Deferral does not commit staged writes.
        r_def = await alice.ask("worker", "defer", thread_id=tid_a, collect="wait")
        assert r_def.state == "completed" and r_def.content == "deferred-ok"
        r_after_def = await alice.ask("worker", "read", thread_id=tid_a, collect="wait")
        assert r_after_def.content == "read:None"
    finally:
        await worker.leave()
        await alice.leave()
        await bob.leave()
        await team.stop()


async def test_thread_state_cache_lru_pinning_and_byte_budget():
    cache = ThreadStateCache(max_idle_entries=4, max_total_bytes=200)
    k0 = ("t", "w@t", "did:w", "did:s", "t0")
    k1 = ("t", "w@t", "did:w", "did:s", "t1")
    k2 = ("t", "w@t", "did:w", "did:s", "t2")
    k3 = ("t", "w@t", "did:w", "did:s", "t3")
    k4 = ("t", "w@t", "did:w", "did:s", "t4")

    for i, k in enumerate((k0, k1, k2, k3)):
        data = {"v": f"val-{i}"}
        cache.commit(
            k, message_id=f"m{i}", data=data, size_bytes=validate_thread_state(data)
        )
    assert cache.idle_count == 4

    # Pin k0 (active turn) -> filling k4 evicts k1 (LRU idle), NOT pinned k0!
    staged0 = cache.begin(k0, previous_message_id="m0", attempt=1)
    assert staged0 == {"v": "val-0"}
    assert cache.pinned_count == 1

    data4 = {"v": "val-4"}
    cache.commit(
        k4, message_id="m4", data=data4, size_bytes=validate_thread_state(data4)
    )
    # k0 is still pinned and safe; commit k0 cleanly.
    cache.commit(k0, message_id="m0b", data={"v": "val-0b"}, size_bytes=14)
    assert cache.begin(k0, previous_message_id="m0b", attempt=1) == {"v": "val-0b"}
    assert cache.begin(k1, previous_message_id="m1", attempt=1) == {}

    # Retry attempt > 1 starts cold and discards prior entry!
    cache.commit(k2, message_id="m2", data={"v": "val-2"}, size_bytes=13)
    assert cache.begin(k2, previous_message_id="m2", attempt=2) == {}

    # Default ceiling constants match spec budgets.
    assert MAX_IDLE_ENTRIES == 4096
    assert MAX_ENTRY_BYTES == 4096


async def test_lifespan_single_task_heartbeat_startup_failure_and_teardown_order():
    # Short session TTL proves heartbeat keeps Session alive during slow lifespan() startup!
    team = await Team("lifespan-team", session_ttl_seconds=0.5).start()
    events: list[str] = []
    enter_task: list[asyncio.Task] = []
    exit_task: list[asyncio.Task] = []
    handler_started = asyncio.Event()

    class SlowLifespanAgent(BaseAgent):
        stateful_threads = True
        profile = _profile("lifespan")

        def __init__(self, name: str) -> None:
            super().__init__(name, max_in_flight=2)
            self.client_alive = False

        @asynccontextmanager
        async def lifespan(self) -> AsyncIterator[None]:
            enter_task.append(asyncio.current_task())  # type: ignore[arg-type]
            events.append("enter_start")
            # Sleep longer than session_ttl_seconds to prove heartbeat runs during startup!
            await asyncio.sleep(0.7)
            self.client_alive = True
            events.append("enter_done")
            try:
                yield
            finally:
                exit_task.append(asyncio.current_task())  # type: ignore[arg-type]
                events.append("exit")
                self.client_alive = False

        async def handle(self, message: MailboxMessage, ctx: Context) -> str:
            events.append("handle_start")
            assert self.client_alive is True
            handler_started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                # Client MUST still be alive during handler cleanup!
                assert self.client_alive is True
                events.append("handle_cleanup")
                raise
            return "done"

    caller = BaseAgent("caller")
    worker = SlowLifespanAgent("worker")
    await caller.join(team)
    try:
        await worker.join(team)
        assert worker.connected
        assert events == ["enter_start", "enter_done"]

        await caller.ask("worker", "work", deadline_seconds=10, collect="ticket")
        await asyncio.wait_for(handler_started.wait(), timeout=3)

        # Leave cancels handler, awaits handler cleanup while client is alive,
        # then exits lifespan ONCE in the EXACT same task that entered it!
        await worker.leave()
        assert events == [
            "enter_start",
            "enter_done",
            "handle_start",
            "handle_cleanup",
            "exit",
        ]
        assert len(enter_task) == 1 and len(exit_task) == 1
        assert enter_task[0] is exit_task[0]

        # Startup failure unwinds partial startup, disconnects Session, propagates exact error!
        unwound = False

        class BrokenAgent(BaseAgent):
            profile = _profile("broken")

            @asynccontextmanager
            async def lifespan(self) -> AsyncIterator[None]:
                nonlocal unwound
                try:
                    raise ValueError("exact-provider-startup-error")
                finally:
                    unwound = True
                yield  # pragma: no cover

        broken = BrokenAgent("broken")
        with pytest.raises(ValueError, match="exact-provider-startup-error"):
            await broken.join(team)
        assert unwound is True
        assert broken._session is None
        assert not broken.connected
        op_token = await team._open_operator_session()
        status = await team.status(op_token)
        broken_member = next(
            m
            for m in status.members
            if m.kind == "agent" and m.address.startswith("broken@")
        )
        assert broken_member.online is False
    finally:
        await caller.leave()
        await team.stop()


async def test_captured_team_mcp_credential_replacement_and_deadline_cancellation():
    team = await Team(
        "mcp-replace-team", session_ttl_seconds=1.5, lease_ttl_seconds=5.0
    ).start()
    origin1 = await team.serve()
    lifespan_urls: list[str] = []
    lifespan_exits = 0
    interrupted = asyncio.Event()

    class McpLifespanAgent(BaseAgent):
        stateful_threads = True
        profile = _profile("mcp-worker")

        @asynccontextmanager
        async def lifespan(self) -> AsyncIterator[None]:
            nonlocal lifespan_exits
            binding = self.team_mcp()
            self.bound_url = binding.url
            self.bound_token = binding.bearer_env("TEAM_MCP_TOKEN")["TEAM_MCP_TOKEN"]
            lifespan_urls.append(binding.url)
            try:
                yield
            finally:
                lifespan_exits += 1

        async def handle(self, message: MailboxMessage, ctx: Context) -> str:
            if message.content == "slow":
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    await asyncio.sleep(
                        0.05
                    )  # Bounded cleanup runs without double-cancel!
                    interrupted.set()
                    raise
            return f"{self.bound_url}|{self.bound_token}"

    worker = McpLifespanAgent("worker", max_in_flight=2)
    caller = BaseAgent("caller")
    await worker.join(team)
    await caller.join(team)
    try:
        # 1. Normal heartbeat renewal must NOT churn lifespan!
        t1 = await caller.ask("worker", "ping1", collect="wait")
        assert t1.state == "completed"
        assert len(lifespan_urls) == 1
        assert lifespan_exits == 0
        await asyncio.sleep(0.7)  # Heartbeat runs (~0.5s)
        assert len(lifespan_urls) == 1
        assert lifespan_exits == 0

        # 2. Prompt absolute-deadline cancellation (much sooner than lease_ttl_seconds=5.0!).
        t_slow = await caller.ask(
            "worker", "slow", deadline_seconds=0.25, collect="wait"
        )
        assert t_slow.state == "expired"
        await asyncio.wait_for(interrupted.wait(), timeout=2.0)

        # 3. Endpoint URL change (team.stop_serving + re-serve on a new port) recycles lifespan
        # before the next turn!
        await team.stop_serving()
        origin2 = await team.serve()
        assert origin2 != origin1

        t2 = await caller.ask("worker", "ping2", deadline_seconds=5.0, collect="wait")
        assert t2.state == "completed"
        assert str(t2.content).startswith(f"{origin2}/mcp|")
        assert len(lifespan_urls) == 2
        assert lifespan_exits == 1
    finally:
        await worker.leave()
        await caller.leave()
        await team.stop()


async def test_http_stateful_threads_session_replacement_recycles_lifespan():
    """HTTP join with stateful_threads=True supports warm turns and recycles lifespan on Session replacement."""
    team = await Team("http-stateful-team", session_ttl_seconds=30.0).start()
    origin = await team.serve()
    tokens_seen: list[str] = []
    exits = 0

    class HttpStatefulWorker(BaseAgent):
        stateful_threads = True
        profile = _profile("http-worker")

        @asynccontextmanager
        async def lifespan(self) -> AsyncIterator[None]:
            nonlocal exits
            binding = self.team_mcp()
            tok = binding.bearer_env("TEAM_MCP_TOKEN")["TEAM_MCP_TOKEN"]
            self.tok = tok
            tokens_seen.append(tok)
            try:
                yield
            finally:
                exits += 1

        async def handle(self, message: MailboxMessage, ctx: Context) -> str:
            prev = ctx.thread_state.get("s")
            ctx.thread_state["s"] = f"turn-{message.seq}"
            return f"prev={prev}|tok={self.tok}"

    worker = HttpStatefulWorker("worker", max_in_flight=2)
    caller = BaseAgent("caller")
    await worker.join(origin)
    await caller.join(origin)
    try:
        tid = str(uuid.uuid4())
        r1 = await caller.ask("worker", "m1", thread_id=tid, collect="wait")
        assert r1.state == "completed"
        assert str(r1.content).startswith(f"prev=None|tok={tokens_seen[0]}")

        r2 = await caller.ask("worker", "m2", thread_id=tid, collect="wait")
        assert r2.state == "completed"
        assert str(r2.content).startswith(f"prev=turn-1|tok={tokens_seen[0]}")

        # Invalidate worker's Session on the Runtime to force Session replacement over HTTP.
        assert worker._session is not None and worker._session.session_token
        old_token = worker._session.session_token
        await team.disconnect(old_token)

        # Next request triggers reconnect -> exits old lifespan, enters fresh lifespan with new token,
        # and starts cold (cache cleared on generation replacement)!
        r3 = await caller.ask(
            "worker", "m3", thread_id=tid, deadline_seconds=10.0, collect="wait"
        )
        assert r3.state == "completed"
        assert len(tokens_seen) >= 2
        assert tokens_seen[-1] != old_token
        assert exits >= 1
        assert str(r3.content).startswith(f"prev=None|tok={tokens_seen[-1]}")
    finally:
        await worker.leave()
        await caller.leave()
        await team.stop()


async def test_reconnect_does_not_dispatch_before_lifespan_ready():
    """Reconnect must not run handle() while the new lifespan is still entering."""
    team = await Team("reconnect-lifespan-team").start()
    lifespan_generations = 0
    entered_second = asyncio.Event()
    allow_second_yield = asyncio.Event()
    handler_ran_before_ready = asyncio.Event()
    handler_started = asyncio.Event()
    hold_empty_lease = asyncio.Event()
    release_empty_lease = asyncio.Event()
    empty_lease_held = False

    class Worker(BaseAgent):
        stateful_threads = True
        profile = _profile("worker")

        def __init__(self, name: str) -> None:
            super().__init__(name, max_in_flight=1)
            self.ready = False

        @asynccontextmanager
        async def lifespan(self) -> AsyncIterator[None]:
            nonlocal lifespan_generations
            lifespan_generations += 1
            if lifespan_generations == 1:
                self.ready = True
                yield
                self.ready = False
                return
            self.ready = False
            entered_second.set()
            await allow_second_yield.wait()
            self.ready = True
            try:
                yield
            finally:
                self.ready = False

        async def handle(self, message: MailboxMessage, ctx: Context) -> str:
            if not self.ready:
                handler_ran_before_ready.set()
            handler_started.set()
            return "ok"

    worker = Worker("worker")
    caller = BaseAgent("caller")
    await worker.join(team)
    await caller.join(team)
    try:
        assert worker._session is not None
        transport = worker._session._transport
        inner_lease = transport.lease

        async def gated_lease(session_token: str, max_items: int = 1):
            nonlocal empty_lease_held
            result = await inner_lease(session_token, max_items)
            if not result.deliveries and not empty_lease_held:
                empty_lease_held = True
                hold_empty_lease.set()
                await release_empty_lease.wait()
            return result

        transport.lease = gated_lease  # type: ignore[method-assign]
        worker._session._wake.set()
        await asyncio.wait_for(hold_empty_lease.wait(), timeout=2)

        old_token = worker._session.session_token
        assert old_token is not None
        await team.disconnect(old_token)

        find_task = asyncio.create_task(worker.find("anything"))
        await asyncio.wait_for(entered_second.wait(), timeout=3)
        assert lifespan_generations == 2
        assert worker.ready is False

        release_empty_lease.set()
        ticket = await caller.ask(
            "worker", "after-reconnect", deadline_seconds=5, collect="ticket"
        )
        await asyncio.sleep(0.4)
        assert not handler_started.is_set()
        assert not handler_ran_before_ready.is_set()

        allow_second_yield.set()
        await find_task
        waited = await caller.get_result(ticket.id)
        for _ in range(50):
            if waited.state != "open":
                break
            await asyncio.sleep(0.05)
            waited = await caller.get_result(ticket.id)
        await asyncio.wait_for(handler_started.wait(), timeout=3)
        assert waited.state == "completed"
        assert waited.content == "ok"
        assert not handler_ran_before_ready.is_set()
    finally:
        release_empty_lease.set()
        allow_second_yield.set()
        await worker.leave()
        await caller.leave()
        await team.stop()


async def test_heartbeat_can_renew_while_replacement_lifespan_starts():
    """The heartbeat itself detects the disconnect, with no foreground calls."""
    starting = asyncio.Event()
    renewed = asyncio.Event()
    ready = asyncio.Event()
    starts = 0

    class QuietTeam(Team):
        disconnected = False

        async def heartbeat(self, session_token):
            if not self.disconnected:
                self.disconnected = True
                await self.disconnect(session_token)
            result = await super().heartbeat(session_token)
            if starting.is_set() and not ready.is_set():
                renewed.set()
            return result

    class Worker(BaseAgent):
        @asynccontextmanager
        async def lifespan(self):
            nonlocal starts
            starts += 1
            if starts > 1:
                starting.set()
                await ready.wait()
            yield

        async def handle(self, message, ctx):
            return "ready"

    async with QuietTeam("renew", session_ttl_seconds=0.9) as team:
        worker = Worker("worker")
        caller = BaseAgent("sender")
        await worker.join(team)
        try:
            await asyncio.wait_for(starting.wait(), timeout=3)
            await asyncio.wait_for(renewed.wait(), timeout=2)
            ready.set()
            await caller.join(team)
            ticket = await caller.ask("worker", "hello", collect="wait")
            assert ticket.content == "ready"
            assert starts == 2
        finally:
            ready.set()
            await caller.leave()
            await worker.leave()


async def test_thread_state_stays_cold_across_separated_ticket_gaps():
    """Private native IDs must not resume across either of two separated Ticket gaps."""
    team = await Team(
        "gap-continuity-team",
        lease_ttl_seconds=5.0,
        sweep_interval_seconds=0.05,
    ).start()
    h1_held = asyncio.Event()
    release_h1 = asyncio.Event()

    class Worker(BaseAgent):
        stateful_threads = True
        profile = _profile("worker")

        def __init__(self, name: str) -> None:
            super().__init__(name, max_in_flight=1)
            self.seen: list[tuple[object, str | None]] = []

        async def handle(self, message: MailboxMessage, ctx: Context) -> str:
            if message.content == "H1":
                ctx.thread_state["native"] = "id-H1"
                h1_held.set()
                await release_h1.wait()
                self.seen.append((message.content, None))
                return "prev=None"
            prev = ctx.thread_state.get("native")
            self.seen.append((message.content, prev))
            ctx.thread_state["native"] = f"id-{message.content}"
            return f"prev={prev}"

    worker = Worker("worker")
    caller = BaseAgent("caller")
    await worker.join(team)
    await caller.join(team)
    try:
        tid = str(uuid.uuid4())
        h1_task = asyncio.create_task(
            caller.ask("worker", "H1", thread_id=tid, collect="wait")
        )
        await asyncio.wait_for(h1_held.wait(), timeout=3)

        h2 = await caller.ask(
            "worker", "H2", thread_id=tid, deadline_seconds=0.2, collect="ticket"
        )
        h3 = await caller.ask(
            "worker", "H3", thread_id=tid, deadline_seconds=8, collect="ticket"
        )
        h4 = await caller.ask(
            "worker", "H4", thread_id=tid, deadline_seconds=0.2, collect="ticket"
        )
        h5 = await caller.ask(
            "worker", "H5", thread_id=tid, deadline_seconds=8, collect="ticket"
        )
        for _ in range(40):
            if h2.state != "open" and h4.state != "open":
                break
            await asyncio.sleep(0.05)
            h2 = await caller.get_result(h2.id)
            h4 = await caller.get_result(h4.id)
        assert h2.state == "expired"
        assert h4.state == "expired"

        release_h1.set()
        h1 = await h1_task
        assert h1.state == "completed"
        assert h1.content == "prev=None"

        for _ in range(80):
            h3 = await caller.get_result(h3.id)
            if h3.state != "open":
                break
            await asyncio.sleep(0.05)
        assert h3.state == "completed"
        assert h3.content == "prev=None"

        for _ in range(80):
            h5 = await caller.get_result(h5.id)
            if h5.state != "open":
                break
            await asyncio.sleep(0.05)
        assert h5.state == "completed"
        assert h5.content == "prev=None"

        h6 = await caller.ask("worker", "H6", thread_id=tid, collect="wait")
        assert h6.state == "completed"
        assert h6.content == "prev=id-H5"
        assert [item[0] for item in worker.seen] == ["H1", "H3", "H5", "H6"]
    finally:
        release_h1.set()
        await worker.leave()
        await caller.leave()
        await team.stop()


async def _http_real_send_scale(
    *,
    n_independent: int,
    hot_tail: int,
    n_expire: int,
) -> dict[str, float]:
    team_kwargs: dict = {
        "lease_ttl_seconds": 3600.0,
        "session_ttl_seconds": 3600.0,
        "sweep_interval_seconds": 5.0,
        "replay_horizon_seconds": 3600.0,
        "max_mailbox_depth": max(500, n_independent + hot_tail + n_expire + 8),
        "max_open_tickets": max(500, n_independent + hot_tail + n_expire + 8),
        "max_retained_bytes": 128 * 1024 * 1024,
    }
    team = await Team("http-scale-squad", **team_kwargs).start()
    origin = await team.serve()
    hold_hot = asyncio.Event()
    hot_held = asyncio.Event()
    handled = 0

    class Worker(BaseAgent):
        stateful_threads = True
        profile = _profile("http-scale-worker")

        async def handle(self, message: MailboxMessage, ctx: Context) -> str:
            nonlocal handled
            if str(message.content).startswith("hot-"):
                hot_held.set()
                await hold_hot.wait()
                handled += 1
                return "hot"
            handled += 1
            return "ok"

    identity = AgentIdentity.create_key_based()
    w1 = Worker("worker", identity=identity, max_in_flight=50)
    w2 = Worker("worker", identity=identity, max_in_flight=50)
    caller = BaseAgent("caller")
    await w1.join(origin)
    await w2.join(origin)
    await caller.join(origin)
    try:
        hot_tid = str(uuid.uuid4())
        hot0 = await caller.ask(
            "worker",
            "hot-0",
            thread_id=hot_tid,
            deadline_seconds=1800,
            collect="ticket",
        )
        await asyncio.wait_for(hot_held.wait(), timeout=5)
        for i in range(hot_tail):
            await caller.ask(
                "worker",
                f"hot-{i + 1}",
                thread_id=hot_tid,
                deadline_seconds=1800,
                collect="ticket",
            )
        tickets = []
        for i in range(n_independent):
            tickets.append(
                await caller.ask(
                    "worker",
                    f"indep-{i}",
                    thread_id=str(uuid.uuid4()),
                    deadline_seconds=1800,
                    collect="ticket",
                )
            )
        baseline_tasks = len(asyncio.all_tasks())
        t0 = time.perf_counter()
        pending = list(tickets)
        deadline = t0 + 600.0
        while pending:
            if time.perf_counter() > deadline:
                raise AssertionError(
                    f"{len(pending)} independent tickets still open over HTTP"
                )
            still = []
            for ticket in pending:
                ticket = await caller.get_result(ticket.id)
                if ticket.state == "open":
                    still.append(ticket)
                else:
                    assert ticket.state == "completed"
            pending = still
            if pending:
                await asyncio.sleep(0.05)
        collect_ms = (time.perf_counter() - t0) * 1000.0
        task_count = len(asyncio.all_tasks())
        assert task_count <= baseline_tasks + 8
        hot0 = await caller.get_result(hot0.id)
        assert hot0.state == "open"
        assert handled >= n_independent

        hold_hot.set()
        await w1.leave()
        await w2.leave()
        expire_tickets = []
        for i in range(n_expire):
            expire_tickets.append(
                await caller.ask(
                    "worker",
                    f"exp-{i}",
                    thread_id=str(uuid.uuid4()),
                    deadline_seconds=0.2,
                    collect="ticket",
                )
            )
        await asyncio.sleep(0.45)
        for ticket in expire_tickets:
            ticket = await caller.get_result(ticket.id)
            assert ticket.state == "expired"
        return {"collect_ms": collect_ms, "tasks": float(task_count)}
    finally:
        hold_hot.set()
        await w1.leave()
        await w2.leave()
        await caller.leave()
        await team.stop()


async def test_http_stateful_real_sends_hot_backlog_and_expiry():
    """Served HTTP: independent Threads complete while a hot Thread stays blocked."""
    stats = await _http_real_send_scale(n_independent=16, hot_tail=8, n_expire=4)
    assert stats["collect_ms"] > 0
    assert stats["tasks"] >= 1
