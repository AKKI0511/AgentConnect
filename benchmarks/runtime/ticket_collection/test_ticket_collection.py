"""Opt-in swarm load for `get_result(..., wait_seconds=...)`.

Set AGENTCONNECT_TICKET_SCALE=1 and run with `pytest -s`. One process holds
the Runtime and every agent, so latency includes all of their CPU time.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections import Counter

import pytest
from tests.support.runtime import platform_report, start_team
from tests.support.stores import open_store

from agentconnect.agent import BaseAgent, Context
from agentconnect.agent import _ticket_waits as waits_mod
from agentconnect.core.message import MailboxMessage
from agentconnect.team import hints as hints_mod

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.perf,
    pytest.mark.skipif(
        os.environ.get("AGENTCONNECT_TICKET_SCALE", "").strip().lower()
        not in {"1", "true", "yes"},
        reason="set AGENTCONNECT_TICKET_SCALE=1 for the Ticket collection load",
    ),
]

WORKERS = 4  # instances of one requester Membership
OUTSTANDING = 800  # the Membership cap is 1,000
# Responder agents, plus a quarter as many idle bystanders.
LARGE = 200
# Bound simultaneous client operations independently of outstanding work.
HARNESS_CONCURRENCY = 16
IDLE_SECONDS = 5.0
# Fixed stall bounds, not latency promises.
HINTED_P95_S = 30.0
RECOVERED_MAX_S = 90.0


class Responder(BaseAgent):
    def __init__(self, name: str, held: dict, per_responder: int) -> None:
        super().__init__(name, max_in_flight=per_responder)
        self.held = held

    async def handle(self, message: MailboxMessage, ctx: Context) -> None:
        self.held[message.id] = ctx.defer()


def _percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * share))]


def _rss() -> int:
    import psutil

    return int(psutil.Process().memory_info().rss)


async def _bounded(coroutines) -> list:
    gate = asyncio.Semaphore(HARNESS_CONCURRENCY)

    async def run(coroutine):
        async with gate:
            return await coroutine

    return await asyncio.gather(*(run(item) for item in coroutines))


async def _until(condition, seconds: float) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.05)


@pytest.mark.parametrize(
    ("transport", "store_kind", "fault", "size"),
    [
        ("embedded", "memory", "none", LARGE),
        ("http", "memory", "none", LARGE),
        ("embedded", "redis", "none", LARGE),
        ("http", "redis", "none", LARGE),
        ("http", "redis", "lost-hints", LARGE),
        # Embedded replies arrive fast enough to back a stream up.
        ("embedded", "memory", "small-streams", LARGE),
    ],
)
async def test_swarm_collection(monkeypatch, transport, store_kind, fault, size):
    if fault == "small-streams":
        monkeypatch.setattr(hints_mod, "MAX_PENDING_EVENTS", 32)
    team = await start_team(
        await open_store(store_kind),
        lease_ttl_seconds=120.0,
        session_ttl_seconds=120.0,
        sweep_interval_seconds=0.5,
        replay_horizon_seconds=600.0,
    )
    target = await team.serve() if transport == "http" else team

    # Observe what the Runtime does on behalf of each Session.
    reads: Counter = Counter()
    reading: Counter = Counter()
    hinted: list[tuple[str, str]] = []
    peaks = {"reads_per_session": 0, "pending_events": 0}
    overflows = 0
    read, hint, put = team.get_result, team._hint_ticket, hints_mod.EventStream.put

    async def counted_read(token, ticket_id):
        reads[token] += 1
        reading[token] += 1
        peaks["reads_per_session"] = max(peaks["reads_per_session"], reading[token])
        try:
            return await read(token, ticket_id)
        finally:
            reading[token] -= 1

    def counted_hint(token, ticket_id):
        hinted.append((token, ticket_id))
        if fault != "lost-hints":
            hint(token, ticket_id)

    def counted_put(stream, key, event):
        nonlocal overflows
        was_closed = stream._closed
        put(stream, key, event)
        peaks["pending_events"] = max(peaks["pending_events"], len(stream._pending))
        overflows += stream._closed and not was_closed

    team.get_result = counted_read
    team._hint_ticket = counted_hint
    monkeypatch.setattr(hints_mod.EventStream, "put", counted_put)

    held: dict = {}
    responders = [
        Responder(f"responder{i:03d}", held, OUTSTANDING // size) for i in range(size)
    ]
    bystanders = [BaseAgent(f"bystander{i:03d}") for i in range(size // 4)]
    first = BaseAgent("requester")
    workers = [first] + [
        BaseAgent("requester", identity=first.identity) for _ in range(WORKERS - 1)
    ]
    agents = responders + bystanders + workers
    report: dict = {
        "transport": transport,
        "store": store_kind,
        "fault": fault,
        "agents": len(agents),
        "workers": WORKERS,
        "outstanding": OUTSTANDING,
        **platform_report(),
    }
    waits: list[asyncio.Task] = []
    try:
        started = time.perf_counter()
        await _bounded(agent.join(target) for agent in agents)
        report["join_s"] = round(time.perf_counter() - started, 2)

        started = time.perf_counter()
        pending = await _bounded(
            workers[i % WORKERS].ask(responders[i % size].name, i, collect="ticket")
            for i in range(OUTSTANDING)
        )
        await _until(lambda: len(held) == OUTSTANDING, 300)
        report["send_and_lease_s"] = round(time.perf_counter() - started, 2)

        # Each worker collects work that a sibling sent.
        collector = {t.id: workers[(i + 1) % WORKERS] for i, t in enumerate(pending)}
        finished: dict[str, float] = {}
        tasks_before, rss_before = len(asyncio.all_tasks()), _rss()

        async def collect(ticket_id):
            ticket = await collector[ticket_id].get_result(ticket_id, wait_seconds=600)
            finished[ticket_id] = time.perf_counter()
            return ticket

        waits.extend(asyncio.create_task(collect(t.id)) for t in pending)
        await _until(
            lambda: (
                sum(len(m) for m in team._ticket_interest._sessions.values())
                == OUTSTANDING
            ),
            300,
        )
        report["reads_to_register"] = sum(reads.values())
        report["extra_tasks_while_waiting"] = (
            len(asyncio.all_tasks()) - tasks_before - OUTSTANDING
        )
        report["rss_growth_mb_while_waiting"] = round((_rss() - rss_before) / 2**20, 1)
        before_idle = sum(reads.values())
        await asyncio.sleep(IDLE_SECONDS)
        report["idle_reads_per_s"] = round(
            (sum(reads.values()) - before_idle) / IDLE_SECONDS, 1
        )

        replied: dict[str, float] = {}

        async def reply(ticket_id):
            replied[ticket_id] = time.perf_counter()
            await held[ticket_id].reply(ticket_id)

        before_burst = sum(reads.values())
        started = time.perf_counter()
        await _bounded(reply(t.id) for t in pending)
        report["all_replies_s"] = round(time.perf_counter() - started, 2)
        results = await asyncio.wait_for(asyncio.gather(*waits), 300)
        report["all_collected_s"] = round(time.perf_counter() - started, 2)

        latency = [finished[t.id] - replied[t.id] for t in pending]
        report["latency_ms"] = {
            name: round(_percentile(latency, share) * 1000)
            for name, share in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99), ("max", 1))
        }
        report["burst_reads_per_ticket"] = round(
            (sum(reads.values()) - before_burst) / OUTSTANDING, 2
        )
        tokens = {w._session.session_token: w for w in workers}
        report["hints"] = len(hinted)
        report["misdirected_hints"] = sum(
            tokens.get(token) is not collector[ticket_id] for token, ticket_id in hinted
        )
        report["peak_reads_per_session"] = peaks["reads_per_session"]
        report["peak_pending_events"] = peaks["pending_events"]
        report["stream_overflows"] = overflows

        assert all(
            r.state == "completed" and r.content == t.id
            for r, t in zip(results, pending, strict=True)
        )
        assert report["peak_reads_per_session"] <= waits_mod.MAX_CONCURRENT_READS
        assert report["misdirected_hints"] == 0
        assert {ticket_id for _, ticket_id in hinted} == set(collector)
        if fault == "none":
            assert report["latency_ms"]["p95"] < HINTED_P95_S * 1000
        assert report["latency_ms"]["max"] < RECOVERED_MAX_S * 1000

        report["cleanup"] = {
            "client_watches": sum(
                len(w._session._ticket_waits._watches) for w in workers
            ),
            "runtime_interest": len(team._ticket_interest._tickets),
        }
        assert not any(report["cleanup"].values())
    except BaseException as exc:
        report["failed"] = f"{type(exc).__name__}: {exc}"[:300]
        raise
    finally:
        for task in waits:
            task.cancel()
        await asyncio.gather(*waits, return_exceptions=True)
        await asyncio.gather(
            *(agent.leave() for agent in agents), return_exceptions=True
        )
        report.setdefault("cleanup", {})["runtime_streams_after_leave"] = len(
            team._event_streams
        )
        print("\nTICKET_COLLECTION " + json.dumps(report), flush=True)
        await team.stop()
