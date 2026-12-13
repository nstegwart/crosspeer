"""The contract every harness adapter implements.

An adapter knows how to find the live sessions of one agent harness on *this* machine, how to put a
message in front of one of them, and how to tell which session the current process runs inside.
Cross-machine routing is not the adapter's job: the CLI forwards the request over SSH and the
adapter on the receiving machine does the delivery there, with that machine's own files and keys.

Rules for adapter authors:
  * standard library only, Python 3.8+;
  * never print or log secrets (tokens, passwords, API keys);
  * a delivery that may or may not have arrived is reported as such and never retried automatically;
  * return honest receipts: "queued" is not "delivered".
"""
from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Tuple

from ..envelope import Envelope

# Exit codes shared by the whole CLI.
EXIT_USAGE = 2
EXIT_NOT_FOUND = 3
EXIT_TRANSPORT = 4
EXIT_UNAVAILABLE = 5
EXIT_TIMEOUT = 6


class PeerError(Exception):
    """An error that is shown to the user as one line, with an exit code."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


class NotFound(PeerError):
    def __init__(self, message: str):
        super().__init__(message, EXIT_NOT_FOUND)


class Ambiguous(PeerError):
    def __init__(self, message: str):
        super().__init__(message, EXIT_NOT_FOUND)


class Unavailable(PeerError):
    def __init__(self, message: str):
        super().__init__(message, EXIT_UNAVAILABLE)


class DeliveryTimeout(PeerError):
    def __init__(self, message: str):
        super().__init__(message, EXIT_TIMEOUT)


# Session status values. Adapters map their own states onto these.
BUSY = "busy"        # working on a turn right now
IDLE = "idle"        # open and waiting for input
CLOSED = "closed"    # not running; some adapters can resume it
UNKNOWN = "unknown"


@dataclass
class Session:
    harness: str                 # adapter name, e.g. "claude"
    id: str                      # stable id inside the harness (pid, thread id, session id)
    name: str                    # human-readable name / title
    status: str = UNKNOWN        # BUSY | IDLE | CLOSED | UNKNOWN
    cwd: str = ""                # working directory, when known
    surface: str = ""            # "cli", "desktop", "background", ... (display only)
    updated: float = 0.0         # unix seconds of last activity, for sorting
    extra: Dict[str, object] = field(default_factory=dict)  # adapter-private, never shown, may be dropped over SSH

    def to_json(self) -> dict:
        d = asdict(self)
        d.pop("extra", None)
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Session":
        keys = {"harness", "id", "name", "status", "cwd", "surface", "updated"}
        return cls(**{k: v for k, v in d.items() if k in keys})


@dataclass
class Receipt:
    """What happened to a message.

    how:
      "direct"   handed to the session and accepted by its own inbox/API
      "steer"    joined the turn that is running right now
      "turn"     started a new turn in an idle session
      "resumed"  a closed session was resumed headlessly with the message as its prompt
      "handed"   written to the session's socket; the receiver decides whether the model sees it (Claude Code)
      "inbox"    written to the session's inbox; its hook/extension picks it up at the next step
      "queued"   stored in the harness's own queue; NOT yet seen by the model
    """
    how: str
    detail: str = ""
    reply: Optional[str] = None  # final assistant text, only when --wait was asked and supported

    def to_json(self) -> dict:
        return asdict(self)


@dataclass
class Check:
    """One line of `crosspeer doctor`."""
    ok: bool
    what: str
    fix: str = ""
    warn: bool = False   # not ok, but nothing to fix: printed as "warn" and not counted as a failure


class Adapter:
    """Base class. Subclasses override what their harness supports."""

    name = "base"                   # address prefix, e.g. "codex"
    aliases: Tuple[str, ...] = ()   # other accepted prefixes, e.g. ("oc",)
    label = "Base"                  # display name, e.g. "OpenAI Codex"
    supports_wait = False           # deliver(wait=True) can return the reply text
    supports_new = False            # new() can start a session
    supports_read = False           # read() returns recent messages

    # --- discovery -------------------------------------------------------------------------------
    def available(self) -> bool:
        """True when the harness is installed or has state on this machine (cheap, no network)."""
        return False

    def sessions(self, include_closed: bool = False) -> List[Session]:
        """Live sessions (and recent closed ones when include_closed). Must be fast and must not start anything."""
        return []

    def find(self, query: str) -> Session:
        """Resolve a user-typed target to exactly one session.

        Order: exact id, id prefix (>= 6 chars), exact name (case-insensitive), name substring.
        Live sessions win over closed ones with the same score."""
        rows = self.sessions(include_closed=True)
        return pick(rows, query, self.label)

    # --- messaging -------------------------------------------------------------------------------
    def deliver(self, session: Session, envelope: Envelope, wait: bool = False, timeout: int = 900) -> Receipt:
        raise Unavailable(f"{self.label}: delivery is not implemented")

    def read(self, session: Session, n: int = 6) -> List[Tuple[str, str]]:
        """Last n (role, text) pairs, oldest first. role is "user" or "assistant"."""
        raise Unavailable(f"{self.label}: reading a session is not supported")

    def new(self, folder: str, title: str, envelope: Optional[Envelope]) -> Session:
        raise Unavailable(f"{self.label}: starting a session is not supported")

    # --- identity --------------------------------------------------------------------------------
    def identify(self) -> Optional[str]:
        """If this process runs inside a session of this harness, return that session's name (or id)."""
        return None

    # --- setup -----------------------------------------------------------------------------------
    def install(self, dry_run: bool = False) -> List[str]:
        """Install hooks / extensions / instructions this harness needs. Idempotent.
        Returns human-readable lines describing what was (or would be) changed.
        Must back up any user file before editing it (see crosspeer.setup_util.backup)."""
        return [f"{self.label}: nothing to install"]

    def doctor(self) -> List[Check]:
        return [Check(self.available(), f"{self.label} found on this machine")]


# ---- helpers shared by adapters ------------------------------------------------------------------

_LIVE = {BUSY: 0, IDLE: 1, UNKNOWN: 2, CLOSED: 3}


def pick(rows: List[Session], query: str, label: str) -> Session:
    """Resolve query against rows; raise NotFound / Ambiguous with an actionable message."""
    q = query.strip()
    ql = q.lower()
    tiers = [
        [s for s in rows if s.id == q],
        [s for s in rows if len(q) >= 6 and s.id.lower().startswith(ql)],
        [s for s in rows if s.name.lower() == ql],
        [s for s in rows if ql and ql in s.name.lower()],
    ]
    for hits in tiers:
        if not hits:
            continue
        # one session can appear twice (e.g. listed by two daemons); keep the first of each. Different harnesses
        # can reuse an id, so the key is (harness, id).
        seen, uniq = set(), []
        for s in sorted(hits, key=lambda s: _LIVE.get(s.status, 2)):
            if (s.harness, s.id) not in seen:
                seen.add((s.harness, s.id))
                uniq.append(s)
        live = [s for s in uniq if s.status != CLOSED]
        if len(uniq) > 1 and len(live) == 1:
            return live[0]
        if len(uniq) == 1:
            return uniq[0]
        names = ", ".join(f"{s.harness}:{s.name!r} (id {s.id})" for s in uniq[:6])
        raise Ambiguous(f"'{query}' matches more than one {label} session: {names}. Use the id.")
    raise NotFound(f"no {label} session matches '{query}' (see: crosspeer list)")


def first_line(text: str, width: int = 60) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= width else line[: width - 1] + "…"


def expand(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


def safe_name(text: str, limit: int = 120) -> str:
    """A session name that is safe to embed in an address and in a shell reply command."""
    text = re.sub(r"[\x00-\x1f\"'`$\\<>]", "", text or "")
    return " ".join(text.split())[:limit]
