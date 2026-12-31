"""Mailbox as a lease-based pull port.

A Mailbox is one logical queue per Agent Membership. Each item is its
own document. A time-ordered index makes enqueue constant work, depth a
cardinality, and claim a range of scores at or before now.

Memberships that opt into ``stateful_threads`` add an indexed eligible-head
layer scoped to ``(membership_id, thread_id)``. Total depth stays in
``mailbox:{address}:idx``, while ``mailbox:{membership_id}:ready`` holds at
most one entry per active Thread (plus unthreaded items) so claim work stays
bounded regardless of blocked tail length.

The four operations match a visibility-timeout queue:

- claim with a timeout
- extend that timeout
- acknowledge on complete or reply
- return on lease expiry or Session loss

Enqueue, claim, and acknowledge each commit their document and index
writes together. A Runtime send transition includes enqueue in a larger
apply so the item is not visible until the Message exists.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Optional

import agentconnect.team.expiry as expiry_mod
from agentconnect.team.codec import (
    format_timestamp,
    new_uuid,
    parse_timestamp,
    timestamp_score,
)
from agentconnect.team.retention import LIVE_MESSAGES_SET
from agentconnect.team.store.base import Store
from agentconnect.team.store.ops import (
    Cas,
    Delete,
    DeleteIfVersion,
    IndexAdd,
    IndexAddIfCardBelow,
    IndexRemove,
    Insert,
    Put,
    SetAdd,
    SetRemove,
    StoreOp,
)

LEASE_KEY_PREFIX = "lease:"
LEASES_SET = "leases"
EXPIRED_HEAD_CLEANUP_LIMIT = 16

EnqueueResult = Literal["ok", "busy", "duplicate"]


class LeaseFenced(Exception):
    """Raised when an ordered Mailbox transition is fenced by a newer owner."""


@dataclass(frozen=True)
class StatefulClaim:
    """Result of an atomic stateful Mailbox claim."""

    message: dict[str, Any]
    item: dict[str, Any]
    lease: dict[str, Any]
    previous_message_id: Optional[str]


def mailbox_index_key(address: str) -> str:
    """Return the sorted-index key for a Membership Mailbox."""
    return f"mailbox:{address}:idx"


def mailbox_item_key(address: str, message_id: str) -> str:
    """Return the per-item document key."""
    return f"mailbox:{address}:item:{message_id}"


def mailbox_ready_key(membership_id: str) -> str:
    """Return the eligible-head sorted-index key for a stateful Membership."""
    return f"mailbox:{membership_id}:ready"


def mailbox_threads_set_key(membership_id: str) -> str:
    """Return the set of Thread ids with retained queue state for a Membership."""
    return f"mailbox:{membership_id}:threads"


def thread_state_key(membership_id: str, thread_id: str) -> str:
    """Return the O(1) per-Thread queue state document key."""
    return f"mailbox:{membership_id}:t:{thread_id}"


def thread_queue_key(membership_id: str, thread_id: str) -> str:
    """Return the seq-ordered pending Message index key for one Thread."""
    return f"mailbox:{membership_id}:tq:{thread_id}"


def ready_thread_member(thread_id: str) -> str:
    """Encode a Thread entry inside the eligible-head ready index."""
    return f"t:{thread_id}"


def ready_unthreaded_member(message_id: str) -> str:
    """Encode an unthreaded Message entry inside the eligible-head ready index."""
    return f"u:{message_id}"


def thread_expiry_member(membership_id: str, thread_id: str) -> str:
    """Encode a ``(membership_id, thread_id)`` pair for idle state cleanup."""
    return f"{membership_id}|{thread_id}"


def lease_key(lease_id: str) -> str:
    """Return the store key for a Delivery lease record."""
    return f"{LEASE_KEY_PREFIX}{lease_id}"


def score_of(timestamp: str) -> float:
    """Return a sortable score for a Runtime timestamp."""
    return timestamp_score(timestamp)


def new_item(
    message_id: str,
    now_ts: str,
    *,
    membership_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    seq: Optional[int] = None,
    stateful_threads: bool = False,
) -> dict[str, Any]:
    """Build a queued Mailbox item for ``message_id``."""
    item: dict[str, Any] = {
        "message_id": message_id,
        "enqueued_at": now_ts,
        "available_at": now_ts,
        "attempt": 0,
        "state": "queued",
        "lease_id": None,
        "lease_expires_at": None,
    }
    if stateful_threads and membership_id is not None:
        item["membership_id"] = membership_id
        item["stateful_threads"] = True
        if thread_id is not None:
            item["thread_id"] = thread_id
        if seq is not None:
            item["seq"] = seq
    return item


def enqueue_ops(
    address: str,
    message_id: str,
    now_ts: str,
    *,
    max_depth: int,
) -> list[StoreOp]:
    """Return the writes that enqueue ``message_id`` if depth allows."""
    return [
        Insert(mailbox_item_key(address, message_id), new_item(message_id, now_ts)),
        IndexAddIfCardBelow(
            mailbox_index_key(address),
            score_of(now_ts),
            message_id,
            max_depth,
        ),
        SetAdd(LIVE_MESSAGES_SET, message_id),
    ]


async def plan_enqueue_ops(
    store: Store,
    address: str,
    message_id: str,
    now_ts: str,
    *,
    max_depth: int,
    membership_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    seq: Optional[int] = None,
    stateful_threads: bool = False,
) -> list[StoreOp]:
    """Return the writes that enqueue ``message_id`` for stateless or stateful mode."""
    if not stateful_threads or membership_id is None:
        return enqueue_ops(address, message_id, now_ts, max_depth=max_depth)

    item = new_item(
        message_id,
        now_ts,
        membership_id=membership_id,
        thread_id=thread_id,
        seq=seq,
        stateful_threads=True,
    )
    ops: list[StoreOp] = [
        Insert(mailbox_item_key(address, message_id), item),
        IndexAddIfCardBelow(
            mailbox_index_key(address),
            score_of(now_ts),
            message_id,
            max_depth,
        ),
        SetAdd(LIVE_MESSAGES_SET, message_id),
    ]
    ready_key = mailbox_ready_key(membership_id)
    if thread_id is None:
        ops.append(
            IndexAdd(ready_key, score_of(now_ts), ready_unthreaded_member(message_id))
        )
        return ops

    if seq is None:
        raise ValueError("threaded stateful enqueue requires seq")
    t_key = thread_state_key(membership_id, thread_id)
    tq_key = thread_queue_key(membership_id, thread_id)
    t_record = await store.get_record(t_key)
    ops.append(IndexAdd(tq_key, float(seq), message_id))
    ops.append(
        IndexRemove(
            expiry_mod.MAILBOX_THREADS,
            thread_expiry_member(membership_id, thread_id),
        )
    )
    if t_record is None:
        state: dict[str, Any] = {
            "head_id": message_id,
            "lease_id": None,
            "lease_expires_at": None,
            "last_finalized_id": None,
            "discontinuous": False,
            "updated_at": now_ts,
        }
        ops.append(Insert(t_key, state))
        ops.append(SetAdd(mailbox_threads_set_key(membership_id), thread_id))
        ops.append(
            IndexAdd(ready_key, score_of(now_ts), ready_thread_member(thread_id))
        )
        return ops

    state = dict(t_record.value)
    state["updated_at"] = now_ts
    if state.get("head_id") is None:
        existing_tq = await store.index_range(tq_key, max_score=float("inf"), limit=1)
        state["head_id"] = existing_tq[0] if existing_tq else message_id
        state["lease_id"] = None
        state["lease_expires_at"] = None
        ops.append(Cas(t_key, t_record.version, state))
        ops.append(
            IndexAdd(ready_key, score_of(now_ts), ready_thread_member(thread_id))
        )
    else:
        ops.append(Cas(t_key, t_record.version, state))
    return ops


async def enqueue(
    store: Store,
    address: str,
    message_id: str,
    now_ts: str,
    *,
    max_depth: int,
) -> EnqueueResult:
    """Insert one Mailbox item. ``busy`` when depth would pass ``max_depth``."""
    result = await store.apply(
        enqueue_ops(address, message_id, now_ts, max_depth=max_depth)
    )
    if result.ok:
        return "ok"
    if result.reason == "exists":
        return "duplicate"
    return "busy"


async def depth(store: Store, address: str) -> int:
    """Return queued plus leased item count."""
    return await store.index_card(mailbox_index_key(address))


async def has_ready(
    store: Store,
    address: str,
    now: datetime,
    *,
    membership_id: Optional[str] = None,
    stateful_threads: bool = False,
) -> bool:
    """Return True when at least one Mailbox item can be claimed now."""
    if stateful_threads and membership_id is not None:
        ready = await store.index_range(
            mailbox_ready_key(membership_id),
            max_score=now.timestamp(),
            limit=1,
        )
        return bool(ready)
    ready = await ready_ids(store, address, now, limit=1)
    return bool(ready)


async def ready_ids(store: Store, address: str, now: datetime, limit: int) -> list[str]:
    """Return Message ids whose visibility timeout has elapsed, oldest first."""
    if limit <= 0:
        return []
    return await store.index_range(
        mailbox_index_key(address),
        max_score=now.timestamp(),
        limit=limit,
    )


async def stateful_ready_entries(
    store: Store,
    membership_id: str,
    now: datetime,
    *,
    limit: int,
) -> list[str]:
    """Return eligible ready entries (``t:{thread_id}`` / ``u:{msg_id}``), oldest first."""
    if limit <= 0:
        return []
    return await store.index_range(
        mailbox_ready_key(membership_id),
        max_score=now.timestamp(),
        limit=limit,
    )


async def claim(
    store: Store,
    address: str,
    message_id: str,
    lease_id: str,
    expires_at: str,
    now: datetime,
    now_ts: str,
) -> Optional[dict[str, Any]]:
    """Take exclusive handling of one item. None if another claimer won.

    An expired leased item is recovered: ``attempt`` rises and a new
    lease replaces the old one.
    """
    item_key = mailbox_item_key(address, message_id)
    record = await store.get_record(item_key)
    if record is None:
        await store.index_remove(mailbox_index_key(address), message_id)
        return None
    item = dict(record.value)
    if item.get("state") == "leased":
        expires = item.get("lease_expires_at")
        if expires is not None and parse_timestamp(expires) > now:
            return None
    attempt = int(item.get("attempt") or 0) + 1
    item["state"] = "leased"
    item["attempt"] = attempt
    item["lease_id"] = lease_id
    item["lease_expires_at"] = expires_at
    item["available_at"] = expires_at
    result = await store.apply(
        [
            Cas(item_key, record.version, item),
            IndexAdd(mailbox_index_key(address), score_of(expires_at), message_id),
        ]
    )
    if not result.ok:
        return None
    del now_ts
    return item


async def _deactivate_stale_leases_ops(
    store: Store,
    lease_ids: set[str],
    *,
    retain_until: str,
) -> list[StoreOp]:
    ops: list[StoreOp] = []
    for old_id in lease_ids:
        old_record = await get_lease(store, old_id)
        if old_record is not None:
            ops.extend(deactivate_lease_ops(old_record, retain_until=retain_until))
        else:
            ops.extend(
                [
                    SetRemove(LEASES_SET, old_id),
                    IndexRemove(expiry_mod.LEASES, old_id),
                ]
            )
    return ops


async def claim_stateful_unthreaded(
    store: Store,
    *,
    address: str,
    membership_id: str,
    membership_name: str,
    message_id: str,
    session_token: str,
    instance_id: str,
    now: datetime,
    now_ts: str,
    retain_until: str,
    inspect_message: Callable[
        [str], Awaitable[tuple[Optional[dict[str, Any]], Optional[datetime]]]
    ],
) -> Optional[StatefulClaim]:
    """Atomically claim one unthreaded item from a stateful Membership."""
    ready_key = mailbox_ready_key(membership_id)
    ready_member = ready_unthreaded_member(message_id)
    item_key = mailbox_item_key(address, message_id)
    for _ in range(4):
        item_record = await store.get_record(item_key)
        if item_record is None:
            await store.apply(
                [
                    IndexRemove(mailbox_index_key(address), message_id),
                    IndexRemove(ready_key, ready_member),
                    SetRemove(LIVE_MESSAGES_SET, message_id),
                ]
            )
            return None

        item = dict(item_record.value)
        if item.get("state") == "leased":
            exp = item.get("lease_expires_at")
            old_lid = item.get("lease_id")
            if (
                exp is not None
                and parse_timestamp(exp) > now
                and isinstance(old_lid, str)
            ):
                old_lease = await get_lease(store, old_lid)
                if old_lease is not None and lease_is_active(old_lease, now):
                    await store.index_add(ready_key, score_of(exp), ready_member)
                    return None

        message, lease_until = await inspect_message(message_id)
        if message is None or lease_until is None or lease_until <= now:
            await drop_item(
                store, address, message_id, now_ts=now_ts, retain_until=retain_until
            )
            return None

        lease_id = new_lease_id()
        expires_at = format_timestamp(lease_until)
        attempt = int(item.get("attempt") or 0) + 1
        old_ids = {
            lid
            for lid in (item.get("lease_id"),)
            if isinstance(lid, str) and lid != lease_id
        }
        old_ops = await _deactivate_stale_leases_ops(
            store, old_ids, retain_until=retain_until
        )
        item["state"] = "leased"
        item["attempt"] = attempt
        item["lease_id"] = lease_id
        item["lease_expires_at"] = expires_at
        item["available_at"] = expires_at
        lease_rec, lease_ops = put_lease_ops(
            lease_id=lease_id,
            message_id=message_id,
            address=address,
            session_token=session_token,
            membership_name=membership_name,
            attempt=attempt,
            expires_at=expires_at,
            membership_id=membership_id,
            thread_id=None,
            instance_id=instance_id,
            stateful_threads=True,
        )
        ops: list[StoreOp] = [
            Cas(item_key, item_record.version, item),
            IndexAdd(mailbox_index_key(address), score_of(expires_at), message_id),
            IndexAdd(ready_key, score_of(expires_at), ready_member),
            *lease_ops,
            *old_ops,
        ]
        applied = await store.apply(ops)
        if applied.ok:
            return StatefulClaim(
                message=message,
                item=item,
                lease=lease_rec,
                previous_message_id=None,
            )
        if applied.reason != "cas":
            return None
    return None


async def claim_stateful_thread(
    store: Store,
    *,
    address: str,
    membership_id: str,
    membership_name: str,
    thread_id: str,
    session_token: str,
    instance_id: str,
    now: datetime,
    now_ts: str,
    retain_until: str,
    inspect_message: Callable[
        [str], Awaitable[tuple[Optional[dict[str, Any]], Optional[datetime]]]
    ],
) -> Optional[StatefulClaim]:
    """Atomically claim the eligible head of one Thread in a stateful Membership.

    Performs bounded cleanup of dead or expired heads and repairs interrupted
    transitions without scanning blocked tails.
    """
    ready_key = mailbox_ready_key(membership_id)
    ready_member = ready_thread_member(thread_id)
    t_key = thread_state_key(membership_id, thread_id)
    tq_key = thread_queue_key(membership_id, thread_id)
    cleaned = 0
    cas_retries = 0

    while cleaned < EXPIRED_HEAD_CLEANUP_LIMIT:
        t_record = await store.get_record(t_key)
        if t_record is None:
            await store.index_remove(ready_key, ready_member)
            return None
        t_state = dict(t_record.value)
        head_id = t_state.get("head_id")
        if not isinstance(head_id, str):
            tq_head = await store.index_range(tq_key, max_score=float("inf"), limit=1)
            if not tq_head:
                await store.index_remove(ready_key, ready_member)
                return None
            head_id = tq_head[0]

        t_lease_id = t_state.get("lease_id")
        t_lease_exp = t_state.get("lease_expires_at")
        if (
            isinstance(t_lease_id, str)
            and isinstance(t_lease_exp, str)
            and parse_timestamp(t_lease_exp) > now
        ):
            existing_lease = await get_lease(store, t_lease_id)
            item_check = await store.get_record(mailbox_item_key(address, head_id))
            if (
                existing_lease is not None
                and lease_is_active(existing_lease, now)
                and item_check is not None
                and item_check.value.get("lease_id") == t_lease_id
            ):
                await store.index_add(ready_key, score_of(t_lease_exp), ready_member)
                return None

        item_key = mailbox_item_key(address, head_id)
        item_record = await store.get_record(item_key)
        message, lease_until = (
            await inspect_message(head_id) if item_record is not None else (None, None)
        )

        if (
            item_record is None
            or message is None
            or lease_until is None
            or lease_until <= now
        ):
            # inspect_message may already have expired and dropped head_id via drop_item.
            refreshed = await store.get_record(t_key)
            if refreshed is None:
                await store.index_remove(ready_key, ready_member)
                return None
            if refreshed.value.get("head_id") != head_id:
                cleaned += 1
                if refreshed.value.get("head_id") is None:
                    return None
                continue
            t_record = refreshed
            t_state = dict(t_record.value)
            item_record = await store.get_record(item_key)
            # Pop the dead or expired head and promote its successor.
            next_ids = await store.index_range(tq_key, max_score=float("inf"), limit=2)
            successor = next((x for x in next_ids if x != head_id), None)
            old_ids: set[str] = set()
            if isinstance(t_lease_id, str):
                old_ids.add(t_lease_id)
            if item_record is not None:
                item_lid = item_record.value.get("lease_id")
                if isinstance(item_lid, str):
                    old_ids.add(item_lid)
            old_ops = await _deactivate_stale_leases_ops(
                store, old_ids, retain_until=retain_until
            )
            t_state["head_id"] = successor
            t_state["lease_id"] = None
            t_state["lease_expires_at"] = None
            t_state["last_finalized_id"] = None
            t_state["discontinuous"] = True
            t_state["updated_at"] = now_ts
            drop_ops: list[StoreOp] = [
                IndexRemove(mailbox_index_key(address), head_id),
                IndexRemove(tq_key, head_id),
                SetRemove(LIVE_MESSAGES_SET, head_id),
                Cas(t_key, t_record.version, t_state),
                *old_ops,
            ]
            if item_record is not None:
                drop_ops.insert(0, DeleteIfVersion(item_key, item_record.version))
            if successor is not None:
                drop_ops.append(IndexAdd(ready_key, score_of(now_ts), ready_member))
            else:
                drop_ops.append(IndexRemove(ready_key, ready_member))
                drop_ops.append(
                    IndexAdd(
                        expiry_mod.MAILBOX_THREADS,
                        score_of(retain_until),
                        thread_expiry_member(membership_id, thread_id),
                    )
                )
            popped = await store.apply(drop_ops)
            if not popped.ok:
                if popped.reason == "cas":
                    cleaned += 1
                    continue
                return None
            cleaned += 1
            if successor is None:
                return None
            continue

        item = dict(item_record.value)
        if item.get("state") == "leased":
            item_exp = item.get("lease_expires_at")
            item_lid = item.get("lease_id")
            if (
                isinstance(item_exp, str)
                and parse_timestamp(item_exp) > now
                and isinstance(item_lid, str)
            ):
                active_lease = await get_lease(store, item_lid)
                if active_lease is not None and lease_is_active(active_lease, now):
                    await store.index_add(ready_key, score_of(item_exp), ready_member)
                    return None

        prev_id = t_state.get("last_finalized_id")
        if t_state.get("discontinuous") is True or not isinstance(prev_id, str):
            prev_id = None

        lease_id = new_lease_id()
        expires_at = format_timestamp(lease_until)
        attempt = int(item.get("attempt") or 0) + 1
        old_ids = {
            lid
            for lid in (item.get("lease_id"), t_lease_id)
            if isinstance(lid, str) and lid != lease_id
        }
        old_ops = await _deactivate_stale_leases_ops(
            store, old_ids, retain_until=retain_until
        )
        item["state"] = "leased"
        item["attempt"] = attempt
        item["lease_id"] = lease_id
        item["lease_expires_at"] = expires_at
        item["available_at"] = expires_at

        t_state["head_id"] = head_id
        t_state["lease_id"] = lease_id
        t_state["lease_expires_at"] = expires_at
        t_state["updated_at"] = now_ts

        lease_rec, lease_ops = put_lease_ops(
            lease_id=lease_id,
            message_id=head_id,
            address=address,
            session_token=session_token,
            membership_name=membership_name,
            attempt=attempt,
            expires_at=expires_at,
            membership_id=membership_id,
            thread_id=thread_id,
            instance_id=instance_id,
            stateful_threads=True,
        )
        ops: list[StoreOp] = [
            Cas(t_key, t_record.version, t_state),
            Cas(item_key, item_record.version, item),
            IndexAdd(mailbox_index_key(address), score_of(expires_at), head_id),
            IndexAdd(ready_key, score_of(expires_at), ready_member),
            *lease_ops,
            *old_ops,
        ]
        applied = await store.apply(ops)
        if not applied.ok:
            if applied.reason == "cas" and cas_retries < 4:
                cas_retries += 1
                continue
            return None
        return StatefulClaim(
            message=message,
            item=item,
            lease=lease_rec,
            previous_message_id=prev_id,
        )

    return None


async def renew(
    store: Store,
    *,
    address: str,
    message_id: str,
    lease_id: str,
    expires_at: str,
) -> Optional[dict[str, Any]]:
    """Extend an active lease's visibility timeout and expiry index.

    Returns the updated lease record, or None when the lease is no
    longer the active holder of that Mailbox item.
    """
    item_key = mailbox_item_key(address, message_id)
    lkey = lease_key(lease_id)
    while True:
        item_record = await store.get_record(item_key)
        lease_record = await store.get_record(lkey)
        if item_record is None or lease_record is None:
            return None
        item = dict(item_record.value)
        lease = dict(lease_record.value)
        if item.get("lease_id") != lease_id or item.get("state") != "leased":
            return None
        if not lease.get("active"):
            return None
        item["lease_expires_at"] = expires_at
        item["available_at"] = expires_at
        lease["expires_at"] = expires_at
        ops: list[StoreOp] = [
            Cas(item_key, item_record.version, item),
            Cas(lkey, lease_record.version, lease),
            IndexAdd(mailbox_index_key(address), score_of(expires_at), message_id),
            IndexAdd(expiry_mod.LEASES, score_of(expires_at), lease_id),
        ]
        if item.get("stateful_threads") and isinstance(item.get("membership_id"), str):
            mid = str(item["membership_id"])
            thread_id = item.get("thread_id")
            if isinstance(thread_id, str):
                t_key = thread_state_key(mid, thread_id)
                t_record = await store.get_record(t_key)
                if t_record is None:
                    return None
                t_state = dict(t_record.value)
                if (
                    t_state.get("head_id") != message_id
                    or t_state.get("lease_id") != lease_id
                ):
                    return None
                t_state["lease_expires_at"] = expires_at
                ops.append(Cas(t_key, t_record.version, t_state))
                ops.append(
                    IndexAdd(
                        mailbox_ready_key(mid),
                        score_of(expires_at),
                        ready_thread_member(thread_id),
                    )
                )
            else:
                ops.append(
                    IndexAdd(
                        mailbox_ready_key(mid),
                        score_of(expires_at),
                        ready_unthreaded_member(message_id),
                    )
                )
        result = await store.apply(ops)
        if result.ok:
            return lease
        if result.reason != "cas":
            return None


def acknowledge_ops(address: str, message_id: str, version: int) -> list[StoreOp]:
    """Return the writes that drop a Mailbox item after complete or reply."""
    return [
        DeleteIfVersion(mailbox_item_key(address, message_id), version),
        IndexRemove(mailbox_index_key(address), message_id),
        SetRemove(LIVE_MESSAGES_SET, message_id),
    ]


async def plan_acknowledge_ops(
    store: Store,
    *,
    address: str,
    message_id: str,
    version: int,
    lease: dict[str, Any],
    now_ts: str,
    retain_until: str,
) -> tuple[list[StoreOp], bool]:
    """Return acknowledgement writes and whether a successor head was promoted."""
    ops = acknowledge_ops(address, message_id, version)
    if not lease.get("stateful_threads"):
        return ops, False

    mid = lease.get("membership_id")
    if not isinstance(mid, str) or not mid:
        raise LeaseFenced("Delivery lease is missing Membership identity")
    lease_id = str(lease["lease_id"])
    thread_id = lease.get("thread_id")
    ready_key = mailbox_ready_key(mid)
    if not isinstance(thread_id, str):
        ops.append(IndexRemove(ready_key, ready_unthreaded_member(message_id)))
        return ops, False

    t_key = thread_state_key(mid, thread_id)
    tq_key = thread_queue_key(mid, thread_id)
    t_record = await store.get_record(t_key)
    if t_record is None:
        raise LeaseFenced("Delivery lease is no longer active")
    t_state = dict(t_record.value)
    if t_state.get("head_id") != message_id or t_state.get("lease_id") != lease_id:
        raise LeaseFenced("Delivery lease is no longer active")

    next_ids = await store.index_range(tq_key, max_score=float("inf"), limit=2)
    successor = next((x for x in next_ids if x != message_id), None)

    t_state["head_id"] = successor
    t_state["lease_id"] = None
    t_state["lease_expires_at"] = None
    t_state["last_finalized_id"] = message_id
    if successor is None:
        t_state["discontinuous"] = False
    t_state["updated_at"] = now_ts

    ops.append(IndexRemove(tq_key, message_id))
    ops.append(Cas(t_key, t_record.version, t_state))
    if successor is not None:
        ops.append(
            IndexAdd(ready_key, score_of(now_ts), ready_thread_member(thread_id))
        )
        ops.append(
            IndexRemove(
                expiry_mod.MAILBOX_THREADS, thread_expiry_member(mid, thread_id)
            )
        )
        return ops, True

    ops.append(IndexRemove(ready_key, ready_thread_member(thread_id)))
    ops.append(
        IndexAdd(
            expiry_mod.MAILBOX_THREADS,
            score_of(retain_until),
            thread_expiry_member(mid, thread_id),
        )
    )
    return ops, False


async def acknowledge(
    store: Store, address: str, message_id: str, lease_id: Optional[str] = None
) -> bool:
    """Remove a claimed item after complete or reply."""
    item_key = mailbox_item_key(address, message_id)
    record = await store.get_record(item_key)
    if record is None:
        await store.index_remove(mailbox_index_key(address), message_id)
        return False
    item = record.value
    if lease_id is not None and item.get("lease_id") not in {lease_id, None}:
        return False
    result = await store.apply(acknowledge_ops(address, message_id, record.version))
    return result.ok


async def return_item(
    store: Store,
    address: str,
    message_id: str,
    lease_id: str,
    now_ts: str,
) -> bool:
    """Return a leased item to the ready set after expiry or Session loss."""
    item_key = mailbox_item_key(address, message_id)
    while True:
        record = await store.get_record(item_key)
        if record is None:
            await store.index_remove(mailbox_index_key(address), message_id)
            return False
        item = dict(record.value)
        if item.get("lease_id") != lease_id:
            return False
        old_expires = item.get("lease_expires_at")
        stateful_ready_ts = (
            str(old_expires)
            if isinstance(old_expires, str)
            and score_of(old_expires) <= score_of(now_ts)
            else now_ts
        )
        item["state"] = "queued"
        item["available_at"] = now_ts
        item["lease_id"] = None
        item["lease_expires_at"] = None
        ops: list[StoreOp] = [
            Cas(item_key, record.version, item),
            IndexAdd(mailbox_index_key(address), score_of(now_ts), message_id),
        ]
        if item.get("stateful_threads") and isinstance(item.get("membership_id"), str):
            mid = str(item["membership_id"])
            thread_id = item.get("thread_id")
            if isinstance(thread_id, str):
                t_key = thread_state_key(mid, thread_id)
                t_record = await store.get_record(t_key)
                if t_record is None:
                    return False
                t_state = dict(t_record.value)
                if (
                    t_state.get("head_id") != message_id
                    or t_state.get("lease_id") != lease_id
                ):
                    return False
                t_state["lease_id"] = None
                t_state["lease_expires_at"] = None
                t_state["updated_at"] = now_ts
                ops.append(Cas(t_key, t_record.version, t_state))
                ops.append(
                    IndexAdd(
                        mailbox_ready_key(mid),
                        score_of(stateful_ready_ts),
                        ready_thread_member(thread_id),
                    )
                )
            else:
                ops.append(
                    IndexAdd(
                        mailbox_ready_key(mid),
                        score_of(stateful_ready_ts),
                        ready_unthreaded_member(message_id),
                    )
                )
        result = await store.apply(ops)
        if result.ok:
            return True
        if result.reason != "cas":
            return False


async def drop_item(
    store: Store,
    address: str,
    message_id: str,
    *,
    now_ts: Optional[str] = None,
    retain_until: Optional[str] = None,
) -> bool:
    """Remove an item without requiring an active lease. Used on Ticket expiry.

    Returns True when a successor head in a stateful Thread was promoted.
    """
    item_key = mailbox_item_key(address, message_id)
    while True:
        record = await store.get_record(item_key)
        if record is None:
            await store.apply(
                [
                    IndexRemove(mailbox_index_key(address), message_id),
                    SetRemove(LIVE_MESSAGES_SET, message_id),
                ]
            )
            return False
        item = dict(record.value)
        if not (
            item.get("stateful_threads") and isinstance(item.get("membership_id"), str)
        ):
            await store.apply(
                [
                    Delete(item_key),
                    IndexRemove(mailbox_index_key(address), message_id),
                    SetRemove(LIVE_MESSAGES_SET, message_id),
                ]
            )
            return False

        mid = str(item["membership_id"])
        thread_id = item.get("thread_id")
        ready_key = mailbox_ready_key(mid)
        ts = now_ts or str(item.get("enqueued_at") or "")
        until = retain_until or ts
        old_ids = {
            lid for lid in (item.get("lease_id"),) if isinstance(lid, str) and lid
        }
        old_ops = (
            await _deactivate_stale_leases_ops(store, old_ids, retain_until=until)
            if old_ids and until
            else []
        )

        if not isinstance(thread_id, str):
            applied = await store.apply(
                [
                    DeleteIfVersion(item_key, record.version),
                    IndexRemove(mailbox_index_key(address), message_id),
                    IndexRemove(ready_key, ready_unthreaded_member(message_id)),
                    SetRemove(LIVE_MESSAGES_SET, message_id),
                    *old_ops,
                ]
            )
            if applied.ok:
                return False
            if applied.reason != "cas":
                return False
            continue

        t_key = thread_state_key(mid, thread_id)
        tq_key = thread_queue_key(mid, thread_id)
        t_record = await store.get_record(t_key)
        if t_record is None:
            applied = await store.apply(
                [
                    DeleteIfVersion(item_key, record.version),
                    IndexRemove(mailbox_index_key(address), message_id),
                    IndexRemove(tq_key, message_id),
                    SetRemove(LIVE_MESSAGES_SET, message_id),
                    *old_ops,
                ]
            )
            if applied.ok or applied.reason != "cas":
                return False
            continue

        t_state = dict(t_record.value)
        if t_state.get("head_id") == message_id:
            next_ids = await store.index_range(tq_key, max_score=float("inf"), limit=2)
            successor = next((x for x in next_ids if x != message_id), None)
            t_lid = t_state.get("lease_id")
            if isinstance(t_lid, str) and t_lid not in old_ids and until:
                old_ops.extend(
                    await _deactivate_stale_leases_ops(
                        store, {t_lid}, retain_until=until
                    )
                )
            t_state["head_id"] = successor
            t_state["lease_id"] = None
            t_state["lease_expires_at"] = None
            t_state["last_finalized_id"] = None
            t_state["discontinuous"] = True
            if ts:
                t_state["updated_at"] = ts
            ops: list[StoreOp] = [
                DeleteIfVersion(item_key, record.version),
                IndexRemove(mailbox_index_key(address), message_id),
                IndexRemove(tq_key, message_id),
                Cas(t_key, t_record.version, t_state),
                SetRemove(LIVE_MESSAGES_SET, message_id),
                *old_ops,
            ]
            if successor is not None:
                ops.append(
                    IndexAdd(
                        ready_key,
                        score_of(ts) if ts else 0.0,
                        ready_thread_member(thread_id),
                    )
                )
            else:
                ops.append(IndexRemove(ready_key, ready_thread_member(thread_id)))
                if until:
                    ops.append(
                        IndexAdd(
                            expiry_mod.MAILBOX_THREADS,
                            score_of(until),
                            thread_expiry_member(mid, thread_id),
                        )
                    )
            applied = await store.apply(ops)
            if applied.ok:
                return successor is not None
            if applied.reason != "cas":
                return False
            continue

        # Item is in the blocked tail; omit predecessor evidence until the Thread is idle.
        t_state["discontinuous"] = True
        t_state["last_finalized_id"] = None
        if ts:
            t_state["updated_at"] = ts
        applied = await store.apply(
            [
                DeleteIfVersion(item_key, record.version),
                IndexRemove(mailbox_index_key(address), message_id),
                IndexRemove(tq_key, message_id),
                Cas(t_key, t_record.version, t_state),
                SetRemove(LIVE_MESSAGES_SET, message_id),
                *old_ops,
            ]
        )
        if applied.ok:
            return False
        if applied.reason != "cas":
            return False


async def reclaim_idle_thread_state(store: Store, expiry_member: str) -> None:
    """Drop retained per-Thread queue state after its idle retention expires."""
    if "|" not in expiry_member:
        await expiry_mod.cancel(store, expiry_mod.MAILBOX_THREADS, expiry_member)
        return
    membership_id, thread_id = expiry_member.split("|", 1)
    t_key = thread_state_key(membership_id, thread_id)
    tq_key = thread_queue_key(membership_id, thread_id)
    t_record = await store.get_record(t_key)
    if t_record is None:
        await store.apply(
            [
                SetRemove(mailbox_threads_set_key(membership_id), thread_id),
                IndexRemove(
                    mailbox_ready_key(membership_id), ready_thread_member(thread_id)
                ),
                IndexRemove(expiry_mod.MAILBOX_THREADS, expiry_member),
            ]
        )
        return
    t_state = dict(t_record.value)
    if t_state.get("head_id") is not None:
        await expiry_mod.cancel(store, expiry_mod.MAILBOX_THREADS, expiry_member)
        return
    tq_head = await store.index_range(tq_key, max_score=float("inf"), limit=1)
    if tq_head:
        # Repair an interrupted transition where pending items remain without a head.
        t_state["head_id"] = tq_head[0]
        t_state["lease_id"] = None
        t_state["lease_expires_at"] = None
        ts = str(t_state.get("updated_at") or "")
        await store.apply(
            [
                Cas(t_key, t_record.version, t_state),
                IndexAdd(
                    mailbox_ready_key(membership_id),
                    score_of(ts) if ts else 0.0,
                    ready_thread_member(thread_id),
                ),
                IndexRemove(expiry_mod.MAILBOX_THREADS, expiry_member),
            ]
        )
        return
    await store.apply(
        [
            DeleteIfVersion(t_key, t_record.version),
            SetRemove(mailbox_threads_set_key(membership_id), thread_id),
            IndexRemove(
                mailbox_ready_key(membership_id), ready_thread_member(thread_id)
            ),
            IndexRemove(expiry_mod.MAILBOX_THREADS, expiry_member),
        ]
    )


async def drop_mailbox(
    store: Store, address: str, *, membership_id: Optional[str] = None
) -> None:
    """Delete every item, index, and stateful queue record for ``address``."""
    index_key = mailbox_index_key(address)
    message_ids = await store.index_range(
        index_key, max_score=float("inf"), min_score=float("-inf")
    )
    for message_id in message_ids:
        await store.delete(mailbox_item_key(address, message_id))
        await store.set_remove(LIVE_MESSAGES_SET, message_id)
    await store.delete(index_key)
    if membership_id:
        await store.delete(mailbox_ready_key(membership_id))
        t_set_key = mailbox_threads_set_key(membership_id)
        thread_ids = await store.set_members(t_set_key)
        for thread_id in thread_ids:
            await store.delete(thread_state_key(membership_id, thread_id))
            await store.delete(thread_queue_key(membership_id, thread_id))
            await store.index_remove(
                expiry_mod.MAILBOX_THREADS,
                thread_expiry_member(membership_id, thread_id),
            )
        await store.delete(t_set_key)


def put_lease_ops(
    *,
    lease_id: str,
    message_id: str,
    address: str,
    session_token: str,
    membership_name: str,
    attempt: int,
    expires_at: str,
    membership_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    instance_id: Optional[str] = None,
    stateful_threads: bool = False,
) -> tuple[dict[str, Any], list[StoreOp]]:
    """Return the lease record and the writes that store it."""
    record: dict[str, Any] = {
        "lease_id": lease_id,
        "message_id": message_id,
        "address": address,
        "session_token": session_token,
        "membership_name": membership_name,
        "attempt": attempt,
        "expires_at": expires_at,
        "active": True,
    }
    if stateful_threads and membership_id is not None:
        record["membership_id"] = membership_id
        record["stateful_threads"] = True
        if thread_id is not None:
            record["thread_id"] = thread_id
        if instance_id is not None:
            record["instance_id"] = instance_id
    ops: list[StoreOp] = [
        Put(lease_key(lease_id), record),
        SetAdd(LEASES_SET, lease_id),
        IndexAdd(expiry_mod.LEASES, score_of(expires_at), lease_id),
    ]
    return record, ops


async def put_lease(
    store: Store,
    *,
    lease_id: str,
    message_id: str,
    address: str,
    session_token: str,
    membership_name: str,
    attempt: int,
    expires_at: str,
) -> dict[str, Any]:
    """Store an active lease record and return it."""
    record, ops = put_lease_ops(
        lease_id=lease_id,
        message_id=message_id,
        address=address,
        session_token=session_token,
        membership_name=membership_name,
        attempt=attempt,
        expires_at=expires_at,
    )
    await store.apply(ops)
    return record


async def get_lease(store: Store, lease_id: str) -> Optional[dict[str, Any]]:
    """Load a lease record, or None if it is missing."""
    record = await store.get(lease_key(lease_id))
    if record is None:
        return None
    if not isinstance(record, dict):
        raise ValueError("stored record must be an object")
    return record


async def deactivate_lease(store: Store, lease_id: str, *, retain_until: str) -> None:
    """Mark a lease inactive and keep it until ``retain_until``.

    Successful ``complete``/``reply``, lease timeout, and Session loss
    all keep the record so a late ``reply`` can still see it. The sweep
    deletes it when ``retain_until`` is due.
    """
    record = await store.get(lease_key(lease_id))
    ops: list[StoreOp] = [
        SetRemove(LEASES_SET, lease_id),
        IndexRemove(expiry_mod.LEASES, lease_id),
        IndexAdd(expiry_mod.INACTIVE_LEASES, score_of(retain_until), lease_id),
    ]
    if record is not None:
        inactive = dict(record)
        inactive["active"] = False
        ops.insert(0, Put(lease_key(lease_id), inactive))
    await store.apply(ops)


def deactivate_lease_ops(lease: dict[str, Any], *, retain_until: str) -> list[StoreOp]:
    """Return the writes that mark ``lease`` inactive until ``retain_until``."""
    inactive = dict(lease)
    inactive["active"] = False
    lease_id = str(inactive["lease_id"])
    return [
        Put(lease_key(lease_id), inactive),
        SetRemove(LEASES_SET, lease_id),
        IndexRemove(expiry_mod.LEASES, lease_id),
        IndexAdd(expiry_mod.INACTIVE_LEASES, score_of(retain_until), lease_id),
    ]


def lease_is_active(record: dict[str, Any], now: datetime) -> bool:
    """Return True when the lease is active and has not expired."""
    if not record.get("active"):
        return False
    return parse_timestamp(record["expires_at"]) > now


def new_lease_id() -> str:
    """Return a new lease UUID."""
    return new_uuid()
