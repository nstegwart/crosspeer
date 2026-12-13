"""`crosspeer hook <kind>`: commands that harness hook systems run. Read one JSON event on stdin, print JSON.

Kinds:
  antigravity    Antigravity desktop/CLI hooks.json (SessionStart, PreInvocation, Stop)
  devin          Devin plugin hooks (UserPromptSubmit, SessionStart, PostToolUse, Stop)
  claude-style   any harness with Claude-Code-compatible hooks (Cursor, Windsurf, Qwen Code, Kiro, Amp, Factory,
                 Codex hooks, ...): give --harness <name>. On SessionStart it registers the session (id from the
                 event's session_id), and on every event it drains that session's inbox into additionalContext;
                 on Stop it blocks the stop while messages wait.
Hooks fail open: any error prints {} and exits 0, so a broken crosspeer never breaks the agent.
"""
from __future__ import annotations

import json
import os
import sys

from . import inbox, procs
from .setup_util import AGENT_NOTE


def _entry_name(harness: str, sid: str) -> str:
    try:
        with open(inbox.registry_path(harness, sid)) as fh:
            return json.load(fh).get("name") or sid
    except (OSError, ValueError, AttributeError):
        return sid


def _unique_name(harness: str, sid: str, event: dict) -> str:
    """CROSSPEER_NAME, else the folder name; with a short id suffix when another live session of this harness
    already uses that name, so every session's address is unique (a shared name makes replies ambiguous)."""
    base = os.environ.get("CROSSPEER_NAME") or os.path.basename(str(event.get("cwd") or os.getcwd())) or sid[:8]
    taken = {e.get("name") for e in inbox.entries(harness) if e.get("id") != sid}
    return base if base not in taken else f"{base}-{inbox.safe(sid)[:6]}"


def claude_style(event: dict, harness: str) -> dict:
    sid = str(event.get("session_id") or event.get("sessionId") or event.get("conversation_id") or "")
    kind = str(event.get("hook_event_name") or event.get("hookEventName") or "")
    if not sid:
        return {}
    harness = inbox.safe(harness or "agent")
    if kind != "SessionEnd":
        # keep the registry entry and its busy/idle status current: idle after Stop, busy on every other event
        old = {}
        try:
            with open(inbox.registry_path(harness, sid)) as fh:
                old = json.load(fh)
        except (OSError, ValueError):
            pass
        # waiting for a prompt after start, resume or clear, and after a Stop with nothing new; busy otherwise
        source = str(event.get("source") or "")
        status = "idle" if kind == "Stop" or (kind == "SessionStart" and source != "compact") else "busy"
        if kind == "Stop" and os.path.exists(inbox.inbox_path(harness, sid)) and inbox.read(inbox.inbox_path(harness, sid)):
            status = "busy"  # the hook is about to block the stop with these messages, so the agent keeps working
        fresh = kind in ("SessionStart", "UserPromptSubmit") or not old
        if fresh or old.get("status") != status:
            entry = dict(old) if isinstance(old, dict) else {}
            name = entry.get("name") or _unique_name(harness, sid, event)
            entry.update({"harness": harness, "id": sid, "name": name,
                          "cwd": str(event.get("cwd") or entry.get("cwd") or os.getcwd()), "surface": "hooks",
                          "status": status})
            if fresh or not entry.get("hint_pid"):
                entry["hint_pid"] = procs.harness_pid()
            inbox.write_entry(entry)
    if kind == "SessionEnd":
        inbox.remove_entry(harness, sid)
        return {}
    msgs = inbox.read(inbox.inbox_path(harness, sid), drain=True)
    if kind == "SessionStart" and not msgs:
        name = _entry_name(harness, sid)
        return {"hookSpecificOutput": {"hookEventName": kind, "additionalContext": AGENT_NOTE +
                f"\nYour address: <machine>:{harness}:{name}. Pass `--as {harness}:{name}` to every crosspeer "
                f"command (for example `crosspeer --as {harness}:{name} send <address> \"message\"`), so replies come "
                f"back to this session."}}
    if not msgs:
        return {}
    text = inbox.render_all(msgs)
    if kind == "Stop":
        return {"decision": "block", "reason": f"{len(msgs)} crosspeer message(s) arrived. Read and act on them:\n\n{text}"}
    return {"hookSpecificOutput": {"hookEventName": kind, "additionalContext": text}}


def run(kind: str, harness: str = "") -> int:
    try:
        raw = sys.stdin.read()
        event = json.loads(raw) if raw.strip() else {}
        if kind == "antigravity":
            from .adapters.antigravity import Antigravity
            out = Antigravity.hook(event)
        elif kind == "devin":
            from .adapters.devin import Devin
            out = Devin.hook(event)
        elif kind == "claude-style":
            out = claude_style(event, harness)
        else:
            out = {}
        sys.stdout.write(json.dumps(out) + "\n")
    except Exception:  # noqa: BLE001 - fail open
        sys.stdout.write("{}\n")
    return 0
