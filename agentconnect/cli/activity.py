"""Compact live activity for ``up`` and ``watch``.

One presenter formats Trace events for people and for JSON Lines. It
keeps a bounded pairing window, never infers parentage from time or
Thread, and never invents a recipient or duration.
"""

from __future__ import annotations

import json
from collections import Counter, OrderedDict
from time import monotonic
from typing import NamedTuple
from datetime import datetime, timezone
from typing import Iterable, Mapping, Optional

from agentconnect.cli.output import (
    ERROR,
    GOLD,
    MUTED,
    REPLY,
    distinguish_names,
    display_width,
    local_name,
    origin_host,
    paint,
    sanitize_field,
    supports_unicode,
    terminal_width,
    truncate_cells,
)
from agentconnect.core.base import dump_public
from agentconnect.team.projection import public_event

_WINDOW = 256
_BURST_LIMIT = 12


class _Exchange(NamedTuple):
    at: object
    sender: str
    recipient: str
    label: str


def _detail(event: Mapping[str, object]) -> Mapping[str, object]:
    detail = event.get("detail")
    return detail if isinstance(detail, Mapping) else {}


def _stamp(at: object) -> str:
    text = str(at or "")
    if len(text) >= 19:
        return sanitize_field(text[11:19], limit=8)
    return sanitize_field(text, limit=12)


def _parse_at(at: object) -> Optional[datetime]:
    text = str(at or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _duration_text(start: object, end: object) -> str:
    first = _parse_at(start)
    last = _parse_at(end)
    if first is None or last is None:
        return ""
    seconds = (last - first).total_seconds()
    if seconds < 0:
        return ""
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes = int(seconds // 60)
    remain = int(seconds % 60)
    return f"{minutes}m{remain:02d}s"


def _hex_id(message_id: object) -> str:
    return str(message_id or "").replace("-", "").lower()


class ActivityPrinter:
    """Format one bounded stream of Trace events for a terminal or JSONL."""

    def __init__(
        self,
        *,
        team: str,
        origin: str,
        verbose: bool = False,
        json_lines: bool = False,
        agent: Optional[str] = None,
        color: bool = False,
        width: Optional[int] = None,
    ) -> None:
        self.team = team
        self.origin = origin.rstrip("/")
        self.verbose = verbose
        self.json_lines = json_lines
        self.agent = agent
        self.color = color and not json_lines
        self.width = width if width is not None else terminal_width()
        self.arrow = "→" if supports_unicode() else "->"
        self._accepted: OrderedDict[str, _Exchange] = OrderedDict()
        self._labels: set[str] = set()
        self._recent = 0
        self._since = monotonic()
        self._burst: Counter[str] = Counter()

    def format_header(
        self,
        members: Iterable[Mapping[str, object]],
        *,
        expected: Optional[int] = None,
    ) -> str:
        """Return the one-line readiness summary."""
        agents = [row for row in members if row.get("kind") != "principal"]
        online = sum(1 for row in agents if row.get("online"))
        total = max(len(agents), expected or 0)
        count = f"{online} online"
        if online < total:
            count += f"   {total - online} offline"
        team = sanitize_field(
            self.team, limit=min(24, max(6, self.width - len(count) - 3))
        )
        host = sanitize_field(origin_host(self.origin), limit=80)
        fields = [
            paint(team, "1", enabled=self.color),
            paint(count, ERROR if online < total else MUTED, enabled=self.color),
        ]
        for field in (host, "/mcp"):
            if display_width("   ".join(fields + [field])) > self.width:
                break
            fields.append(paint(field, MUTED, enabled=self.color))
        if online and len(agents) <= 6:
            names = ", ".join(
                sanitize_field(row.get("name")) for row in agents if row.get("online")
            )
            if display_width("   ".join(fields + [names])) <= self.width:
                fields.append(names)
        return "   ".join(fields)

    def _label(self, message_id: str) -> str:
        raw = _hex_id(message_id)
        for width in range(4, len(raw), 2):
            if raw[:width] not in self._labels:
                return raw[:width]
        return raw

    def lines_for_event(
        self, event: Mapping[str, object], preview: str = ""
    ) -> list[str]:
        """Correlate endpoints once for all output modes, even when filtering."""
        event = public_event(event)
        detail = _detail(event)
        kind = event.get("type")
        mid = str(event.get("message_id") or event.get("ticket_id") or "")
        pair = self._accepted.get(mid)
        actor = str(event.get("actor") or "")
        if kind == "accepted" and mid and not pair:
            if len(self._accepted) >= _WINDOW:
                _, old = self._accepted.popitem(last=False)
                self._labels.discard(old.label)
            pair = _Exchange(
                event.get("at"),
                str(detail.get("sender") or actor),
                str(detail.get("recipient") or ""),
                self._label(mid),
            )
            self._accepted[mid] = pair
            self._labels.add(pair.label)
        left, right = (pair.sender, pair.recipient) if pair else (actor, "")
        if self.agent and local_name(self.agent, self.team) not in {
            local_name(name, self.team) for name in (actor, left, right)
        }:
            return []
        if self.json_lines:
            payload = dict(dump_public(event))
            payload.update(team=self.team, origin=self.origin)
            return [json.dumps(payload)]
        if self.verbose:
            return [self._verbose_line(event)]

        if kind == "accepted":
            verb = "sent" if detail.get("kind") == "event" else "asked"
        elif kind == "replied":
            verb = "failed" if detail.get("outcome") == "failed" else "replied"
            if pair:
                left, right = right, left
        elif (
            kind == "leased"
            and isinstance(attempt := detail.get("attempt"), int)
            and attempt > 1
        ):
            verb = "retried"
        elif kind == "completed" and detail.get("declined"):
            verb = "declined"
        elif kind == "ticket_closed" and detail.get("state") in ("failed", "expired"):
            verb = str(detail.get("state"))
        else:
            return []
        duration = ""
        if pair and verb in {"replied", "failed", "expired", "declined"}:
            duration = _duration_text(pair.at, event.get("at"))

        lines = self.flush_burst()
        self._recent += 1
        if self._recent > _BURST_LIMIT and verb in {"asked", "sent", "replied"}:
            self._burst[verb] += 1
            return lines
        lines.append(
            self._layout(
                stamp=_stamp(event.get("at")),
                label=pair.label if pair else self._label(mid),
                sender=local_name(left, self.team),
                recipient=local_name(right, self.team),
                verb=verb,
                duration=duration,
            )
        )
        if preview:
            lines.append(
                "    "
                + paint(
                    truncate_cells(preview, self.width - 4), MUTED, enabled=self.color
                )
            )
        return lines

    def flush_burst(self, *, force: bool = False) -> list[str]:
        """Summarize only observed events omitted from the human view."""
        now = monotonic()
        if not force and now - self._since < 0.5:
            return []
        self._recent = 0
        self._since = now
        if not self._burst:
            return []
        summary = ", ".join(f"{count} {verb}" for verb, count in self._burst.items())
        self._burst.clear()
        return [paint(f"  + {summary}", MUTED, enabled=self.color)]

    def _layout(
        self,
        *,
        stamp: str,
        label: str,
        sender: str,
        recipient: str,
        verb: str,
        duration: str,
    ) -> str:
        width = self.width
        arrow = self.arrow
        label_s = f"#{label}" if label else ""
        color_verb = {
            "asked": GOLD,
            "sent": GOLD,
            "replied": REPLY,
            "failed": ERROR,
            "expired": ERROR,
            "declined": ERROR,
            "retried": GOLD,
        }.get(verb, MUTED)

        def parts(
            *, time_on: bool, duration_on: bool, name_budget: int
        ) -> tuple[str, str, str, str, str, str]:
            names = distinguish_names(
                [sender, recipient] if recipient else [sender], name_budget
            )
            left = names[0]
            right = names[1] if recipient and len(names) > 1 else ""
            return (
                stamp if time_on else "",
                label_s,
                left,
                right,
                verb,
                duration if duration_on else "",
            )

        def plain(row: tuple[str, str, str, str, str, str]) -> str:
            time_s, lab, left, right, kind, dur = row
            right_bit = f" {arrow} {right}" if right else ""
            fields = [
                time_s,
                lab,
                f"{left}{right_bit}" if left or right_bit else "",
                kind,
                dur,
            ]
            return "  ".join(part for part in fields if part)

        for time_on, duration_on, name_budget in (
            (True, True, 24),
            (True, False, 16),
            (True, False, 10),
            (False, False, 10),
            (False, False, 8),
            (False, False, 6),
        ):
            chosen = parts(
                time_on=time_on, duration_on=duration_on, name_budget=name_budget
            )
            if display_width(plain(chosen)) <= width:
                break
        line = plain(chosen)
        if display_width(line) > width:
            return truncate_cells(line, width)
        if not self.color:
            return line
        time_s, lab, left, right, kind, dur = chosen
        route = paint(left, "1", enabled=True)
        if right:
            route = (
                f"{route} {paint(arrow, MUTED, enabled=True)} "
                f"{paint(right, '1', enabled=True)}"
            )
        bits = [
            paint(time_s, MUTED, enabled=True) if time_s else "",
            paint(lab, MUTED, enabled=True) if lab else "",
            route,
            paint(kind, color_verb, enabled=True),
            paint(dur, MUTED, enabled=True) if dur else "",
        ]
        return "  ".join(bit for bit in bits if bit)

    def _verbose_line(self, event: Mapping[str, object]) -> str:
        stamp = _stamp(event.get("at"))
        kind = sanitize_field(event.get("type"), limit=16)
        actor = sanitize_field(event.get("actor"), limit=48)
        detail = _detail(event)
        extra = ""
        event_type = event.get("type")
        if event_type == "accepted":
            actor = sanitize_field(detail.get("sender") or actor, limit=80)
            extra = f"{self.arrow} {detail.get('recipient')}"
        elif event_type == "leased":
            extra = f"attempt={detail.get('attempt')}"
        elif event_type == "replied":
            extra = f"outcome={detail.get('outcome')}"
        elif event_type == "ticket_closed":
            extra = f"state={detail.get('state')}"
        elif event_type == "completed" and detail.get("declined"):
            extra = "declined"
        mid = event.get("message_id")
        if mid:
            extra = f"{extra} id={mid}".strip()
        parent = event.get("parent_id")
        if parent:
            extra = f"{extra} parent={parent}".strip()
        extra = sanitize_field(extra, limit=300)
        kind_p = paint(f"{kind:14}", MUTED, enabled=self.color)
        actor_p = paint(actor, "1", enabled=self.color)
        return f"  {paint(stamp, MUTED, enabled=self.color)}  {kind_p}  {actor_p}  {extra}".rstrip()
