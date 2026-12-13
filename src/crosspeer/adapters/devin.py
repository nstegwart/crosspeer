"""Devin (local CLI and Devin Desktop; they share one session store).

Store: ~/.local/share/devin/cli/sessions.db (sqlite: sessions, message_nodes) and session_locks/<id>.lock, which holds
the pid of the live session's agent process ($CHISEL_SESSION_DB overrides the db path).

Delivery:
  * live session  -> the envelope goes to crosspeer's inbox; the crosspeer Devin plugin (hooks on UserPromptSubmit,
                     SessionStart, PostToolUse and Stop) puts it into the agent's context at the next tool call, and
                     Stop keeps a finishing turn going while messages wait. An idle-open session has no API to wake it:
                     it reads the message at its next activity (Devin has no wake API).
  * closed session-> resumed for real: `devin -r <id> -p "<envelope>"`.
Install the plugin with `crosspeer setup --apply` (it runs `devin plugins install --local <dir>`). Plugin hooks load
when a session starts: sessions that were open before the install pick messages up after a restart.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from typing import List, Optional

from .. import inbox, procs
from ..envelope import Envelope
from .base import BUSY, CLOSED, IDLE, Adapter, Check, DeliveryTimeout, Receipt, Session, Unavailable

DB = os.environ.get("CHISEL_SESSION_DB") or os.path.expanduser("~/.local/share/devin/cli/sessions.db")
LOCKS = os.path.join(os.path.dirname(DB), "session_locks")
RECENT = 7 * 86400
BUSY_SECONDS = 120
QUIET_SECONDS = 30
PLUGIN_FILES = ["integrations/devin/.devin-plugin/plugin.json", "integrations/devin/AGENTS.md"]


def devin_bin() -> Optional[str]:
    return procs.which("devin", "~/.local/bin/devin")


def db():
    if not os.path.exists(DB):
        return None
    try:
        return sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return None


def lock_pid(sid: str) -> int:
    try:
        with open(os.path.join(LOCKS, f"{sid}.lock")) as fh:
            return int(fh.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def is_devin(pid: int) -> bool:
    return procs.alive(pid) and "devin" in procs.command_of(pid)


class Devin(Adapter):
    name = "devin"
    label = "Devin"
    supports_wait = True
    supports_new = True
    supports_read = True

    def available(self) -> bool:
        return bool(devin_bin()) or os.path.exists(DB)

    def sessions(self, include_closed: bool = False) -> List[Session]:
        c = db()
        if c is None:
            return []
        try:
            rows = c.execute("SELECT id, title, working_directory, last_activity_at FROM sessions WHERE hidden = 0 "
                             "ORDER BY last_activity_at DESC").fetchall()
            last = dict(c.execute("SELECT session_id, MAX(created_at) FROM message_nodes GROUP BY session_id").fetchall())
        except sqlite3.Error:
            return []
        finally:
            c.close()
        now, out = time.time(), []
        for sid, title, cwd, activity in rows:
            pid = lock_pid(sid)
            live = bool(pid) and is_devin(pid)
            if not live and now - float(activity or 0) > RECENT and not include_closed:
                continue
            status = (BUSY if now - float(last.get(sid) or 0) < BUSY_SECONDS else IDLE) if live else CLOSED
            name = (title or "").strip()
            if not name or len(name) > 80:  # Devin titles a new session with its first prompt
                name = sid
            out.append(Session(self.name, sid, name, status, cwd or "", "cli", float(activity or 0), {"pid": pid}))
        return out

    def deliver(self, session: Session, envelope: Envelope, wait: bool = False, timeout: int = 900) -> Receipt:
        if session.status != CLOSED:
            inbox.append(inbox.inbox_path(self.name, session.id), envelope)
            rec = Receipt("inbox", "in the inbox; the crosspeer Devin plugin adds it at the next tool call"
                          if session.status == BUSY else
                          "in the inbox; the session reads it at its next activity (Devin has no wake API)")
            if wait:
                rec.reply = self._wait(session.id, inbox.inbox_path(self.name, session.id), envelope.id, timeout)
            return rec
        devin = devin_bin()
        if not devin:
            raise Unavailable("the Devin session is closed and the devin CLI is not installed")
        argv = [devin, "-r", session.id, "-p", envelope.render()]
        log = os.path.join(inbox.state_dir("logs"), f"devin-{inbox.safe(session.id)}.log")
        if wait:
            out = procs.run_resume(argv, session.cwd, timeout, log, "devin -r -p")
            return Receipt("resumed", "devin -r -p", reply=out[-8000:])
        procs.spawn_detached(argv, session.cwd, log)
        return Receipt("resumed", f"closed session resumed headlessly (devin -r -p); log: {log}")

    def _texts(self, sid: str, n: int = 40):
        c = db()
        if c is None:
            return []
        try:
            rows = c.execute("SELECT chat_message FROM message_nodes WHERE session_id = ? ORDER BY node_id DESC LIMIT ?",
                             (sid, n * 4)).fetchall()
        except sqlite3.Error:
            return []
        finally:
            c.close()
        seen, out = set(), []
        for (raw,) in rows:
            try:
                m = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if m.get("message_id") in seen or m.get("role") not in ("user", "assistant"):
                continue
            seen.add(m.get("message_id"))
            content = m.get("content")
            text = content if isinstance(content, str) else "\n".join(
                x.get("text", "") for x in (content or []) if isinstance(x, dict))
            if text.strip():
                out.append((m["role"], text.strip()))
            if len(out) >= n:
                break
        return list(reversed(out))

    @staticmethod
    def _top(sid: str):
        c = db()
        if c is None:
            return None
        try:
            row = c.execute("SELECT MAX(row_id) FROM message_nodes WHERE session_id = ?", (sid,)).fetchone()
            return row[0] if row else None
        except sqlite3.Error:
            return None
        finally:
            c.close()

    @staticmethod
    def _answers_after(sid: str, row_id) -> List[str]:
        c = db()
        if c is None:
            return []
        try:
            old = c.execute("SELECT chat_message FROM message_nodes WHERE session_id = ? AND row_id <= ?",
                            (sid, row_id or 0)).fetchall()
            rows = c.execute("SELECT chat_message FROM message_nodes WHERE session_id = ? AND row_id > ? "
                             "ORDER BY row_id", (sid, row_id or 0)).fetchall()
        except sqlite3.Error:
            return []
        finally:
            c.close()
        # Devin rewrites older messages (same message_id, new row) when it summarizes the context: skip those
        seen, out = set(), []
        for (raw,) in old:
            try:
                seen.add(json.loads(raw).get("message_id"))
            except (TypeError, ValueError, AttributeError):
                continue
        seen.discard(None)
        for (raw,) in rows:
            try:
                m = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if m.get("role") != "assistant" or m.get("message_id") in seen:
                continue
            seen.add(m.get("message_id"))
            content = m.get("content")
            text = content if isinstance(content, str) else "\n".join(
                x.get("text", "") for x in (content or []) if isinstance(x, dict))
            if text.strip():
                out.append(text.strip())
        return out

    def _wait(self, sid: str, path: str, msg_id: str, timeout: int) -> str:
        """The answer to our message only: wait until the plugin takes it from the inbox, then return the assistant
        messages written after that point once the session has been quiet for QUIET_SECONDS."""
        end = time.time() + timeout
        while inbox.pending(path, msg_id):
            if time.time() >= end:
                raise DeliveryTimeout(f"the Devin session has not read the message after {timeout}s (it is still "
                                      f"in the inbox; it reads it at its next activity)")
            time.sleep(2)
        base = self._top(sid)
        top, quiet_from = base, time.time()
        while time.time() < end:
            time.sleep(3)
            now_top = self._top(sid)
            if now_top != top:
                top, quiet_from = now_top, time.time()
            elif top != base and time.time() - quiet_from > QUIET_SECONDS:
                answers = self._answers_after(sid, base)
                if answers:
                    return "\n\n".join(answers[-3:])
        raise DeliveryTimeout(f"Devin still working after {timeout}s; see: crosspeer read devin:{sid}")

    def read(self, session: Session, n: int = 6):
        return self._texts(session.id, n)

    def new(self, folder: str, title: str, envelope: Optional[Envelope]) -> Session:
        devin = devin_bin()
        if not devin:
            raise Unavailable("the devin CLI is not installed")
        folder = os.path.abspath(os.path.expanduser(folder))
        text = envelope.render() if envelope else f"This session is named '{title}'. Reply briefly: ready."
        log = os.path.join(inbox.state_dir("logs"), "devin-new.log")
        procs.spawn_detached([devin, "-p", text], folder, log)
        return Session(self.name, "(pending)", title, BUSY, folder, "cli", extra={"log": log})

    def identify(self) -> Optional[str]:
        if not os.path.isdir(LOCKS):
            return None
        holders = {}
        for f in os.listdir(LOCKS):
            if f.endswith(".lock"):
                pid = lock_pid(f[:-5])
                if pid:
                    holders[pid] = f[:-5]
        for pid, cmd in procs.ancestors():
            if pid in holders and "devin" in cmd:
                sid = holders[pid]
                for s in self.sessions(include_closed=True):
                    if s.id == sid:
                        return s.name
                return sid
        return None

    # --- hook ------------------------------------------------------------------------------------
    @staticmethod
    def hook(event: dict) -> dict:
        """Entry point for `crosspeer hook devin`."""
        sid, kind = event.get("session_id"), event.get("hook_event_name") or ""
        if not sid or kind not in ("UserPromptSubmit", "SessionStart", "PostToolUse", "Stop"):
            return {}
        msgs = inbox.read(inbox.inbox_path("devin", sid), drain=True)
        if not msgs:
            return {}
        text = inbox.render_all(msgs)
        if kind == "Stop":
            return {"decision": "block", "reason": f"{len(msgs)} crosspeer message(s) arrived. Read and act on them "
                                                   f"before you finish:\n\n{text}"}
        return {"hookSpecificOutput": {"hookEventName": kind, "additionalContext": text}}

    # --- setup -----------------------------------------------------------------------------------
    def install(self, dry_run: bool = False) -> List[str]:
        devin = devin_bin()
        if not devin:
            return ["Devin: not installed, skipped"]
        from ..runtime import DATA_DIR, command_str, materialize
        plugin_dir = os.path.join(DATA_DIR, "devin-plugin")
        hooks = os.path.join(plugin_dir, "hooks.json")
        cmd = command_str("hook", "devin")
        entry = [{"hooks": [{"type": "command", "command": cmd, "timeout": 5}]}]
        want = {k: entry for k in ("UserPromptSubmit", "SessionStart", "PostToolUse", "Stop")}
        if dry_run:
            return [f"Devin: would write the plugin to {plugin_dir} and run: devin plugins install --local -y {plugin_dir}"]
        materialize(PLUGIN_FILES, plugin_dir)
        with open(hooks, "w") as fh:
            json.dump(want, fh, indent=2)
            fh.write("\n")
        r = subprocess.run([devin, "plugins", "install", "--local", "-y", plugin_dir], capture_output=True, text=True,
                           timeout=120)
        tail = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
        return [f"Devin: plugin install exit {r.returncode} {tail[0]}".rstrip()]

    def doctor(self) -> List[Check]:
        listed = ""
        if devin_bin():
            try:
                listed = subprocess.run([devin_bin(), "plugins", "list"], capture_output=True, text=True, timeout=30).stdout
            except (OSError, subprocess.SubprocessError):
                pass
        return [Check(self.available(), "Devin CLI or store found", "https://cli.devin.ai"),
                Check("crosspeer" in listed, "crosspeer Devin plugin installed", "crosspeer setup --apply")]


ADAPTER = Devin()
