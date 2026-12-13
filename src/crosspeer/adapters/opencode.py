"""OpenCode (desktop app, `opencode serve`, TUI attached to a server).

OpenCode exposes an HTTP API (`/api/session`, `/api/session/active`, `/api/session/<id>/prompt`, ...; schema at
`<server>/openapi.json`). The desktop app starts `opencode-cli serve` on a random 127.0.0.1 port, protected by HTTP
basic auth with the password in ~/.config/opencode/service.json. crosspeer finds the server in this order:

  1. $OPENCODE_URL (+ $OPENCODE_SERVER_USERNAME / $OPENCODE_SERVER_PASSWORD)
  2. a listening `opencode` / `opencode-cli serve` process on 127.0.0.1 (via lsof)
  3. the last URL that worked, cached in $STATE/opencode-url (URL only, never the password)

A message to a busy session uses delivery "steer" (joins the running turn at its next step); to an idle session it
starts a turn. An OpenCode bash tool call sets OPENCODE_SESSION_ID, so the sender is named by itself.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from typing import List, Optional, Tuple

from .. import procs
from ..config import STATE_DIR
from ..envelope import Envelope
from .base import BUSY, EXIT_TRANSPORT, IDLE, Adapter, Check, DeliveryTimeout, PeerError, Receipt, Session, Unavailable

SERVICE_JSON = os.path.expanduser("~/.config/opencode/service.json")
URL_CACHE = os.path.join(STATE_DIR, "opencode-url")
NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
RECENT = 7 * 86400


class OpenCode(Adapter):
    name = "opencode"
    aliases = ("oc",)
    label = "OpenCode"
    supports_wait = True
    supports_new = True
    supports_read = True

    def __init__(self):
        self._conn: Optional[Tuple[str, dict]] = None
        self._probed = False

    # --- connection ------------------------------------------------------------------------------
    def _password(self) -> Tuple[str, str]:
        user = os.environ.get("OPENCODE_SERVER_USERNAME", "opencode")
        pw = os.environ.get("OPENCODE_SERVER_PASSWORD")
        if pw is None:
            try:
                with open(SERVICE_JSON) as fh:
                    pw = json.load(fh).get("password") or ""
            except (OSError, ValueError):
                pw = ""
        return user, pw

    def _probe(self, url: str, headers: dict) -> bool:
        try:
            NOPROXY.open(urllib.request.Request(url + "/api/session/active", headers=headers), timeout=2).close()
            return True
        except (OSError, ValueError):
            return False

    def _discover_url(self) -> Optional[str]:
        lsof = procs.which("lsof", "/usr/sbin/lsof", "/usr/bin/lsof")
        pgrep = procs.which("pgrep", "/usr/bin/pgrep")
        if not (lsof and pgrep):
            return None
        try:
            pids = subprocess.run([pgrep, "-u", str(os.getuid()), "-f", "opencode(-cli)? .*serve|opencode(-cli)?$"],
                                  capture_output=True, text=True, timeout=5).stdout.split()
        except (OSError, subprocess.SubprocessError):
            return None
        for pid in pids:
            try:
                out = subprocess.run([lsof, "-nP", "-a", "-p", pid, "-iTCP", "-sTCP:LISTEN", "-Fn"],
                                     capture_output=True, text=True, timeout=5).stdout
            except (OSError, subprocess.SubprocessError):
                continue
            m = re.search(r"^n(?:127\.0\.0\.1|localhost|\[::1\]):(\d+)", out, re.M)
            if m:
                return f"http://127.0.0.1:{m.group(1)}"
        return None

    @staticmethod
    def _mine(url: str) -> bool:
        """True when the local port of url is held by an OpenCode process of this user. A cached port can be taken
        by anyone after OpenCode exits, so the password is only sent to a listener that passes this check."""
        m = re.match(r"^http://(?:127\.0\.0\.1|localhost|\[::1\]):(\d+)$", url)
        lsof = procs.which("lsof", "/usr/sbin/lsof", "/usr/bin/lsof")
        if not (m and lsof):
            return False
        try:
            out = subprocess.run([lsof, "-nP", "-a", "-u", str(os.getuid()), f"-iTCP:{m.group(1)}", "-sTCP:LISTEN",
                                  "-Fc"], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return any(l.startswith("c") and "opencode" in l.lower() for l in out.splitlines())

    def conn(self) -> Optional[Tuple[str, dict]]:
        if self._probed:
            return self._conn
        self._probed = True
        user, pw = self._password()
        headers = {"Content-Type": "application/json"}
        if pw:
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
        candidates = []  # (url, trusted): an explicit or discovered URL is trusted, a cached one must be checked
        if os.environ.get("OPENCODE_URL"):
            candidates.append((os.environ["OPENCODE_URL"].rstrip("/"), True))
        found = self._discover_url()
        if found:
            candidates.append((found, True))
        try:
            with open(URL_CACHE) as fh:
                candidates.append((fh.read().strip(), False))
        except OSError:
            pass
        for url, trusted in candidates:
            if not url:
                continue
            if not trusted and not self._mine(url):
                continue  # a cached port may now belong to anyone: no password, no message, unless OpenCode holds it
            use = headers
            if self._probe(url, use):
                try:
                    fd = os.open(URL_CACHE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "w") as fh:
                        fh.write(url)
                except OSError:
                    pass
                self._conn = (url, use)
                return self._conn
        return None

    def req(self, method: str, path: str, body=None, timeout: int = 15):
        c = self.conn()
        if not c:
            raise Unavailable("OpenCode server not found (open the OpenCode app, run `opencode serve`, or set OPENCODE_URL)")
        url, headers = c
        data = json.dumps(body).encode() if body is not None else None
        try:
            with NOPROXY.open(urllib.request.Request(url + path, data=data, headers=headers, method=method),
                              timeout=timeout) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raise PeerError(f"OpenCode refused {method} {path}: HTTP {e.code} {e.read()[:200].decode(errors='replace')}",
                            EXIT_TRANSPORT)
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise PeerError(f"OpenCode did not answer {method} {path}: {e}", EXIT_TRANSPORT)

    @staticmethod
    def _data(res):
        return res.get("data") if isinstance(res, dict) and "data" in res else res

    # --- discovery -------------------------------------------------------------------------------
    def available(self) -> bool:
        return bool(procs.which("opencode", "opencode-cli")) or os.path.exists(SERVICE_JSON) or bool(os.environ.get("OPENCODE_URL"))

    def sessions(self, include_closed: bool = False) -> List[Session]:
        if not self.conn():
            return []
        rows = self._data(self.req("GET", "/api/session")) or []
        active = set(self._data(self.req("GET", "/api/session/active")) or [])
        out, now = [], time.time()
        for s in rows:
            t = s.get("time") or {}
            updated = float(t.get("updated") or 0) / 1000.0
            if s["id"] not in active and now - updated > RECENT and not include_closed:
                continue
            out.append(Session(harness=self.name, id=s["id"], name=s.get("title") or s["id"],
                               status=BUSY if s["id"] in active else IDLE,
                               cwd=(s.get("location") or {}).get("directory") or s.get("directory") or "",
                               surface="server", updated=updated))
        return sorted(out, key=lambda s: -s.updated)

    # --- messaging -------------------------------------------------------------------------------
    def deliver(self, session: Session, envelope: Envelope, wait: bool = False, timeout: int = 900) -> Receipt:
        payload = {"text": envelope.render(), "resume": True}
        if session.status == BUSY:
            payload["delivery"] = os.environ.get("CROSSPEER_OPENCODE_DELIVERY", "steer")
        since = time.time()
        try:
            self.req("POST", f"/api/session/{session.id}/prompt", payload)
        except PeerError as e:
            if "did not answer" in str(e):  # sent, no answer: the server may have queued it
                raise PeerError(f"{e}. The message may or may not have arrived (not retrying)", EXIT_TRANSPORT)
            raise
        how = "steer" if session.status == BUSY else "turn"
        rec = Receipt(how, "accepted by the OpenCode server")
        if wait:
            try:
                rec.reply = self._wait(session.id, since, timeout)
            except DeliveryTimeout:
                raise
            except PeerError as e:
                raise PeerError(f"delivered to OpenCode ({how}), but waiting for the reply failed: {e}. "
                                f"See: crosspeer read opencode:{session.id}", EXIT_TRANSPORT)
        return rec

    def _texts(self, msg) -> str:
        if msg.get("type") == "user":
            return msg.get("text") or ""
        if msg.get("type") == "assistant":
            return "\n".join(b.get("text", "") for b in msg.get("content", []) if b.get("type") == "text").strip()
        return ""

    def _messages(self, sid: str, limit: int = 40):
        res = self._data(self.req("GET", f"/api/session/{sid}/message?limit={limit}&order=desc")) or []
        return sorted(res, key=lambda m: (m.get("time") or {}).get("created", 0))

    def _wait(self, sid: str, since: float, timeout: int) -> str:
        end, started = time.time() + timeout, time.time()
        while time.time() < end:
            time.sleep(2)
            if sid in set(self._data(self.req("GET", "/api/session/active")) or []):
                continue
            if time.time() - started < 4:  # the prompt may not have been picked up yet
                continue
            answers = [self._texts(m) for m in self._messages(sid) if m.get("type") == "assistant"
                       and (m.get("time") or {}).get("created", 0) >= since * 1000]
            return "\n\n".join(a for a in answers if a)
        raise DeliveryTimeout(f"OpenCode still working after {timeout}s; see: crosspeer read opencode:{sid}")

    def read(self, session: Session, n: int = 6):
        pairs = [(m["type"], self._texts(m)) for m in self._messages(session.id) if m.get("type") in ("user", "assistant")]
        return [p for p in pairs if p[1]][-n:]

    def new(self, folder: str, title: str, envelope: Optional[Envelope]) -> Session:
        folder = os.path.abspath(os.path.expanduser(folder))
        res = self._data(self.req("POST", "/api/session", {"title": title, "location": {"directory": folder}}))
        sid = res["id"]
        if envelope:
            self.req("POST", f"/api/session/{sid}/prompt", {"text": envelope.render(), "resume": True})
        return Session(self.name, sid, title, IDLE, folder, "server")

    def identify(self) -> Optional[str]:
        sid = os.environ.get("OPENCODE_SESSION_ID")
        if not sid:
            return None
        try:
            for s in self.sessions():
                if s.id == sid:
                    return s.name
        except PeerError:
            pass
        return sid

    # --- setup -----------------------------------------------------------------------------------
    def install(self, dry_run: bool = False) -> List[str]:
        from ..setup_util import AGENT_NOTE, upsert_block
        path = os.path.expanduser("~/.config/opencode/AGENTS.md")
        if not os.path.isdir(os.path.dirname(path)):
            return ["OpenCode: ~/.config/opencode not found, skipped"]
        state = upsert_block(path, AGENT_NOTE, dry_run)
        return [f"OpenCode: {'would update' if dry_run and state != 'unchanged' else state} crosspeer note in {path}"]

    def doctor(self) -> List[Check]:
        c = self.conn()
        return [Check(self.available(), "OpenCode installed", "https://opencode.ai"),
                Check(bool(c), "OpenCode server reachable" + (f" at {c[0]}" if c else ""),
                      "open the OpenCode app, or run `opencode serve` (or set OPENCODE_URL)")]


ADAPTER = OpenCode()
