"""Claude Code (CLI, background sessions, IDE extensions, `claude -p` workers).

Every Claude Code session (v2.1.224+) registers itself in <config>/sessions/<pid>.json and binds an inbox socket
(`messagingSocketPath`). A sibling key file <pid>.<hash>.key holds the session's `peerToken`. Writing one auth line
and one message frame to that socket is exactly what Claude Code's own SendMessage does for a session on the same
machine. The token never leaves the machine: for a remote target, the crosspeer on that machine does the delivery.

What the receiver does with the message is its own decision (`crossSessionInbound`):
  accept -> delivered;  hold -> shown, not delivered;  refuse -> dropped;
  unset  -> delivered when the receiver prompts for permissions, held for approval when it bypasses them.
`crosspeer setup --apply` can set "accept" in ~/.claude/settings.json (with a backup). crosspeer never claims a
permission mode it cannot prove, so it does not set the `from-mode` attestation.
Docs: https://code.claude.com/docs/en/cross-session-messaging
"""
from __future__ import annotations

import glob
import json
import os
import re
import socket
import uuid
from typing import Dict, List, Optional

from .. import procs
from ..envelope import Envelope
from ..setup_util import backup, json_load, json_save
from .base import (BUSY, IDLE, UNKNOWN, Adapter, Check, PeerError, Receipt, Session, Unavailable,
                   EXIT_TRANSPORT)


def config_dirs() -> List[str]:
    dirs = []
    for d in (os.environ.get("CLAUDE_CONFIG_DIR"), "~/.claude"):
        if d:
            d = os.path.realpath(os.path.expanduser(d))
            if d not in dirs and os.path.isdir(d):
                dirs.append(d)
    # profile launchers (e.g. ~/.claude/<profile>-config) usually symlink sessions/ back to ~/.claude/sessions
    return dirs


def session_dirs() -> List[str]:
    out = []
    for d in config_dirs():
        s = os.path.realpath(os.path.join(d, "sessions"))
        if os.path.isdir(s) and s not in out:
            out.append(s)
    return out


STATUS = {"busy": BUSY, "idle": IDLE, "waiting": IDLE}


class Claude(Adapter):
    name = "claude"
    aliases = ("cc", "claude-code")
    label = "Claude Code"
    supports_read = False

    def available(self) -> bool:
        return bool(session_dirs()) or bool(procs.which("claude"))

    def _records(self) -> List[Dict]:
        rows, seen = [], set()
        for d in session_dirs():
            for f in sorted(os.listdir(d)):
                if not f.endswith(".json") or not f[:-5].isdigit():
                    continue
                try:
                    with open(os.path.join(d, f)) as fh:
                        j = json.load(fh)
                except (OSError, ValueError):
                    continue
                pid = int(j.get("pid") or 0)
                if pid in seen or not procs.alive(pid) or not j.get("messagingSocketPath"):
                    continue
                seen.add(pid)
                j["_dir"] = d
                rows.append(j)
        return rows

    def sessions(self, include_closed: bool = False) -> List[Session]:
        recs = self._records()
        jobs = {r.get("jobId"): r for r in recs if r.get("jobId")}
        out = []
        for r in recs:
            parked = r.get("parkedJobId")
            if parked and parked in jobs:
                continue  # an interactive shell whose conversation now runs as a background job: list the job only
            out.append(Session(
                harness=self.name, id=str(r["pid"]), name=r.get("name") or str(r["pid"]),
                status=STATUS.get(r.get("status") or "", UNKNOWN), cwd=r.get("cwd") or "",
                surface={"bg": "background"}.get(r.get("kind") or "", r.get("kind") or ""),
                updated=float(r.get("statusUpdatedAt") or r.get("updatedAt") or 0) / 1000.0,
                extra={"socket": r["messagingSocketPath"], "dir": r["_dir"], "job": r.get("jobId") or ""}))
        return sorted(out, key=lambda s: -s.updated)

    def find(self, query: str) -> Session:
        rows = self.sessions()
        # a parked pid (or its old name) follows the session to its background job
        if query.isdigit():
            for r in self._records():
                if str(r.get("pid")) == query and r.get("parkedJobId"):
                    for s in rows:
                        if s.extra.get("job") == r["parkedJobId"]:
                            return s
        from .base import pick
        return pick(rows, query, self.label)

    @staticmethod
    def _token(pid: str, directory: str) -> str:
        for f in glob.glob(os.path.join(directory, f"{pid}.*.key")):
            try:
                with open(f) as fh:
                    tok = json.load(fh).get("peerToken")
                if tok:
                    return tok
            except (OSError, ValueError):
                continue
        raise Unavailable(f"Claude Code session {pid} has no inbox key (is it v2.1.224 or later?)")

    def deliver(self, session: Session, envelope: Envelope, wait: bool = False, timeout: int = 900) -> Receipt:
        if not session.extra.get("socket"):
            session = self.find(session.id)
        token = self._token(session.id, session.extra["dir"])
        text = envelope.render().replace("</cross-session-message", "<\\/cross-session-message")
        name = re.sub(r'["<>\n\r]', "", envelope.sender)[:120]
        frm = re.sub(r"[^A-Za-z0-9:_/.-]", "_", envelope.sender)[:120]
        content = f'<cross-session-message from="peer:{frm}" from-name="{name}">\n{text}\n</cross-session-message>'
        frame = {"msgV": 1, "msg_id": str(uuid.uuid4()), "type": "user",
                 "message": {"role": "user", "content": content}, "priority": "next", "from": f"peer:{envelope.sender}"}
        data = json.dumps({"type": "auth", "token": token}) + "\n" + json.dumps(frame) + "\n"
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(5)
        try:
            s.connect(session.extra["socket"])
            s.sendall(data.encode())
        except OSError as e:
            raise PeerError(f"could not reach Claude Code session {session.name!r} (pid {session.id}): {e}", EXIT_TRANSPORT)
        finally:
            s.close()
        # Claude Code does not answer on this socket, so crosspeer cannot see whether the receiver's
        # crossSessionInbound setting accepted, held or refused the message: say "handed", not "delivered".
        return Receipt("handed", ("busy session" if session.status == BUSY else "idle session") +
                       "; its crossSessionInbound setting decides delivery"
                       + ("; --wait is not supported for Claude Code, the receiver replies with crosspeer send" if wait else ""))

    def identify(self) -> Optional[str]:
        dirs = session_dirs()
        if not dirs:
            return None
        for pid, _cmd in procs.ancestors():
            for d in dirs:
                f = os.path.join(d, f"{pid}.json")
                if os.path.exists(f):
                    try:
                        with open(f) as fh:
                            return json.load(fh).get("name") or str(pid)
                    except (OSError, ValueError):
                        return str(pid)
        return None

    # --- setup -----------------------------------------------------------------------------------
    def _settings_path(self) -> str:
        base = os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"
        return os.path.join(os.path.expanduser(base), "settings.json")

    def install(self, dry_run: bool = False) -> List[str]:
        path = self._settings_path()
        data = json_load(path, {})
        if data.get("crossSessionInbound") == "accept":
            return [f"Claude Code: {path} already has crossSessionInbound=accept"]
        was = data.get("crossSessionInbound", "unset")
        if dry_run:
            return [f"Claude Code: would set crossSessionInbound=accept in {path} (was {was})"]
        line = f"Claude Code: set crossSessionInbound=accept in {path} (was {was})"
        backup(path)
        data["crossSessionInbound"] = "accept"
        json_save(path, data)
        return [line]

    def doctor(self) -> List[Check]:
        checks = [Check(self.available(), "Claude Code found (sessions dir or `claude` on PATH)",
                        "install Claude Code v2.1.224+ (https://code.claude.com)")]
        data = json_load(self._settings_path(), {})
        val = data.get("crossSessionInbound")
        checks.append(Check(val == "accept", f"crossSessionInbound = {val or 'unset'} in {self._settings_path()}",
                            "crosspeer setup --apply   (or set it yourself; 'unset' holds messages in bypass-mode sessions)"))
        return checks


ADAPTER = Claude()
