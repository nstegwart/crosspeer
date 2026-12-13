"""OpenAI Codex (CLI/TUI, `codex exec`, IDE extension, desktop app).

Codex runs an app-server: JSON-RPC over a WebSocket on a Unix socket, one daemon per Codex home
(`<CODEX_HOME>/app-server-control/app-server-control.sock`; start it with `codex app-server daemon start`). Every
interactive `codex` session that attaches to the daemon is a thread in it. crosspeer speaks the protocol with a
small stdlib WebSocket client, so no Codex login, token or extra package is involved.

Delivery:
  * busy thread  -> `turn/steer` with the id of the turn in progress (joins the running turn at its next step)
  * idle thread  -> `turn/start` (starts a turn; the turn keeps running after crosspeer disconnects)
  * closed thread-> `thread/resume`, then `turn/start`
  * a thread owned by the desktop app (it runs its own app-server, so the shared daemon cannot write to it):
    `thread/queue/add` on the shared queue + the `codex://threads/wake/<id>` URL, then crosspeer watches for the
    message to appear in the thread. If it does not within a few seconds the receipt says "queued", not "delivered".
    crosspeer never resumes a desktop-owned thread in the daemon (that would take its writer lock).

A Codex shell tool sets CODEX_THREAD_ID, so the sender is named by itself. Codex does not expand @imports in
AGENTS.md, so `crosspeer setup --apply` writes the how-to block into ~/.codex/AGENTS.md itself.
"""
from __future__ import annotations

import base64
import json
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import uuid
from typing import List, Optional, Tuple

from .. import procs
from ..envelope import Envelope
from .base import (BUSY, CLOSED, EXIT_TRANSPORT, IDLE, UNKNOWN, Adapter, Check, DeliveryTimeout, NotFound, PeerError,
                   Receipt, Session, Unavailable, pick)

STATUS = {"idle": IDLE, "notLoaded": CLOSED, "active": BUSY}
RECENT = 7 * 86400
DESKTOP_BUNDLE = os.environ.get("CROSSPEER_CODEX_DESKTOP_BUNDLE", "com.openai.codex")
_XOR = tuple(bytes(n ^ b for n in range(256)) for b in range(256))


def short_path(path: str) -> str:
    """AF_UNIX paths are limited to ~104 bytes on macOS (108 on Linux). A Codex home under
    ~/Library/Application Support/... is longer, so connect through a short private symlink instead."""
    if len(path.encode()) < 100:
        return path
    import hashlib
    import tempfile
    d = os.path.join(tempfile.gettempdir() if len(tempfile.gettempdir()) < 40 else "/tmp", f"crosspeer-{os.getuid()}")
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    except OSError:
        return path
    try:
        st = os.lstat(d)  # a shared /tmp: the directory must be a real one, ours, and private
    except OSError:
        return path
    import stat as stat_mod
    if not stat_mod.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PeerError(f"{d} is not a private directory owned by you; remove it and try again", EXIT_TRANSPORT)
    link = os.path.join(d, hashlib.sha1(path.encode()).hexdigest()[:12] + ".sock")
    try:
        if os.path.realpath(link) != os.path.realpath(path):
            if os.path.lexists(link):
                os.remove(link)
            os.symlink(path, link)
    except OSError:
        return path
    return link


class WebSocket:
    """Minimal client over a Unix socket: text frames, masking, ping/pong, fragments."""

    def __init__(self, path: str, timeout: float = 15):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.lock = threading.Lock()
        self.s.settimeout(timeout)
        self.s.connect(short_path(path))
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise OSError("websocket handshake closed")
            buf += chunk
        self.taken = b""
        head, _, self.buf = buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise OSError("websocket handshake refused")

    def _read(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise OSError("socket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        self.taken += out
        return out

    def send(self, obj) -> None:
        data = json.dumps(obj).encode()
        n = len(data)
        head = bytes([0x81])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        masked = bytearray(data)
        for i, b in enumerate(mask):
            masked[i::4] = data[i::4].translate(_XOR[b])
        with self.lock:
            self.s.sendall(head + mask + bytes(masked))

    def recv(self):
        """One whole message. If a socket timeout interrupts a frame, the bytes read so far go back into the
        buffer, so the next recv() starts at the same frame header instead of parsing payload as a header."""
        self.taken = b""
        try:
            return self._recv()
        except socket.timeout:
            self.buf = self.taken + self.buf
            raise
        finally:
            self.taken = b""

    def _recv(self):
        msg = b""
        while True:
            start = len(self.taken)
            b0, b1 = self._read(2)
            op, fin, n = b0 & 0x0F, b0 & 0x80, b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(n)
            if op == 0x9:  # ping
                with self.lock:
                    self.s.sendall(bytes([0x8A, 0x80 | len(payload)]) + b"\0\0\0\0" + payload)
                self.taken = self.taken[:start]  # answered: never replay this ping after a timeout
                continue
            if op == 0x8:
                raise OSError("server closed the websocket")
            if op in (0x0, 0x1, 0x2):
                msg += payload
                if fin:
                    return json.loads(msg)

    def close(self) -> None:
        try:
            self.s.close()
        except OSError:
            pass


class Rpc:
    def __init__(self, home: str, path: str):
        self.home, self.path = home, path
        self.ws = WebSocket(path)
        self.n = 0
        self.call("initialize", {"clientInfo": {"name": "crosspeer", "title": "crosspeer", "version": "1"},
                                 "capabilities": {"experimentalApi": True}})
        self.ws.send({"method": "initialized"})

    def call(self, method: str, params=None, timeout: float = 90):
        self.n += 1
        mid = self.n
        msg = {"method": method, "id": mid}
        if params is not None:
            msg["params"] = params
        self.ws.send(msg)
        self.ws.s.settimeout(timeout)
        end = time.time() + timeout
        while time.time() < end:
            m = self.ws.recv()
            if m.get("id") == mid and ("result" in m or "error" in m):
                if "error" in m:
                    raise RuntimeError(f"{method}: {json.dumps(m['error'])[:300]}")
                return m["result"]
        raise TimeoutError(method)

    def close(self) -> None:
        self.ws.close()


def homes() -> List[str]:
    """Codex homes on this machine, the one this process runs under first. CODEX_HOME can point at a wrapper's
    private home (e.g. an IDE's runtime copy); ~/.codex is the user's default and holds the desktop app's threads."""
    out = []
    for h in (os.environ.get("CODEX_HOME"), "~/.codex"):
        if h:
            h = os.path.realpath(os.path.expanduser(h))
            if os.path.isdir(h) and h not in out:
                out.append(h)
    for extra in (os.environ.get("CROSSPEER_CODEX_HOMES") or "").split(os.pathsep):
        if extra:
            h = os.path.realpath(os.path.expanduser(extra))
            if os.path.isdir(h) and h not in out:
                out.append(h)
    return out


def sock_path(home: str) -> str:
    return os.path.join(home, "app-server-control", "app-server-control.sock")


def codex_bin() -> Optional[str]:
    return procs.which("codex", "~/.local/bin/codex", "/opt/homebrew/bin/codex", "/usr/local/bin/codex")


def desktop_running() -> bool:
    """The Codex desktop app runs its own app-server; threads it owns must not be resumed in the shared daemon."""
    if os.environ.get("CROSSPEER_CODEX_DESKTOP") in ("0", "1"):
        return os.environ["CROSSPEER_CODEX_DESKTOP"] == "1"
    if sys.platform != "darwin":
        return False
    try:
        out = subprocess.run(["/usr/bin/osascript", "-e",
                              f'application id "{DESKTOP_BUNDLE}" is running'],
                             capture_output=True, text=True, timeout=5).stdout.strip()
        return out == "true"
    except (OSError, subprocess.SubprocessError):
        return False


class Codex(Adapter):
    name = "codex"
    aliases = ("cx",)
    label = "Codex"
    supports_wait = True
    supports_new = True
    supports_read = True

    def available(self) -> bool:
        return bool(codex_bin()) or any(os.path.exists(sock_path(h)) for h in homes())

    def _open(self, start: bool) -> List[Rpc]:
        rpcs = []
        for h in homes():
            if os.path.exists(sock_path(h)):
                try:
                    rpcs.append(Rpc(h, sock_path(h)))
                except (OSError, RuntimeError, TimeoutError):
                    pass
        if rpcs or not start:
            return rpcs
        codex = codex_bin()
        if not codex:
            raise Unavailable("Codex is not installed on this machine")
        hs = homes() or [os.path.expanduser("~/.codex")]
        default = os.path.realpath(os.path.expanduser("~/.codex"))
        logged_in = [h for h in hs if os.path.exists(os.path.join(h, "auth.json"))]
        home = default if default in logged_in else (logged_in or hs)[0]
        try:
            subprocess.run([codex, "app-server", "daemon", "start"], capture_output=True, timeout=60,
                           env={**procs.clean_env(), "CODEX_HOME": home})
        except subprocess.TimeoutExpired:
            raise Unavailable("the Codex app-server did not start within 60 s (try: codex app-server daemon start)")
        except OSError as e:
            raise Unavailable(f"could not start the Codex app-server: {e}")
        err = None
        for _ in range(20):
            time.sleep(0.5)
            try:
                return [Rpc(home, sock_path(home))]
            except (OSError, RuntimeError, TimeoutError) as e:
                err = e
        raise Unavailable(f"Codex app-server daemon did not answer in {home}: {err}")

    @staticmethod
    def _threads(rpc: Rpc, limit: int = 200, search: Optional[str] = None) -> List[Session]:
        params = {"limit": limit}
        if search:
            params["searchTerm"] = search
        out = []
        for t in rpc.call("thread/list", params).get("data") or []:
            st = (t.get("status") or {}).get("type") or ""
            preview = " ".join((t.get("preview") or "").split())
            out.append(Session(harness="codex", id=t["id"], name=t.get("name") or preview[:50] or t["id"][:8],
                               status=STATUS.get(st, UNKNOWN), cwd=t.get("cwd") or "",
                               surface=str(t.get("source") or ""), updated=float(t.get("updatedAt") or 0),
                               extra={"home": rpc.home, "preview": preview, "named": bool(t.get("name"))}))
        return out

    def sessions(self, include_closed: bool = False) -> List[Session]:
        rows = []
        for rpc in self._open(start=False):
            try:
                rows += self._threads(rpc, 80)
            except (OSError, RuntimeError, TimeoutError):
                pass
            finally:
                rpc.close()
        now = time.time()
        rows = [r for r in rows if r.status != CLOSED or (include_closed or now - r.updated < RECENT)]
        seen, uniq = set(), []
        for r in sorted(rows, key=lambda r: -r.updated):
            if r.id not in seen:
                seen.add(r.id)
                uniq.append(r)
        return uniq[:40]

    def _find(self, rpcs: List[Rpc], query: str) -> Tuple[Rpc, Session]:
        pairs = [(rpc, s) for rpc in rpcs for s in self._threads(rpc, 300)]
        try:
            hit = pick([s for _, s in pairs], query, self.label)
        except NotFound:
            ql = query.lower()
            by_preview = [(r, s) for r, s in pairs if ql in s.extra.get("preview", "").lower()]
            if len({s.id for _, s in by_preview}) == 1:
                return by_preview[0]
            if re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", ql):
                for rpc in rpcs:  # a thread with no turn yet is not listed, but its id still resolves
                    try:
                        th = rpc.call("thread/read", {"threadId": query}).get("thread") or {}
                    except (OSError, RuntimeError, TimeoutError):
                        continue
                    st = (th.get("status") or {}).get("type") or ""
                    return rpc, Session("codex", query, th.get("name") or query[:8], STATUS.get(st, UNKNOWN),
                                        th.get("cwd") or "", extra={"home": rpc.home})
            raise
        for rpc, s in sorted(pairs, key=lambda p: {BUSY: 0, IDLE: 1}.get(p[1].status, 2)):
            if s.id == hit.id:
                return rpc, s
        raise NotFound(f"Codex thread {hit.id} vanished")

    def find(self, query: str) -> Session:
        rpcs = self._open(start=True)
        try:
            return self._find(rpcs, query)[1]
        finally:
            for r in rpcs:
                r.close()

    # --- messaging -------------------------------------------------------------------------------
    @staticmethod
    def _steer(rpc: Rpc, tid: str, inputs, state: Optional[dict] = None) -> Optional[str]:
        th = rpc.call("thread/read", {"threadId": tid}).get("thread", {})
        if (th.get("status") or {}).get("type") != "active":
            return None
        try:
            turns = rpc.call("thread/turns/list", {"threadId": tid, "sortDirection": "desc", "limit": 2}).get("data", [])
        except RuntimeError as e:
            if "method not found" in str(e).lower() or "-32601" in str(e):
                return None  # older app-server: turn/start merges into the running turn
            raise
        turn = next((t for t in turns if t.get("status") == "inProgress"), None)
        if not turn:
            return None
        if state is not None:
            state["sent"] = True
        try:
            res = rpc.call("turn/steer", {"threadId": tid, "expectedTurnId": turn["id"], "input": inputs})
        except RuntimeError as e:
            if any(m in str(e).lower() for m in ("no active turn", "no turn in progress", "active turn already ended")):
                return None
            raise
        if res.get("turnId") != turn["id"]:
            raise PeerError("Codex accepted the steer for a different turn; not retrying to avoid a duplicate",
                            EXIT_TRANSPORT)
        return res["turnId"]

    def _receipt(self, rpc: Rpc, tid: str, client_id: str) -> Optional[str]:
        try:
            res = rpc.call("thread/items/list", {"threadId": tid, "sortDirection": "desc", "limit": 25}, timeout=3)
        except (RuntimeError, TimeoutError, OSError):
            return None
        for entry in res.get("data") or []:
            item = entry.get("item") or {}
            if item.get("type") == "userMessage" and item.get("clientId") == client_id:
                return entry.get("turnId") or "?"
        return None

    def _desktop_queue(self, rpc: Rpc, s: Session, envelope: Envelope) -> Receipt:
        mid = str(uuid.uuid4())
        inputs = [{"type": "text", "text": envelope.render(), "text_elements": []}]
        q = rpc.call("thread/queue/add", {"threadId": s.id, "clientUserMessageId": mid, "input": inputs})
        qid = (q.get("queuedSubmission") or {}).get("id")
        if not qid:
            raise PeerError("Codex did not return a queue id; delivery state unknown, not retrying", EXIT_TRANSPORT)
        try:
            subprocess.run(["/usr/bin/open", "-g", "-b", DESKTOP_BUNDLE, f"codex://threads/wake/{s.id}"],
                           capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass  # already queued; never submit twice
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if self._receipt(rpc, s.id, mid):
                return Receipt("direct", "the Codex desktop app took it from the shared queue")
            time.sleep(0.5)
        return Receipt("queued", f"in the Codex queue (item {qid}); the desktop app takes it when its current turn ends")

    def deliver(self, session: Session, envelope: Envelope, wait: bool = False, timeout: int = 900) -> Receipt:
        state = {"sent": False}
        try:
            return self._deliver(session, envelope, wait, timeout, state)
        except PeerError:
            raise
        except (OSError, RuntimeError, TimeoutError, ValueError) as e:
            if state["sent"]:
                raise PeerError(f"Codex app-server: {e}. The message was sent; it may or may not have arrived "
                                "(not retrying)", EXIT_TRANSPORT)
            raise PeerError(f"Codex app-server: {e} (the message was not sent)", EXIT_TRANSPORT)

    def _deliver(self, session: Session, envelope: Envelope, wait: bool, timeout: int, state: dict) -> Receipt:
        rpcs = self._open(start=True)
        try:
            rpc, s = self._find(rpcs, session.id)
            inputs = [{"type": "text", "text": envelope.render()}]
            try:
                loaded = set(rpc.call("thread/loaded/list", {}).get("data") or [])
            except (OSError, RuntimeError, TimeoutError):
                loaded = set()
            resumed = False
            if s.id not in loaded:
                # CLI and `codex exec` threads are never the desktop app's; only its own threads go through its queue
                if desktop_running() and s.surface not in ("cli", "exec"):
                    state["sent"] = True
                    rec = self._desktop_queue(rpc, s, envelope)
                    if wait:
                        rec.detail += "; --wait is not available for desktop-owned threads (the receiver replies itself)"
                    return rec
                try:
                    rpc.call("thread/resume", {"threadId": s.id, "excludeTurns": True})
                    resumed = True
                except RuntimeError as e:
                    if "already has an active writer" in str(e):
                        state["sent"] = True
                        rec = self._desktop_queue(rpc, s, envelope)
                        if wait:
                            rec.detail += "; --wait is not available for desktop-owned threads (the receiver replies itself)"
                        return rec
                    raise
            turn = self._steer(rpc, s.id, inputs, state)
            started = None
            if not turn:
                state["sent"] = True
                started = ((rpc.call("turn/start", {"threadId": s.id, "input": inputs}) or {}).get("turn") or {}).get("id")
            how = "steer" if turn else ("resumed" if resumed else "turn")
            rec = Receipt(how, ("closed thread resumed; " if resumed else "") + "accepted by the Codex app-server"
                          + (f" (turn {turn})" if turn else ""))
            if wait:
                try:
                    rec.reply = self._wait(rpc, s.id, turn or started, envelope.render(), timeout)
                except (OSError, RuntimeError, TimeoutError, ValueError) as e:
                    raise PeerError(f"delivered to Codex ({rec.how}), but waiting for the reply failed: {e}. "
                                    f"See: crosspeer read codex:{s.id}", EXIT_TRANSPORT)
            return rec
        finally:
            for r in rpcs:
                r.close()

    @staticmethod
    def _answer(items, sent: str) -> str:
        """Agent messages after our own message in a turn (a steered turn also holds earlier work)."""
        start = 0
        for i, it in enumerate(items):
            if it.get("type") == "userMessage" and any(sent[:200] in (c.get("text") or "")
                                                       for c in it.get("content") or []):
                start = i + 1
        return "\n\n".join(it.get("text") or "" for it in items[start:]
                            if it.get("type") == "agentMessage" and it.get("text"))

    @classmethod
    def _wait(cls, rpc: Rpc, tid: str, turn_id: Optional[str], sent: str, timeout: int) -> str:
        """Return the reply when the turn ends. Notifications are the fast path; polling the turn covers
        connections that do not get them (for example a thread another client loaded first)."""
        end = time.time() + timeout
        next_poll = time.time() + 5
        while time.time() < end:
            rpc.ws.s.settimeout(max(0.5, min(end, next_poll) - time.time()))
            try:
                m = rpc.ws.recv()
            except socket.timeout:
                m = None
            if m:
                p = m.get("params") or {}
                if m.get("method") == "turn/completed" and p.get("threadId") == tid:
                    t = p.get("turn") or {}
                    if not turn_id or t.get("id") == turn_id:
                        if t.get("items"):
                            return cls._answer(t["items"], sent)
                        next_poll = 0  # the notification carried no items; read the turn below
            if time.time() >= next_poll:
                next_poll = time.time() + 5
                try:
                    turns = rpc.call("thread/turns/list", {"threadId": tid, "sortDirection": "desc", "limit": 3,
                                                           "itemsView": "full"}, timeout=30).get("data") or []
                except (RuntimeError, TimeoutError, socket.timeout):
                    continue
                t = next((t for t in turns if t.get("id") == turn_id), None) if turn_id else (turns[:1] or [None])[0]
                if t and t.get("status") and t.get("status") != "inProgress":
                    if t.get("status") != "completed" and t.get("error"):
                        raise PeerError(f"the Codex turn ended with {t['status']}: {json.dumps(t['error'])[:200]}",
                                        EXIT_TRANSPORT)
                    return cls._answer(t.get("items") or [], sent)
        raise DeliveryTimeout(f"Codex still working after {timeout}s; see: crosspeer read codex:{tid}")

    def read(self, session: Session, n: int = 6):
        rpcs = self._open(start=True)
        try:
            rpc, s = self._find(rpcs, session.id)
            th = rpc.call("thread/read", {"threadId": s.id, "includeTurns": True})["thread"]
            msgs = []
            for turn in th.get("turns") or []:
                for it in turn.get("items") or []:
                    if it.get("type") == "userMessage":
                        msgs.append(("user", "\n".join(c.get("text", "") for c in it.get("content") or []
                                                       if c.get("type") == "text")))
                    elif it.get("type") == "agentMessage":
                        msgs.append(("assistant", it.get("text") or ""))
            return [m for m in msgs if m[1]][-n:]
        finally:
            for r in rpcs:
                r.close()

    def new(self, folder: str, title: str, envelope: Optional[Envelope]) -> Session:
        folder = os.path.abspath(os.path.expanduser(folder))
        rpcs = self._open(start=True)
        try:
            rpc = rpcs[0]
            tid = rpc.call("thread/start", {"cwd": folder})["thread"]["id"]
            rpc.call("thread/name/set", {"threadId": tid, "name": title})
            if envelope:
                rpc.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": envelope.render()}]})
            return Session(self.name, tid, title, BUSY if envelope else IDLE, folder, "app-server")
        finally:
            for r in rpcs:
                r.close()

    def identify(self) -> Optional[str]:
        tid = os.environ.get("CODEX_THREAD_ID")
        if not tid:
            return None
        try:
            for rpc in self._open(start=False):
                try:
                    for s in self._threads(rpc, 300):
                        if s.id == tid and s.extra.get("named"):
                            return s.name
                finally:
                    rpc.close()
        except PeerError:
            pass
        return tid

    # --- setup -----------------------------------------------------------------------------------
    def install(self, dry_run: bool = False) -> List[str]:
        from ..setup_util import AGENT_NOTE, upsert_block
        out, done = [], set()
        for h in homes() or ([os.path.expanduser("~/.codex")] if codex_bin() else []):
            path = os.path.realpath(os.path.join(h, "AGENTS.md"))  # one Codex home often links to another's file
            if path in done:
                continue
            done.add(path)
            state = upsert_block(path, AGENT_NOTE, dry_run)
            out.append(f"Codex: {'would update' if dry_run and state != 'unchanged' else state} crosspeer note in {path}")
        return out or ["Codex: not installed, skipped"]

    def doctor(self) -> List[Check]:
        checks = [Check(bool(codex_bin()), "codex CLI found", "https://github.com/openai/codex")]
        live = self._open(start=False)
        for r in live:
            r.close()
        checks.append(Check(bool(live), "Codex app-server daemon answers" + (f" ({live[0].home})" if live else
                            " (not running now; crosspeer send starts it, and list shows Codex threads while it runs)"),
                            warn=not live))
        return checks


ADAPTER = Codex()
