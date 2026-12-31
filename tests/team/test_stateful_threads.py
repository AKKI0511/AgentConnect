"""Stateful per-Thread scheduling before lease across Memory and Redis stores."""

from __future__ import annotations

import asyncio
import time
import uuid

import pytest

import agentconnect.team.mailbox as mailbox_mod
from agentconnect.core.base import dump_public
from agentconnect.team import Team, TeamError
from tests.team.conftest import deadline, make_did, profile

pytestmark = pytest.mark.asyncio


async def _make_team(
    runtime_store,
    *,
    lease_ttl_seconds: float = 0.4,
    session_ttl_seconds: float = 30,
    sweep_interval_seconds: float = 0.05,
    replay_horizon_seconds: float = 2.0,
    max_mailbox_depth: int = 1000,
    max_open_tickets: int = 1000,
    max_retained_bytes: int = 64 * 1024 * 1024,
) -> Team:
    runtime = Team(
        "stateful-squad",
        store=runtime_store,
        lease_ttl_seconds=lease_ttl_seconds,
        session_ttl_seconds=session_ttl_seconds,
        sweep_interval_seconds=sweep_interval_seconds,
        replay_horizon_seconds=replay_horizon_seconds,
        max_mailbox_depth=max_mailbox_depth,
        max_open_tickets=max_open_tickets,
        max_retained_bytes=max_retained_bytes,
    )
    await runtime.start()
    return runtime


async def _send_req(
    team: Team,
    sender_token: str,
    recipient: str,
    content: object,
    *,
    thread_id: str | None = None,
    deadline_seconds: float = 30.0,
) -> dict:
    body: dict = {
        "id": str(uuid.uuid4()),
        "kind": "request",
        "recipient": recipient,
        "content": content,
        "collect": "ticket",
        "deadline": deadline(deadline_seconds),
    }
    if thread_id is not None:
        body["thread_id"] = thread_id
    return dump_public(await team.send(sender_token, body))


async def _reply(
    team: Team,
    session_token: str,
    lease_id: str,
    content: object = "ok",
    *,
    outcome: str = "completed",
) -> dict:
    if outcome == "completed":
        body = {
            "id": str(uuid.uuid4()),
            "lease_id": lease_id,
            "outcome": "completed",
            "content": content,
        }
    else:
        body = {
            "id": str(uuid.uuid4()),
            "lease_id": lease_id,
            "outcome": "failed",
            "error": {"code": "handler_failed", "message": "failed"},
        }
    return dump_public(await team.reply(session_token, body))


async def test_join_mode_negotiation_and_fixation(runtime_store):
    team = await _make_team(runtime_store)
    try:
        # Default stateless join omits stateful_threads on JoinResult.
        stateless_did = make_did("stateless-worker")
        s1 = await team.join(
            name="stateless",
            agent_did=stateless_did,
            profile=profile(),
            max_in_flight=2,
        )
        assert "stateful_threads" not in dump_public(s1)

        # Incompatible stateful join against live stateless Membership fails
        # without displacing the existing Session even with the same instance_id.
        with pytest.raises(TeamError) as exc_info:
            await team.join(
                name="stateless",
                agent_did=stateless_did,
                profile=profile(),
                instance_id=s1.instance_id,
                stateful_threads=True,
            )
        assert exc_info.value.code == "invalid_request"
        hb = await team.heartbeat(s1.session_token)
        assert hb.session_expires_at

        # Stateful join confirms stateful_threads=True on JoinResult.
        stateful_did = make_did("stateful-worker")
        w1 = await team.join(
            name="worker",
            agent_did=stateful_did,
            profile=profile(),
            max_in_flight=2,
            stateful_threads=True,
        )
        assert dump_public(w1)["stateful_threads"] is True

        # Incompatible stateless join against live stateful Membership fails
        # without displacing w1.
        with pytest.raises(TeamError) as exc_info:
            await team.join(
                name="worker",
                agent_did=stateful_did,
                profile=profile(),
                instance_id=w1.instance_id,
            )
        assert exc_info.value.code == "invalid_request"
        assert (await team.heartbeat(w1.session_token)).session_expires_at

        # Offline queue preserves fixed stateful mode across disconnect.
        await team.disconnect(w1.session_token)
        with pytest.raises(TeamError) as exc_info:
            await team.join(
                name="worker",
                agent_did=stateful_did,
                profile=profile(),
            )
        assert exc_info.value.code == "invalid_request"

        # Reconnecting with matching stateful_threads=True succeeds.
        w2 = await team.join(
            name="worker",
            agent_did=stateful_did,
            profile=profile(),
            stateful_threads=True,
        )
        assert w2.stateful_threads is True

        # Removing the Membership lets a new Membership pick stateless mode.
        await team.remove_membership("worker")
        w3 = await team.join(
            name="worker",
            agent_did=stateful_did,
            profile=profile(),
        )
        assert "stateful_threads" not in dump_public(w3)
    finally:
        await team.stop()


async def test_max_in_flight_blocks_same_thread_while_other_thread_and_unthreaded_run(
    runtime_store,
):
    team = await _make_team(runtime_store)
    try:
        sender = await team.join(
            name="sender", agent_did=make_did("sender"), profile=profile()
        )
        worker = await team.join(
            name="worker",
            agent_did=make_did("worker"),
            profile=profile(),
            max_in_flight=2,
            stateful_threads=True,
        )

        thread_a = str(uuid.uuid4())
        thread_b = str(uuid.uuid4())
        a1 = await _send_req(
            team, sender.session_token, "worker", "A1", thread_id=thread_a
        )
        a2 = await _send_req(
            team, sender.session_token, "worker", "A2", thread_id=thread_a
        )
        b1 = await _send_req(
            team, sender.session_token, "worker", "B1", thread_id=thread_b
        )
        u1 = await _send_req(team, sender.session_token, "worker", "U1", thread_id=None)

        # Total depth counts all 4 items including blocked A2.
        op_token = await team._open_operator_session()
        status = await team.status(op_token)
        worker_status = next(
            m
            for m in status.members
            if m.kind == "agent" and m.address.startswith("worker@")
        )
        assert worker_status.mailbox_depth == 4

        # First lease (max_items=2) gets A1 and B1 (NOT A2!).
        leased1 = await team.lease(worker.session_token, max_items=2)
        ids1 = [d.message.id for d in leased1.deliveries]
        assert len(ids1) == 2
        assert a1["message"]["id"] in ids1
        assert b1["message"]["id"] in ids1
        assert a2["message"]["id"] not in ids1
        for d in leased1.deliveries:
            assert d.previous_message_id is None

        # Finish B1 -> U1 becomes claimable while A1 still blocks A2.
        b1_del = next(
            d for d in leased1.deliveries if d.message.id == b1["message"]["id"]
        )
        await _reply(team, worker.session_token, b1_del.lease_id, "B1-done")

        leased2 = await team.lease(worker.session_token, max_items=2)
        assert [d.message.id for d in leased2.deliveries] == [u1["message"]["id"]]
        assert leased2.deliveries[0].previous_message_id is None

        # Finish U1 -> nothing claimable while A1 still holds Thread A head.
        await _reply(
            team, worker.session_token, leased2.deliveries[0].lease_id, "U1-done"
        )
        leased_empty = await team.lease(worker.session_token, max_items=2)
        assert leased_empty.deliveries == []

        # Finish A1 -> promotes A2 with previous_message_id == A1.id!
        a1_del = next(
            d for d in leased1.deliveries if d.message.id == a1["message"]["id"]
        )
        await _reply(team, worker.session_token, a1_del.lease_id, "A1-done")

        leased3 = await team.lease(worker.session_token, max_items=2)
        assert [d.message.id for d in leased3.deliveries] == [a2["message"]["id"]]
        assert leased3.deliveries[0].previous_message_id == a1["message"]["id"]
    finally:
        await team.stop()


async def test_multi_worker_fencing_expiry_retry_and_deferred_head(runtime_store):
    team = await _make_team(runtime_store, lease_ttl_seconds=0.25)
    try:
        sender = await team.join(
            name="sender", agent_did=make_did("sender"), profile=profile()
        )
        worker_did = make_did("worker-pool")
        w1 = await team.join(
            name="worker",
            agent_did=worker_did,
            profile=profile(),
            max_in_flight=2,
            stateful_threads=True,
        )
        w2 = await team.join(
            name="worker",
            agent_did=worker_did,
            profile=profile(),
            max_in_flight=2,
            stateful_threads=True,
        )

        tid = str(uuid.uuid4())
        m1 = await _send_req(team, sender.session_token, "worker", "M1", thread_id=tid)
        m2 = await _send_req(team, sender.session_token, "worker", "M2", thread_id=tid)

        # W1 claims M1. W2 cannot claim M2 while M1 is active (deferred or running).
        d1_res = await team.lease(w1.session_token, max_items=2)
        assert [d.message.id for d in d1_res.deliveries] == [m1["message"]["id"]]
        old_lease_id = d1_res.deliveries[0].lease_id

        assert (await team.lease(w2.session_token, max_items=2)).deliveries == []

        # Renewing keeps M1 at the head (same as deferred reply keeping head).
        await asyncio.sleep(0.12)
        await team.renew(w1.session_token, old_lease_id)
        assert (await team.lease(w2.session_token, max_items=2)).deliveries == []

        # Let M1 lease expire without renewing -> W2 reclaims M1 (attempt=2), NOT M2!
        await asyncio.sleep(0.32)
        d2_res = await team.lease(w2.session_token, max_items=2)
        assert [d.message.id for d in d2_res.deliveries] == [m1["message"]["id"]]
        assert d2_res.deliveries[0].attempt == 2
        new_lease_id = d2_res.deliveries[0].lease_id

        # Fenced old lease on W1 cannot renew, complete, or reply!
        with pytest.raises(TeamError) as exc_renew:
            await team.renew(w1.session_token, old_lease_id)
        assert exc_renew.value.code == "lease_expired"

        with pytest.raises(TeamError) as exc_reply:
            await _reply(team, w1.session_token, old_lease_id, "stale")
        assert exc_reply.value.code == "lease_expired"

        with pytest.raises(TeamError) as exc_complete:
            await team.complete(w1.session_token, old_lease_id)
        assert exc_complete.value.code == "lease_expired"

        # W2 disconnects -> M1 returns to head (attempt=3) ahead of M2.
        await team.disconnect(w2.session_token)
        d3_res = await team.lease(w1.session_token, max_items=2)
        assert [d.message.id for d in d3_res.deliveries] == [m1["message"]["id"]]
        assert d3_res.deliveries[0].attempt == 3
        assert d3_res.deliveries[0].lease_id != new_lease_id

        # Finish M1 -> M2 promotes with previous_message_id == M1.id.
        await _reply(team, w1.session_token, d3_res.deliveries[0].lease_id, "M1-ok")
        d4_res = await team.lease(w1.session_token, max_items=2)
        assert [d.message.id for d in d4_res.deliveries] == [m2["message"]["id"]]
        assert d4_res.deliveries[0].previous_message_id == m1["message"]["id"]
    finally:
        await team.stop()


async def test_ticket_expiry_promotes_head_and_marks_tail_gap(runtime_store):
    team = await _make_team(runtime_store, lease_ttl_seconds=1.0)
    try:
        sender = await team.join(
            name="sender", agent_did=make_did("sender"), profile=profile()
        )
        worker = await team.join(
            name="worker",
            agent_did=make_did("worker"),
            profile=profile(),
            max_in_flight=2,
            stateful_threads=True,
        )

        # Case 1: Head expires -> successor promoted with previous_message_id omitted.
        tid1 = str(uuid.uuid4())
        m1 = await _send_req(
            team,
            sender.session_token,
            "worker",
            "M1",
            thread_id=tid1,
            deadline_seconds=0.18,
        )
        m2 = await _send_req(
            team,
            sender.session_token,
            "worker",
            "M2",
            thread_id=tid1,
            deadline_seconds=10.0,
        )
        await asyncio.sleep(0.32)
        leased = await team.lease(worker.session_token, max_items=2)
        assert [d.message.id for d in leased.deliveries] == [m2["message"]["id"]]
        assert leased.deliveries[0].previous_message_id is None
        t1 = await team.get_result(sender.session_token, m1["message"]["id"])
        assert t1.state == "expired"
        await _reply(team, worker.session_token, leased.deliveries[0].lease_id, "M2-ok")

        # Case 2: Tail item expires while head is running -> discontinuity omits previous_message_id on M5.
        tid2 = str(uuid.uuid4())
        h1 = await _send_req(
            team,
            sender.session_token,
            "worker",
            "H1",
            thread_id=tid2,
            deadline_seconds=10.0,
        )
        h1_lease = (await team.lease(worker.session_token, max_items=1)).deliveries[0]
        assert h1_lease.message.id == h1["message"]["id"]

        h2_exp = await _send_req(
            team,
            sender.session_token,
            "worker",
            "H2-exp",
            thread_id=tid2,
            deadline_seconds=0.18,
        )
        h3 = await _send_req(
            team,
            sender.session_token,
            "worker",
            "H3",
            thread_id=tid2,
            deadline_seconds=10.0,
        )
        await asyncio.sleep(0.32)
        t_exp = await team.get_result(sender.session_token, h2_exp["message"]["id"])
        assert t_exp.state == "expired"

        # Finish H1 -> H3 promotes without previous_message_id because H2 expired between them.
        await _reply(team, worker.session_token, h1_lease.lease_id, "H1-ok")
        h3_lease = (await team.lease(worker.session_token, max_items=1)).deliveries[0]
        assert h3_lease.message.id == h3["message"]["id"]
        assert h3_lease.previous_message_id is None
    finally:
        await team.stop()


async def test_separated_ticket_expiries_omit_previous_message_id(runtime_store):
    """Two non-adjacent tail expiries must omit predecessor evidence for each successor."""
    team = await _make_team(
        runtime_store, lease_ttl_seconds=5.0, sweep_interval_seconds=0.05
    )
    try:
        sender = await team.join(
            name="sender", agent_did=make_did("sender"), profile=profile()
        )
        worker = await team.join(
            name="worker",
            agent_did=make_did("worker"),
            profile=profile(),
            max_in_flight=1,
            stateful_threads=True,
        )
        tid = str(uuid.uuid4())
        h1 = await _send_req(team, sender.session_token, "worker", "H1", thread_id=tid)
        d1 = (await team.lease(worker.session_token, max_items=1)).deliveries[0]
        assert d1.message.id == h1["message"]["id"]

        h2 = await _send_req(
            team,
            sender.session_token,
            "worker",
            "H2",
            thread_id=tid,
            deadline_seconds=0.18,
        )
        h3 = await _send_req(team, sender.session_token, "worker", "H3", thread_id=tid)
        h4 = await _send_req(
            team,
            sender.session_token,
            "worker",
            "H4",
            thread_id=tid,
            deadline_seconds=0.18,
        )
        h5 = await _send_req(team, sender.session_token, "worker", "H5", thread_id=tid)

        await asyncio.sleep(0.35)
        t2 = await team.get_result(sender.session_token, h2["message"]["id"])
        t4 = await team.get_result(sender.session_token, h4["message"]["id"])
        assert t2.state == "expired"
        assert t4.state == "expired"

        await _reply(team, worker.session_token, d1.lease_id, "H1-ok")
        d3 = (await team.lease(worker.session_token, max_items=1)).deliveries[0]
        assert d3.message.id == h3["message"]["id"]
        assert d3.previous_message_id is None

        await _reply(team, worker.session_token, d3.lease_id, "H3-ok")
        d5 = (await team.lease(worker.session_token, max_items=1)).deliveries[0]
        assert d5.message.id == h5["message"]["id"]
        assert d5.previous_message_id is None

        await _reply(team, worker.session_token, d5.lease_id, "H5-ok")
        h6 = await _send_req(team, sender.session_token, "worker", "H6", thread_id=tid)
        d6 = (await team.lease(worker.session_token, max_items=1)).deliveries[0]
        assert d6.message.id == h6["message"]["id"]
        assert d6.previous_message_id == h5["message"]["id"]
    finally:
        await team.stop()


async def test_workers_take_ready_threads_in_order_without_affinity(runtime_store):
    team = await _make_team(runtime_store, lease_ttl_seconds=2.0)
    try:
        sender = await team.join(
            name="sender", agent_did=make_did("sender"), profile=profile()
        )
        did = make_did("locality-worker")
        w1 = await team.join(
            name="worker",
            agent_did=did,
            profile=profile(),
            max_in_flight=1,
            stateful_threads=True,
        )
        w2 = await team.join(
            name="worker",
            agent_did=did,
            profile=profile(),
            max_in_flight=1,
            stateful_threads=True,
        )

        t1 = str(uuid.uuid4())
        t2 = str(uuid.uuid4())
        await _send_req(team, sender.session_token, "worker", "T1-1", thread_id=t1)
        d1 = (await team.lease(w1.session_token, max_items=1)).deliveries[0]
        await _reply(team, w1.session_token, d1.lease_id, "ok")

        await _send_req(team, sender.session_token, "worker", "T2-1", thread_id=t2)
        d2 = (await team.lease(w2.session_token, max_items=1)).deliveries[0]
        await _reply(team, w2.session_token, d2.lease_id, "ok")

        # Enqueue T2-2 first, then T1-2. Ready-tail order is FIFO for both workers.
        m_t2_2 = await _send_req(
            team, sender.session_token, "worker", "T2-2", thread_id=t2
        )
        m_t1_2 = await _send_req(
            team, sender.session_token, "worker", "T1-2", thread_id=t1
        )

        # W1 handled T1 before, but T2 has waited longer.
        w1_pick = (await team.lease(w1.session_token, max_items=1)).deliveries[0]
        assert w1_pick.message.id == m_t2_2["message"]["id"]
        w2_pick = (await team.lease(w2.session_token, max_items=1)).deliveries[0]
        assert w2_pick.message.id == m_t1_2["message"]["id"]
        await _reply(team, w1.session_token, w1_pick.lease_id, "ok")
        await _reply(team, w2.session_token, w2_pick.lease_id, "ok")

        # W1 can immediately handle T1 again after W2 finished its previous turn.
        m_t1_3 = await _send_req(
            team, sender.session_token, "worker", "T1-3", thread_id=t1
        )
        immediate = (await team.lease(w1.session_token, max_items=1)).deliveries
        assert [d.message.id for d in immediate] == [m_t1_3["message"]["id"]]
    finally:
        await team.stop()


async def test_busy_thread_does_not_starve_older_ready_thread(runtime_store):
    """A single worker must not drain 24 follow-ups on A before an older ready Thread B."""
    team = await _make_team(runtime_store, lease_ttl_seconds=5.0)
    try:
        sender = await team.join(
            name="sender", agent_did=make_did("sender"), profile=profile()
        )
        worker = await team.join(
            name="worker",
            agent_did=make_did("worker"),
            profile=profile(),
            max_in_flight=1,
            stateful_threads=True,
        )
        thread_a = str(uuid.uuid4())
        thread_b = str(uuid.uuid4())
        a1 = await _send_req(
            team, sender.session_token, "worker", "A1", thread_id=thread_a
        )
        d1 = (await team.lease(worker.session_token, max_items=1)).deliveries[0]
        assert d1.message.id == a1["message"]["id"]
        await _reply(team, worker.session_token, d1.lease_id, "A1-ok")

        b1 = await _send_req(
            team, sender.session_token, "worker", "B1", thread_id=thread_b
        )
        a_followups = []
        for i in range(24):
            a_followups.append(
                await _send_req(
                    team,
                    sender.session_token,
                    "worker",
                    f"A{i + 2}",
                    thread_id=thread_a,
                )
            )

        seen: list[str] = []
        for _ in range(25):
            leased = (await team.lease(worker.session_token, max_items=1)).deliveries
            assert len(leased) == 1
            seen.append(str(leased[0].message.content))
            await _reply(team, worker.session_token, leased[0].lease_id, "ok")

        assert seen[0] == "B1"
        assert seen[1:] == [f"A{i + 2}" for i in range(24)]
        assert b1["message"]["id"] is not None
        assert a_followups[-1]["message"]["id"] is not None
    finally:
        await team.stop()


async def test_interrupted_transition_repair_and_bounded_expired_cleanup(runtime_store):
    team = await _make_team(
        runtime_store, lease_ttl_seconds=2.0, sweep_interval_seconds=60.0
    )
    try:
        sender = await team.join(
            name="sender", agent_did=make_did("sender"), profile=profile()
        )
        worker = await team.join(
            name="worker",
            agent_did=make_did("worker"),
            profile=profile(),
            max_in_flight=4,
            stateful_threads=True,
        )
        store = team._ensure_started()
        member = await team._get_member("worker")
        assert member is not None
        mid = str(member["membership_id"])

        # 1. Corrupt state: stale ready entry for nonexistent Thread + head_id=None with pending tq.
        ghost_tid = str(uuid.uuid4())
        await store.index_add(mailbox_mod.mailbox_ready_key(mid), 1.0, f"t:{ghost_tid}")

        repair_tid = str(uuid.uuid4())
        m_rep = await _send_req(
            team, sender.session_token, "worker", "repair-me", thread_id=repair_tid
        )
        t_key = mailbox_mod.thread_state_key(mid, repair_tid)
        t_doc = dict(await store.get(t_key))
        t_doc["head_id"] = None  # Simulate interrupted promotion!
        await store.put(t_key, t_doc)

        # Lease cleans ghost_tid and repairs + claims repair_tid!
        leased = await team.lease(worker.session_token, max_items=2)
        assert [d.message.id for d in leased.deliveries] == [m_rep["message"]["id"]]
        assert f"t:{ghost_tid}" not in await store.index_range(
            mailbox_mod.mailbox_ready_key(mid), max_score=float("inf")
        )
        await _reply(team, worker.session_token, leased.deliveries[0].lease_id, "ok")

        # 2. Bounded cleanup of expired heads: 24 expired items ahead of 1 live item.
        exp_tid = str(uuid.uuid4())
        for i in range(24):
            await _send_req(
                team,
                sender.session_token,
                "worker",
                f"exp-{i}",
                thread_id=exp_tid,
                deadline_seconds=0.12,
            )
        live_msg = await _send_req(
            team,
            sender.session_token,
            "worker",
            "live-after-expired",
            thread_id=exp_tid,
            deadline_seconds=10.0,
        )
        await asyncio.sleep(0.22)
        # First lease pass cleans at most EXPIRED_HEAD_CLEANUP_LIMIT (16) heads and returns boundedly.
        pass1 = await team.lease(worker.session_token, max_items=1)
        assert pass1.deliveries == []
        # Second lease pass cleans remaining 8 and claims live_msg!
        pass2 = await team.lease(worker.session_token, max_items=1)
        assert [d.message.id for d in pass2.deliveries] == [live_msg["message"]["id"]]
    finally:
        await team.stop()


async def test_multi_worker_hot_backlog_failover_and_expiry_reclamation(runtime_store):
    """Prove multi-worker hot blocked backlog, failover, and idle Thread cleanup on Memory & Redis."""
    team = await _make_team(
        runtime_store,
        lease_ttl_seconds=0.35,
        sweep_interval_seconds=0.1,
        max_mailbox_depth=500,
    )
    try:
        sender = await team.join(
            name="sender", agent_did=make_did("sender"), profile=profile()
        )
        w1 = await team.join(
            name="worker",
            agent_did=make_did("worker"),
            profile=profile(),
            max_in_flight=4,
            stateful_threads=True,
        )
        w2 = await team.join(
            name="worker",
            agent_did=make_did("worker"),
            profile=profile(),
            max_in_flight=4,
            stateful_threads=True,
        )
        store = team._ensure_started()
        member = await team._get_member("worker")
        assert member is not None
        mid = str(member["membership_id"])

        hot_tid = str(uuid.uuid4())
        hot_ids: list[str] = []
        for i in range(120):
            res = await _send_req(
                team, sender.session_token, "worker", f"hot-{i}", thread_id=hot_tid
            )
            hot_ids.append(res["message"]["id"])

        # W1 claims hot-0 and stalls (simulating worker crash/failover).
        d_hot0 = (await team.lease(w1.session_token, max_items=1)).deliveries
        assert [d.message.id for d in d_hot0] == [hot_ids[0]]

        # While 119 hot messages sit blocked behind hot-0, independent Threads lease immediately on W2!
        other_tids = [str(uuid.uuid4()) for _ in range(8)]
        other_ids = []
        for idx, tid in enumerate(other_tids):
            res = await _send_req(
                team, sender.session_token, "worker", f"indep-{idx}", thread_id=tid
            )
            other_ids.append(res["message"]["id"])

        w2_first = (await team.lease(w2.session_token, max_items=4)).deliveries
        assert len(w2_first) == 4
        assert all(d.message.thread_id in other_tids for d in w2_first)
        for d in w2_first:
            await _reply(team, w2.session_token, d.lease_id, f"done-{d.message.id}")

        w2_second = (await team.lease(w2.session_token, max_items=4)).deliveries
        assert len(w2_second) == 4
        assert {d.message.id for d in w2_first + w2_second} == set(other_ids)
        for d in w2_second:
            await _reply(team, w2.session_token, d.lease_id, f"done-{d.message.id}")

        # Wait for W1's hot-0 lease to expire; W2 takes over on retry (attempt=2) while W1's stale reply is fenced.
        await asyncio.sleep(0.45)
        w2_takeover = (await team.lease(w2.session_token, max_items=1)).deliveries
        assert len(w2_takeover) == 1
        assert w2_takeover[0].message.id == hot_ids[0]
        assert w2_takeover[0].attempt == 2
        with pytest.raises(TeamError) as stale_exc:
            await _reply(team, w1.session_token, d_hot0[0].lease_id, "stale")
        assert stale_exc.value.code == "lease_expired"

        # Complete hot-0 on W2 and verify hot-1 promotes with previous_message_id == hot_ids[0].
        await _reply(team, w2.session_token, w2_takeover[0].lease_id, "recovered-0")
        w2_hot1 = (await team.lease(w2.session_token, max_items=1)).deliveries
        assert len(w2_hot1) == 1
        assert w2_hot1[0].message.id == hot_ids[1]
        assert w2_hot1[0].previous_message_id == hot_ids[0]
        await _reply(team, w2.session_token, w2_hot1[0].lease_id, "recovered-1")

        # Idle Thread state for completed independent Threads is reclaimed by expiry sweep!
        due_threads = await store.index_range(
            "expiry:mailbox_threads", max_score=float("inf")
        )
        assert len(due_threads) >= len(other_tids)
        for entry in due_threads:
            await mailbox_mod.reclaim_idle_thread_state(store, entry)
        for tid in other_tids:
            assert await store.get(mailbox_mod.thread_state_key(mid, tid)) is None
        # Active hot_tid still has remaining queued messages and MUST NOT be reclaimed!
        assert await store.get(mailbox_mod.thread_state_key(mid, hot_tid)) is not None
    finally:
        await team.stop()


async def _run_real_send_scale(
    team: Team,
    *,
    n_independent: int,
    hot_tail: int,
    n_expire: int,
    claim_limit: int,
) -> dict[str, float]:
    """Send, lease, reply, expire, and reclaim through the public Runtime API."""
    sender = await team.join(
        name="sender", agent_did=make_did("scale-sender"), profile=profile()
    )
    worker_did = make_did("scale-worker")
    w1 = await team.join(
        name="worker",
        agent_did=worker_did,
        profile=profile(),
        max_in_flight=50,
        stateful_threads=True,
    )
    w2 = await team.join(
        name="worker",
        agent_did=worker_did,
        profile=profile(),
        max_in_flight=50,
        stateful_threads=True,
    )
    store = team._ensure_started()
    member = await team._get_member("worker")
    assert member is not None
    mid = str(member["membership_id"])

    hot_tid = str(uuid.uuid4())
    hot_head = await _send_req(
        team,
        sender.session_token,
        "worker",
        "hot-0",
        thread_id=hot_tid,
        deadline_seconds=max(600.0, team.lease_ttl_seconds),
    )
    hot_lease = (await team.lease(w1.session_token, max_items=1)).deliveries[0]
    assert hot_lease.message.id == hot_head["message"]["id"]
    for i in range(hot_tail):
        await _send_req(
            team,
            sender.session_token,
            "worker",
            f"hot-{i + 1}",
            thread_id=hot_tid,
            deadline_seconds=max(600.0, team.lease_ttl_seconds),
        )

    live_ids: list[str] = []
    for i in range(n_independent):
        tid = str(uuid.uuid4())
        res = await _send_req(
            team,
            sender.session_token,
            "worker",
            f"indep-{i}",
            thread_id=tid,
            deadline_seconds=max(600.0, team.lease_ttl_seconds),
        )
        live_ids.append(res["message"]["id"])

    total = 1 + hot_tail + n_independent
    assert await mailbox_mod.depth(store, member["address"]) == total
    ready_card = await store.index_card(mailbox_mod.mailbox_ready_key(mid))
    assert ready_card == n_independent + 1

    baseline_tasks = len(asyncio.all_tasks())
    t0 = time.perf_counter()
    now_dt = team._now_pair()[0]
    entries = await mailbox_mod.stateful_ready_entries(
        store, mid, now_dt, limit=claim_limit
    )
    select_ms = (time.perf_counter() - t0) * 1000.0
    assert f"t:{hot_tid}" not in entries
    assert len(entries) == min(claim_limit, len(live_ids))
    task_count = len(asyncio.all_tasks())
    assert task_count <= baseline_tasks + 2

    remaining = set(live_ids)
    stalled = 0
    while remaining:
        progress = False
        for token in (w2.session_token, w1.session_token):
            if not remaining:
                break
            leased = (
                await team.lease(token, max_items=min(50, len(remaining)))
            ).deliveries
            for delivery in leased:
                assert delivery.message.id in remaining
                remaining.remove(delivery.message.id)
                await _reply(team, token, delivery.lease_id, "ok")
                progress = True
        if progress:
            stalled = 0
        else:
            stalled += 1
            if stalled > 50:
                raise AssertionError(
                    f"lease stalled with {len(remaining)} independent Threads remaining"
                )
            await asyncio.sleep(0.05)

    expire_ids: list[str] = []
    for i in range(n_expire):
        tid = str(uuid.uuid4())
        res = await _send_req(
            team,
            sender.session_token,
            "worker",
            f"exp-{i}",
            thread_id=tid,
            deadline_seconds=0.2,
        )
        expire_ids.append(res["message"]["id"])
    await asyncio.sleep(0.4)
    for msg_id in expire_ids:
        ticket = await team.get_result(sender.session_token, msg_id)
        assert ticket.state == "expired"

    due_threads = await store.index_range(
        "expiry:mailbox_threads", max_score=float("inf")
    )
    assert len(due_threads) >= n_independent
    for entry in due_threads:
        await mailbox_mod.reclaim_idle_thread_state(store, entry)
    remaining_threads = await store.set_members(
        mailbox_mod.mailbox_threads_set_key(mid)
    )
    assert set(remaining_threads) == {hot_tid}
    return {"select_ms": select_ms, "tasks": float(task_count)}


async def test_ready_selection_with_real_sends_hot_backlog_and_reclaim(runtime_store):
    """Always-on real-send bounds: independent Threads, a hot backlog, expiry, reclaim."""
    team = await _make_team(
        runtime_store,
        lease_ttl_seconds=30.0,
        # get_result expires these Tickets synchronously. A concurrent sweep
        # can close a Ticket just before adding its Thread to the expiry index.
        sweep_interval_seconds=60.0,
        replay_horizon_seconds=60.0,
        max_mailbox_depth=500,
        max_open_tickets=500,
    )
    try:
        stats = await _run_real_send_scale(
            team,
            n_independent=48,
            hot_tail=64,
            n_expire=8,
            claim_limit=16,
        )
        assert stats["select_ms"] < 500.0
        assert stats["tasks"] >= 1
    finally:
        await team.stop()
