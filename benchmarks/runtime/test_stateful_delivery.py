"""Opt-in stateful delivery load. Run this file with AGENTCONNECT_STATEFUL_SCALE=1."""

import os
import tracemalloc

import pytest

from tests.agent.test_stateful_agent import _http_real_send_scale
from tests.conftest import runtime_store as runtime_store
from tests.team.test_stateful_threads import _make_team, _run_real_send_scale

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.perf,
    pytest.mark.skipif(
        os.environ.get("AGENTCONNECT_STATEFUL_SCALE", "").strip().lower()
        not in {"1", "true", "yes"},
        reason="set AGENTCONNECT_STATEFUL_SCALE=1 for the 10k Thread load",
    ),
]


@pytest.fixture(autouse=True)
def _measure_allocations():
    """Measure Python allocations across enqueue, drain and expiry."""
    tracemalloc.start()
    try:
        yield
        current, peak = tracemalloc.get_traced_memory()
        print(f"peak_bytes={peak} after_bytes={current}", flush=True)
    finally:
        tracemalloc.stop()


async def test_ten_thousand_independent_threads_real_sends(runtime_store):
    team = await _make_team(
        runtime_store,
        lease_ttl_seconds=3600.0,
        session_ttl_seconds=3600.0,
        sweep_interval_seconds=3600.0,
        replay_horizon_seconds=3600.0,
        max_mailbox_depth=25_000,
        max_open_tickets=25_000,
        max_retained_bytes=128 * 1024 * 1024,
    )
    try:
        stats = await _run_real_send_scale(
            team, n_independent=10_000, hot_tail=2_000, n_expire=200, claim_limit=200
        )
        print(f"select_ms={stats['select_ms']:.2f} tasks={stats['tasks']:.0f}")
        assert stats["select_ms"] < 500.0
    finally:
        await team.stop()


async def test_http_ten_thousand_independent_threads_real_sends():
    stats = await _http_real_send_scale(
        n_independent=10_000, hot_tail=2_000, n_expire=200
    )
    print(f"collect_ms={stats['collect_ms']:.2f} tasks={stats['tasks']:.0f}")
    assert stats["collect_ms"] > 0
