"""Terminal output helpers for operator CLI commands.

Human views may use color on a TTY. Machine output is JSON on stdout
with no color, spinners, or banners. Progress that is not the result
goes to stderr.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import unicodedata
from typing import NoReturn, Optional, TextIO

import typer

from agentconnect.core.base import dump_public
from agentconnect.team.errors import TeamError

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x1b\].*?(?:\x07|\x1b\\)")
_UNSAFE_RE = re.compile(
    r"[\u2028\u2029\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f"
    r"\u202a-\u202e\u2066-\u2069\u200b-\u200f\ufeff]"
)

MUTED = "245"
GOLD = "178"
REPLY = "109"
ERROR = "167"
BOLD = "1"
RESET = "\x1b[0m"

_WINDOWS_VT_ENABLED = False


def enable_windows_vt() -> None:
    """Enable virtual terminal sequences on Windows consoles."""
    global _WINDOWS_VT_ENABLED
    if _WINDOWS_VT_ENABLED or sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        enable = 0x0004
        for handle_id in (-11, -12):
            handle = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | enable)
        _WINDOWS_VT_ENABLED = True
    except Exception:
        return


def use_color(*, stream: Optional[TextIO] = None) -> bool:
    """Return True when ANSI color should be written to ``stream``."""
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    if os.environ.get("CLICOLOR") == "0":
        return False
    target = stream if stream is not None else sys.stderr
    try:
        return bool(target.isatty())
    except Exception:
        return False


def terminal_width(*, default: int = 80) -> int:
    """Return the current terminal width in columns."""
    try:
        return max(20, shutil.get_terminal_size((default, 24)).columns)
    except OSError:
        return default


def supports_unicode() -> bool:
    """Return True when stdout can encode an arrow and ellipsis."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        "→…".encode(encoding)
        return True
    except (LookupError, UnicodeEncodeError):
        return False


def display_width(text: str) -> int:
    """Return the terminal cell width of ``text`` without ANSI sequences."""
    width = 0
    for char in strip_ansi(text):
        if unicodedata.combining(char):
            continue
        if unicodedata.east_asian_width(char) in {"F", "W"}:
            width += 2
        else:
            width += 1
    return width


def strip_ansi(text: str) -> str:
    """Remove ANSI sequences from ``text``."""
    return _ANSI_RE.sub("", text)


def sanitize_field(value: object, *, limit: int = 120) -> str:
    """Return text safe to print in a terminal field.

    Control characters, bidi overrides, and newlines are stripped. The
    result is truncated to ``limit`` display cells.
    """
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    text = _UNSAFE_RE.sub("", strip_ansi(text))
    return truncate_cells(text, limit)


def truncate_cells(text: str, limit: int) -> str:
    """Truncate ``text`` to ``limit`` display cells, adding an ellipsis."""
    if limit <= 0:
        return ""
    if display_width(text) <= limit:
        return text
    ellipsis = "…" if supports_unicode() else "..."
    mark = display_width(ellipsis)
    if limit <= mark:
        return ellipsis[:limit]
    return _head_cells(text, limit - mark) + ellipsis


def paint(text: str, *codes: str, enabled: bool) -> str:
    """Wrap ``text`` in ANSI codes when ``enabled``."""
    if not enabled or not codes:
        return text
    sequence = ";".join(code if code == BOLD else f"38;5;{code}" for code in codes)
    return f"\x1b[{sequence}m{text}{RESET}"


def emit_json(data: object) -> None:
    """Write one JSON document to stdout."""
    typer.echo(json.dumps(dump_public(data), indent=2))


def fail(
    message: str,
    *,
    code: str = "unavailable",
    as_json: bool = False,
    exit_code: int = 1,
) -> NoReturn:
    """Print a failure and exit.

    JSON errors go to stdout as one object. Human errors go to stderr.
    """
    if as_json:
        emit_json({"error": {"code": code, "message": message}})
    else:
        typer.echo(sanitize_field(message, limit=1200), err=True)
    raise typer.Exit(code=exit_code)


def fail_error(exc: BaseException, *, as_json: bool = False) -> NoReturn:
    """Print ``exc`` using TeamError fields when present."""
    if isinstance(exc, TeamError):
        if as_json:
            fail(exc.message, code=exc.code, as_json=True)
        fail(f"{exc.code}: {exc.message}", code=exc.code, as_json=False)
    text = str(exc).strip() or type(exc).__name__
    text = " ".join(part.strip() for part in text.splitlines() if part.strip())
    if len(text) > 400:
        text = text[:397] + "..."
    fail(text, code="unavailable", as_json=as_json)


def progress(message: str) -> None:
    """Write human progress to stderr."""
    typer.echo(sanitize_field(message, limit=1200), err=True)


def origin_host(origin: str) -> str:
    """Return the host:port portion of a Runtime origin."""
    text = origin.strip().rstrip("/")
    for prefix in ("http://", "https://"):
        if text.startswith(prefix):
            return text[len(prefix) :]
    return text


def local_name(address: object, team: str) -> str:
    """Return the Agent name when ``address`` is in ``team``."""
    text = sanitize_field(address, limit=80)
    suffix = f"@{team}"
    if text.endswith(suffix) and text.count("@") == 1:
        return text[: -len(suffix)]
    return text


def distinguish_names(names: list[str], budget: int) -> list[str]:
    """Shorten names to ``budget`` cells while keeping them distinct."""
    if budget < 2:
        budget = 2

    def shorten(name: str, width: int) -> str:
        if display_width(name) <= width:
            return name
        ellipsis = "…" if supports_unicode() else "..."
        mark = display_width(ellipsis)
        if width <= mark + 2:
            return truncate_cells(name, width)
        tail = max(3, (width - mark) // 2)
        head = width - mark - tail
        if head < 1:
            return ellipsis + _tail_cells(name, width - mark)
        return _head_cells(name, head) + ellipsis + _tail_cells(name, tail)

    shortened = [shorten(name, budget) for name in names]
    if len(set(shortened)) == len(set(names)):
        return shortened
    expanded = budget
    widest = max((display_width(name) for name in names), default=budget)
    while expanded < widest:
        expanded += 1
        shortened = [shorten(name, expanded) for name in names]
        if len(set(shortened)) == len(set(names)):
            return shortened
    return names


def _head_cells(text: str, limit: int) -> str:
    kept: list[str] = []
    width = 0
    for char in text:
        step = 2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1
        if unicodedata.combining(char):
            step = 0
        if width + step > limit:
            break
        kept.append(char)
        width += step
    return "".join(kept)


def _tail_cells(text: str, limit: int) -> str:
    kept: list[str] = []
    width = 0
    for char in reversed(text):
        step = 2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1
        if unicodedata.combining(char):
            step = 0
        if width + step > limit:
            break
        kept.append(char)
        width += step
    return "".join(reversed(kept))
