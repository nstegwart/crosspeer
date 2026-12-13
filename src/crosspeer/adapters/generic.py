"""Any other harness: the self-registration path.

A harness crosspeer has no adapter for can still be a full peer. Three ways in, from least to most integrated:

  1. The agent itself: `crosspeer join --harness muse --name refactor` registers the session; the agent checks
     `crosspeer inbox` between steps (or blocks on `crosspeer inbox --wait 600` when it expects a reply).
  2. Claude-style hooks: if the harness runs hook commands with a JSON event on stdin (session_id,
     hook_event_name) and reads `hookSpecificOutput.additionalContext` / `decision: block` from stdout, register
     `crosspeer hook claude-style --harness <name>` on SessionStart, UserPromptSubmit, PostToolUse and Stop.
     The session is registered automatically and messages arrive mid-turn.
  3. MCP: any MCP host (Gemini, Cursor, Zed, Windsurf, ...) can run `crosspeer mcp --harness <name>`; the model
     gets crosspeer_list / crosspeer_send / crosspeer_inbox tools.

The address is `<machine>:<harness>:<name or id>`. The special harness `shell` is a plain terminal: its inbox
needs no registration (`crosspeer inbox --as shell`).
"""
from __future__ import annotations

import os
from typing import List, Optional

from .. import inbox, procs
from ..envelope import Envelope
from .base import BUSY, EXIT_TRANSPORT, IDLE, UNKNOWN, Adapter, Check, NotFound, PeerError, Receipt, Session, pick


def entry_session(e: dict) -> Session:
    return Session(harness=e["harness"], id=str(e["id"]), name=e.get("name") or str(e["id"]),
                   status={"busy": BUSY, "idle": IDLE}.get(e.get("status") or "", UNKNOWN), cwd=e.get("cwd") or "",
                   surface=e.get("surface") or "joined", updated=float(e.get("updated") or 0),
                   extra={"wake": e.get("wake") or {}})


class GenericHarness(Adapter):
    """One instance per harness name; `crosspeer list` creates one for every name found in the registry."""

    label = "joined"
    supports_read = False

    def __init__(self, harness: str = ""):
        self.name = harness
        self.label = harness or "joined"

    def available(self) -> bool:
        return True

    def sessions(self, include_closed: bool = False) -> List[Session]:
        names = [self.name] if self.name else [h for h in inbox.registered_harnesses() if h not in native_names()]
        return [entry_session(e) for h in names for e in inbox.entries(h)]

    def find(self, query: str) -> Session:
        rows = self.sessions()
        if self.name == "shell" and not rows:
            return Session("shell", query or "default", query or "default", IDLE, surface="shell")
        if not rows:
            raise NotFound(f"no live '{self.name}' session is registered here. The session joins with: "
                           f"crosspeer join --harness {self.name} --name <name>")
        return pick(rows, query, self.label)

    def deliver(self, session: Session, envelope: Envelope, wait: bool = False, timeout: int = 900) -> Receipt:
        wake = session.extra.get("wake") or {}
        if wake.get("type") == "socket":
            state, reply = inbox.push_socket(wake.get("path", ""), wake.get("token", ""), envelope)
            if state == "ok":
                return Receipt("direct", "accepted by the session's own socket")
            if state == inbox.UNKNOWN_OUTCOME:
                raise PeerError("the session's socket took the message but did not confirm it; it may or may not "
                                "have arrived (not retrying)", EXIT_TRANSPORT)
        inbox.append(inbox.inbox_path(session.harness, session.id), envelope)
        if (wake.get("type") == "tmux" and session.status != BUSY
                and inbox.wake_tmux(wake.get("pane", ""), check_prompt=True)):
            return Receipt("inbox", f"in the inbox; the idle session was prompted in tmux pane {wake['pane']}")
        return Receipt("inbox", "in the inbox; the session reads it with `crosspeer inbox` or its hook")

    def identify(self) -> Optional[str]:
        return None  # handled centrally in identity.py (CROSSPEER_SESSION, registry pid match)

    def doctor(self) -> List[Check]:
        rows = self.sessions()
        return [Check(True, f"{len(rows)} self-registered session(s): " +
                      (", ".join(sorted({s.harness for s in rows})) or "none"))]


def native_names() -> set:
    """Harnesses with their own adapter: their registry entries (pi, gemini) are listed by that adapter."""
    from . import names
    return set(names()) - {"joined"}

ADAPTER = GenericHarness("")
ADAPTER.name = "joined"
