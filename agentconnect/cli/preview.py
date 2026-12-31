"""Trusted local message previews for foreground ``up --preview``.

A preview is an in-process diagnostic. It does not change operator
permissions, Trace events, HTTP, MCP, or retention.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from agentconnect.agent import BaseAgent

from agentconnect.cli.output import sanitize_field
from agentconnect.config.models import TeamConfig
from agentconnect.team.constants import OPERATOR_NAME
from agentconnect.team.runtime import Team
from agentconnect.team.session_auth import host_is_loopback

PLACEHOLDER = "[hidden]"
_INSPECT_BYTES = 4096
_PREVIEW_CELLS = 80

_SECRET_RE = re.compile(
    r"(?is)("
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|"
    r"-----BEGIN [A-Z0-9 ]*SECRET-----|"
    r"\bsk-[A-Za-z0-9_-]{16,}\b|"
    r"\bghp_[A-Za-z0-9]{20,}\b|"
    r"\bgithub_pat_[A-Za-z0-9_]{20,}\b|"
    r"\bAKIA[0-9A-Z]{16}\b|"
    r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b|"
    r"\bBearer\s+[A-Za-z0-9._\-+/=]{8,}|"
    r"(api[ _-]?key|secret|token|password|passwd|authorization|cookie)\b[\s\x22\x27:=]+|"
    r"://[^\s/]+:[^\s/]+@|\b[A-Za-z0-9_-]{32,}\b"
    r")"
)


class PreviewError(ValueError):
    """Preview was requested in an environment that is not allowed."""


def refuse_preview(
    config: TeamConfig,
    *,
    detach: bool,
    wait: bool,
    as_json: bool,
) -> None:
    """Raise ``PreviewError`` when ``--preview`` is not safe to enable.

    Checks run before any replacement or process start.
    """
    if detach or wait:
        raise PreviewError(
            "--preview is foreground only; do not combine it with --detach or --wait"
        )
    if as_json:
        raise PreviewError("--preview cannot be used with --json")
    if not config.require_join_auth:
        raise PreviewError("--preview requires require_join_auth = true")
    if config.store.strip().lower() != "memory":
        raise PreviewError(
            '--preview requires a fresh in-memory Team (store = "memory")'
        )
    if not host_is_loopback(config.host):
        raise PreviewError("--preview requires a loopback host")
    if not _interactive_terminal():
        raise PreviewError(
            "--preview needs an interactive terminal; it refuses pipes, files, and redirection"
        )


def _interactive_terminal() -> bool:
    try:
        if not sys.stdin.isatty() or not sys.stdout.isatty() or not sys.stderr.isatty():
            return False
    except Exception:
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    return True


def excerpt(content: object) -> str:
    """Return a single sanitized preview line, or a placeholder."""
    if not isinstance(content, str) or len(content) > _INSPECT_BYTES:
        return PLACEHOLDER
    if len(content.encode("utf-8", errors="replace")) > _INSPECT_BYTES:
        return PLACEHOLDER
    cleaned = sanitize_field(content, limit=_INSPECT_BYTES * 2)
    if (
        not cleaned.strip()
        or cleaned.lstrip().startswith(("{", "["))
        or _SECRET_RE.search(cleaned)
        or _SECRET_RE.search(content)
    ):
        return PLACEHOLDER
    return sanitize_field(cleaned, limit=_PREVIEW_CELLS)


def local_preview(message: Mapping[str, object] | None, allowed: frozenset[str]) -> str:
    """Keep only display text for messages between verified local participants."""
    if not message or message.get("kind") not in {"request", "event", "response"}:
        return ""
    if (
        message.get("sender_membership_id") not in allowed
        or message.get("recipient_membership_id") not in allowed
    ):
        return ""
    return excerpt(message.get("content"))


async def allowed_membership_ids(team: Team, hosted: list[BaseAgent]) -> frozenset[str]:
    """Pin this launch's participant identities before enabling the display."""
    ids: set[str] = set()
    operator = await team._get_member(OPERATOR_NAME)
    if operator:
        ids.add(operator["membership_id"])
    for agent in hosted:
        member = await team._get_member(agent.name)
        if member and member.get("agent_did") == agent.agent_did:
            ids.add(member["membership_id"])
    return frozenset(ids)
