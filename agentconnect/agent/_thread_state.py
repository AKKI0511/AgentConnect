"""Bounded private per-Thread continuation cache for stateful Agents."""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Iterator, MutableMapping
from dataclasses import dataclass
from typing import Optional

MAX_IDLE_ENTRIES = 4096
MAX_ENTRY_BYTES = 4096
MAX_TOTAL_BYTES = 16 * 1024 * 1024

ThreadStateKey = tuple[str, str, str, str, str]
"""Cache key: ``(team_name, address, agent_did, sender_did, thread_id)``."""


def validate_thread_state(data: dict[str, str]) -> int:
    """Validate string keys/values and the 4 KiB UTF-8 JSON entry budget.

    Returns the serialized UTF-8 byte length.
    """
    for key, value in data.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise TypeError("ctx.thread_state keys and values must be strings")
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    size = len(encoded)
    if size > MAX_ENTRY_BYTES:
        raise ValueError(
            f"ctx.thread_state exceeds the {MAX_ENTRY_BYTES}-byte UTF-8 JSON limit"
        )
    return size


class StagedThreadState(MutableMapping[str, str]):
    """Per-invocation mutable string mapping exposed as ``ctx.thread_state``.

    Handlers mutate only this staged copy. Once the invocation ends, the
    mapping closes so late writes or detached tasks cannot mutate committed
    cache entries. Values are redacted from ``repr``.
    """

    __slots__ = ("_data", "_closed")

    def __init__(self, initial: Optional[dict[str, str]] = None) -> None:
        self._data: dict[str, str] = dict(initial) if initial else {}
        self._closed = False

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError(
                "ctx.thread_state cannot be modified after the handler completes"
            )

    def __getitem__(self, key: str) -> str:
        return self._data[key]

    def __setitem__(self, key: str, value: str) -> None:
        self._ensure_open()
        if not isinstance(key, str) or not isinstance(value, str):
            raise TypeError("ctx.thread_state keys and values must be strings")
        self._data[key] = value

    def __delitem__(self, key: str) -> None:
        self._ensure_open()
        del self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def __repr__(self) -> str:
        return f"<ThreadState keys={len(self._data)}>"

    def close(self) -> dict[str, str]:
        """Freeze this handle and return an isolated copy of its entries."""
        self._closed = True
        return dict(self._data)


@dataclass(frozen=True)
class _CacheEntry:
    last_message_id: str
    data: dict[str, str]
    size_bytes: int


class ThreadStateCache:
    """Worker-local bounded O(1) LRU cache for per-Thread continuation state.

    Active entries are pinned while a Delivery is in flight so concurrent
    traffic cannot evict an active turn's baseline. Idle entries follow
    strict LRU eviction capped by entry count and total serialized bytes.
    """

    def __init__(
        self,
        *,
        max_idle_entries: int = MAX_IDLE_ENTRIES,
        max_total_bytes: int = MAX_TOTAL_BYTES,
    ) -> None:
        self._max_idle_entries = max_idle_entries
        self._max_total_bytes = max_total_bytes
        self._idle: OrderedDict[ThreadStateKey, _CacheEntry] = OrderedDict()
        self._pinned: dict[ThreadStateKey, _CacheEntry] = {}
        self._total_bytes = 0

    @property
    def idle_count(self) -> int:
        """Number of unpinned entries currently retained."""
        return len(self._idle)

    @property
    def pinned_count(self) -> int:
        """Number of entries pinned for active in-flight turns."""
        return len(self._pinned)

    @property
    def total_bytes(self) -> int:
        """Serialized UTF-8 JSON bytes held across idle and pinned entries."""
        return self._total_bytes

    def begin(
        self,
        key: ThreadStateKey,
        *,
        previous_message_id: Optional[str],
        attempt: int,
    ) -> dict[str, str]:
        """Pin any matching entry and return a fresh staged copy, or ``{}``."""
        entry = self._idle.pop(key, None)
        if entry is None:
            entry = self._pinned.get(key)
        else:
            self._pinned[key] = entry

        if (
            attempt == 1
            and previous_message_id is not None
            and entry is not None
            and entry.last_message_id == previous_message_id
        ):
            return dict(entry.data)

        # Discontinuity, miss, or retry uncertainty: discard unsafe local entry.
        if entry is not None:
            removed = self._pinned.pop(key, None)
            if removed is not None:
                self._total_bytes -= removed.size_bytes
        return {}

    def commit(
        self,
        key: ThreadStateKey,
        *,
        message_id: str,
        data: dict[str, str],
        size_bytes: int,
    ) -> None:
        """Commit validated state after an acknowledged successful turn."""
        self.discard(key)
        if not data:
            return
        if size_bytes > self._max_total_bytes:
            return
        while self._idle and (
            len(self._idle) >= self._max_idle_entries
            or self._total_bytes + size_bytes > self._max_total_bytes
        ):
            _evicted_key, evicted = self._idle.popitem(last=False)
            self._total_bytes -= evicted.size_bytes
        if (
            len(self._idle) < self._max_idle_entries
            and self._total_bytes + size_bytes <= self._max_total_bytes
        ):
            self._idle[key] = _CacheEntry(
                last_message_id=message_id,
                data=dict(data),
                size_bytes=size_bytes,
            )
            self._total_bytes += size_bytes

    def discard(self, key: ThreadStateKey) -> None:
        """Drop any pinned or idle entry for ``key``."""
        pinned = self._pinned.pop(key, None)
        if pinned is not None:
            self._total_bytes -= pinned.size_bytes
        idle = self._idle.pop(key, None)
        if idle is not None:
            self._total_bytes -= idle.size_bytes

    def clear(self) -> None:
        """Drop every entry in this worker's private cache."""
        self._idle.clear()
        self._pinned.clear()
        self._total_bytes = 0
