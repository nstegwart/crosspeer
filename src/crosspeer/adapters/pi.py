"""pi (https://github.com/earendil-works/pi), the minimal terminal coding agent.

Live sessions run the crosspeer pi extension (integrations/pi/crosspeer.ts, copied to ~/.pi/agent/extensions by
`crosspeer setup --apply`). The extension registers the session in crosspeer's registry and listens on a private Unix
socket; crosspeer pushes the envelope there and the extension hands it to pi's own message queue
(`pi.sendMessage(..., {triggerTurn: true, deliverAs: "steer"})`): a new turn when idle, a steer when busy.

Closed sessions (JSONL files in ~/.pi/agent/sessions, or $PI_CODING_AGENT_SESSION_DIR) are resumed headlessly:
`pi --session <id> -p "<envelope>"`. pi's shell tool exports PI_SESSION_ID, so the sender is named by itself.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import time
from typing import List, Optional

from .. import inbox, procs
from ..envelope import Envelope
from .base import (BUSY, CLOSED, EXIT_TRANSPORT, IDLE, UNKNOWN, Adapter, Check, PeerError, Receipt, Session,
                   Unavailable)

AGENT_DIR = os.path.expanduser(os.environ.get("PI_CODING_AGENT_DIR") or "~/.pi/agent")
SESSIONS = os.path.expanduser(os.environ.get("PI_CODING_AGENT_SESSION_DIR") or os.path.join(AGENT_DIR, "sessions"))
EXT_REL = "integrations/pi/crosspeer.ts"
EXT_DST = os.path.join(AGENT_DIR, "extensions", "crosspeer.ts")
RECENT = 7 * 86400


def pi_bin() -> Optional[str]:
    return procs.which("pi")


def pi_cwds() -> set:
    """Working folders of this user's running pi processes that are not registered by the crosspeer extension (those
    are live sessions with their own id, so a closed session in the same folder is a different one)."""
    out = set()
    registered = {int(e.get("pid") or 0) for e in inbox.entries("pi")}
    pgrep = procs.which("pgrep", "/usr/bin/pgrep")
    if not pgrep:
        return out
    try:
        pids = subprocess.run([pgrep, "-u", str(os.getuid()), "-f", r"pi-coding-agent|(^|/)pi( |$)"],
                              capture_output=True, text=True, timeout=5).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return out
    lsof = procs.which("lsof", "/usr/sbin/lsof", "/usr/bin/lsof")
    for pid in pids:
        if not pid.isdigit() or int(pid) == os.getpid() or int(pid) in registered:
            continue
        try:
            out.add(os.readlink(f"/proc/{pid}/cwd"))
            continue
        except OSError:
            pass
        if lsof:
            try:
                r = subprocess.run([lsof, "-a", "-p", pid, "-d", "cwd", "-Fn"], capture_output=True, text=True,
                                   timeout=5).stdout
                out.update(l[1:] for l in r.splitlines() if l.startswith("n"))
            except (OSError, subprocess.SubprocessError):
                pass
    return out


class Pi(Adapter):
    name = "pi"
    label = "pi"
    supports_wait = True
    supports_read = True
    supports_new = True

    def available(self) -> bool:
        return bool(pi_bin()) or os.path.isdir(AGENT_DIR)

    def _closed(self, live_ids) -> List[Session]:
        out, now = [], time.time()
        for f in glob.glob(os.path.join(SESSIONS, "*", "*.jsonl")):
            try:
                mod = os.path.getmtime(f)
            except OSError:
                continue
            if now - mod > RECENT:
                continue
            try:
                with open(f) as fh:
                    head = json.loads(fh.readline() or "{}")
            except (OSError, ValueError):
                continue
            sid = head.get("id") or ""
            if not sid or sid in live_ids:
                continue
            name = ""
            try:  # the latest session_info entry carries a name set with /name or pi.setSessionName
                with open(f) as fh:
                    for line in fh:
                        if '"session_info"' in line:
                            name = (json.loads(line).get("name") or name)
            except (OSError, ValueError):
                pass
            out.append(Session(self.name, sid, name or sid[:8], CLOSED, head.get("cwd") or "", "cli", mod,
                               {"file": f}))
        return out

    def sessions(self, include_closed: bool = False) -> List[Session]:
        live = []
        for e in inbox.entries("pi"):
            live.append(Session(self.name, e["id"], e.get("name") or e["id"][:8],
                                {"busy": BUSY, "idle": IDLE}.get(e.get("status"), UNKNOWN), e.get("cwd") or "",
                                e.get("surface") or "tui", float(e.get("updated") or 0),
                                {"wake": e.get("wake") or {}, "file": e.get("session_file") or ""}))
        rows = live + self._closed({s.id for s in live})
        return sorted(rows, key=lambda s: ({BUSY: 0, IDLE: 1}.get(s.status, 2), -s.updated))

    def deliver(self, session: Session, envelope: Envelope, wait: bool = False, timeout: int = 900) -> Receipt:
        if session.status != CLOSED:
            wake = session.extra.get("wake") or {}
            why = "this pi session does not run the crosspeer extension (run /reload in it after crosspeer setup --apply)"
            if wake.get("type") == "socket":
                state, reply = inbox.push_socket(wake.get("path", ""), wake.get("token", ""), envelope)
                if state == "ok":
                    if reply.get("how") == "inbox":
                        return Receipt("inbox", "a headless pi run (pi -p) holds this session; it reads the message "
                                                "at its next run")
                    how = reply.get("how") if reply.get("how") in ("turn", "steer") else (
                        "steer" if session.status == BUSY else "turn")
                    rec = Receipt(how, "accepted by the pi extension")
                    if wait:
                        rec.detail += "; --wait is not available for a live pi session (it replies with crosspeer send)"
                    return rec
                if state == inbox.UNKNOWN_OUTCOME:
                    raise PeerError("the pi extension took the message but did not confirm it; it may or may not have "
                                    "arrived (not retrying)", EXIT_TRANSPORT)
                why = ("the pi extension refused it (" + str(reply.get("error") or "no reason") + ")"
                       if state == inbox.REFUSED else "the pi extension socket is not listening")
            inbox.append(inbox.inbox_path(self.name, session.id), envelope)
            return Receipt("inbox", f"{why}; in the inbox, read when the extension starts the next turn")
        pi = pi_bin()
        if not pi:
            raise Unavailable("the pi session is closed and `pi` is not on PATH")
        if os.environ.get("CROSSPEER_PI_RESUME") != "force" and session.cwd and session.cwd in pi_cwds():
            raise PeerError("a pi process is running in this session's folder without the crosspeer extension, so the "
                            "session may be open; resuming it a second time would write to the same file. Run "
                            "/reload in that pi session (after crosspeer setup --apply), or set "
                            "CROSSPEER_PI_RESUME=force if it is a different session", EXIT_TRANSPORT)
        argv = [pi, "--session", session.extra.get("file") or session.id, "-p", envelope.render()]
        log = os.path.join(inbox.state_dir("logs"), f"pi-{inbox.safe(session.id)}.log")
        if wait:
            out = procs.run_resume(argv, session.cwd, timeout, log, "pi --session -p")
            return Receipt("resumed", "pi --session -p", reply=out.strip()[-8000:])
        procs.spawn_detached(argv, session.cwd, log)
        return Receipt("resumed", f"closed session resumed headlessly (pi --session -p); log: {log}")

    def read(self, session: Session, n: int = 6):
        f = session.extra.get("file")
        if not f or not os.path.exists(f):
            return []
        out = []
        with open(f) as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                m = d.get("message") if d.get("type") == "message" else None
                if not m or m.get("role") not in ("user", "assistant"):
                    continue
                c = m.get("content")
                text = c if isinstance(c, str) else "\n".join(
                    x.get("text", "") for x in (c or []) if isinstance(x, dict) and x.get("type") == "text")
                if text.strip():
                    out.append((m["role"], text.strip()))
        return out[-n:]

    def new(self, folder: str, title: str, envelope: Optional[Envelope]) -> Session:
        pi = pi_bin()
        if not pi:
            raise Unavailable("`pi` is not on PATH")
        folder = os.path.abspath(os.path.expanduser(folder))
        text = envelope.render() if envelope else f"This session is named '{title}'. Reply briefly: ready."
        log = os.path.join(inbox.state_dir("logs"), "pi-new.log")
        procs.spawn_detached([pi, "--name", title, "-p", text], folder, log)
        return Session(self.name, "(pending)", title, BUSY, folder, "print", extra={"log": log})

    def identify(self) -> Optional[str]:
        sid = os.environ.get("PI_SESSION_ID")
        if not sid:
            return None
        for e in inbox.entries("pi"):
            if e["id"] == sid:
                return e.get("name") or sid
        return sid

    def install(self, dry_run: bool = False) -> List[str]:
        if not self.available():
            return ["pi: not installed, skipped"]
        from ..runtime import resource_bytes
        src = resource_bytes(EXT_REL)
        same = os.path.exists(EXT_DST) and open(EXT_DST, "rb").read() == src
        if same:
            return [f"pi: extension already installed at {EXT_DST}"]
        if dry_run:
            return [f"pi: would copy the crosspeer extension to {EXT_DST}"]
        os.makedirs(os.path.dirname(EXT_DST), exist_ok=True)
        if os.path.exists(EXT_DST):
            from ..setup_util import backup
            backup(EXT_DST)
        with open(EXT_DST, "wb") as fh:
            fh.write(src)
        return [f"pi: installed the crosspeer extension at {EXT_DST} (new pi sessions load it; /reload in a running one)"]

    def doctor(self) -> List[Check]:
        return [Check(bool(pi_bin()), "pi found on PATH", "npm install -g @earendil-works/pi-coding-agent"),
                Check(os.path.exists(EXT_DST), f"crosspeer extension at {EXT_DST}", "crosspeer setup --apply")]


ADAPTER = Pi()
