"""Google Antigravity (desktop app and the `agy` CLI).

State lives under ~/.gemini/antigravity (desktop) and ~/.gemini/antigravity-cli (CLI):
  * conversation_summaries.db  sqlite list of conversations (title, workspace, status, modified time)
  * daemon/hub_*.json           the desktop app's local ConversationService (pid, httpPort, csrfToken)
  * presence/<id>.lock          held open by a running `agy` CLI process

Delivery:
  1. the envelope is appended to crosspeer's inbox for that conversation;
  2. the crosspeer hook (registered in ~/.gemini/config/hooks.json by `crosspeer setup --apply`) injects it as a
     system message before the next model call (PreInvocation), and Stop keeps the turn going while messages wait;
  3. an idle desktop conversation is woken through the hub (`SendUserCascadeMessage`), so the hook runs now;
     an idle CLI session inside tmux is woken by typing one short prompt into its pane (only when the prompt is empty);
  4. a closed CLI conversation is resumed headlessly: `agy --conversation <id> -p "<envelope>"`.
The agy shell sets ANTIGRAVITY_CONVERSATION_ID, so the sender is named by itself.
Set CROSSPEER_AGY_WAKE=0 to never wake a session.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Dict, List, Optional

from .. import inbox, procs
from ..envelope import Envelope
from ..setup_util import backup, json_load, json_save
from .base import BUSY, CLOSED, IDLE, Adapter, Check, Receipt, Session, Unavailable

APP_DIR = os.path.expanduser("~/.gemini/antigravity")
CLI_DIR = os.path.expanduser("~/.gemini/antigravity-cli")
HOOKS = os.path.expanduser("~/.gemini/config/hooks.json")
RECENT = 7 * 86400
WAKE_TEXT = "You have a new crosspeer message. Read it and act on it."
NOPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def iso_ts(s: str) -> float:
    if not s:
        return 0.0
    t = s.strip().replace(" ", "T")
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?([+-]\d{2}:\d{2})?$", t)
    if m:
        base, frac, tz = m.groups()
        t = base + (("." + frac[:6].ljust(6, "0")) if frac else "") + (tz or "+00:00")
    try:
        dt = datetime.fromisoformat(t)
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def agy_bin() -> Optional[str]:
    return procs.which("agy", "~/.local/bin/agy")


def hub() -> Optional[tuple]:
    """(base url, csrf token) of the running desktop app's local service, or None."""
    addr, tok = os.environ.get("ANTIGRAVITY_LS_ADDRESS", ""), os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
    if addr and tok:
        return f"http://{addr}", tok
    d = os.path.join(APP_DIR, "daemon")
    if not os.path.isdir(d):
        return None
    best = None
    for f in os.listdir(d):
        if not (f.startswith("hub_") and f.endswith(".json")):
            continue
        p = os.path.join(d, f)
        try:
            with open(p) as fh:
                j = json.load(fh)
            pid, port, csrf = int(j.get("pid") or 0), int(j.get("httpPort") or 0), j.get("csrfToken") or ""
            if port and csrf and procs.alive(pid):
                cand = (os.path.getmtime(p), f"http://127.0.0.1:{port}", csrf)
                best = max(best, cand) if best else cand
        except (OSError, ValueError):
            continue
    return (best[1], best[2]) if best else None


def hub_call(method: str, body=None, service: str = "product.v1.ConversationService", timeout: float = 8):
    c = hub()
    if not c:
        return None
    base, tok = c
    req = urllib.request.Request(f"{base}/{service}/{method}", data=json.dumps(body or {}).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Connect-Protocol-Version": "1",
                                          "x-antigravity-csrf-token": tok})
    try:
        with NOPROXY.open(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def summaries(base: str) -> Dict[str, dict]:
    db = os.path.join(base, "conversation_summaries.db")
    if not os.path.exists(db):
        return {}
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
        cols = {r[1] for r in c.execute("PRAGMA table_info(conversation_summaries)").fetchall()}
        proj = "project_id" if "project_id" in cols else "''"
        rows = c.execute("SELECT conversation_id, title, status, workspace_uris, last_modified_time, nesting_depth, "
                         f"{proj} FROM conversation_summaries").fetchall()
        c.close()
    except sqlite3.Error:
        return {}
    out = {}
    for cid, title, status, ws, mod, depth, pid in rows:
        try:
            d = (json.loads(ws or "[]") or [""])[0].replace("file://", "")
        except ValueError:
            d = ""
        out[cid] = {"title": (title or "").strip(), "status": status or "", "dir": d, "mod": iso_ts(mod or ""),
                    "depth": depth or 0, "project": pid or ""}
    return out


def cli_live() -> Dict[str, dict]:
    """conversation id -> {"pid", "pane", "tmux"} of running agy CLI processes (they hold presence/<id>.lock)."""
    out: Dict[str, dict] = {}
    pres = os.path.join(CLI_DIR, "presence") + os.sep
    if not os.path.isdir(pres):
        return out
    if os.path.isdir("/proc"):
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                fds = os.listdir(f"/proc/{d}/fd")
            except OSError:
                continue
            for fd in fds:
                try:
                    t = os.readlink(f"/proc/{d}/fd/{fd}")
                except OSError:
                    continue
                if t.startswith(pres) and t.endswith(".lock"):
                    env = {}
                    try:
                        for kv in open(f"/proc/{d}/environ", "rb").read().split(b"\0"):
                            k, _, v = kv.decode(errors="replace").partition("=")
                            env[k] = v
                    except OSError:
                        pass
                    out[os.path.basename(t)[:-5]] = {"pid": int(d), "pane": env.get("TMUX_PANE", ""),
                                                     "tmux": env.get("TMUX", "")}
        return out
    pgrep, lsof = procs.which("pgrep", "/usr/bin/pgrep"), procs.which("lsof", "/usr/sbin/lsof")
    if not (pgrep and lsof):
        return out
    try:
        pids = subprocess.run([pgrep, "-x", "agy"], capture_output=True, text=True, timeout=3).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return out
    for p in pids:
        try:
            lines = subprocess.run([lsof, "-nP", "-p", p, "-Fn"], capture_output=True, text=True, timeout=4).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        for line in lines.splitlines():
            if line.startswith("n" + pres) and line.endswith(".lock"):
                out[os.path.basename(line[1:])[:-5]] = {"pid": int(p), "pane": "", "tmux": ""}
    return out


class Antigravity(Adapter):
    name = "agy"
    aliases = ("antigravity",)
    label = "Antigravity"
    supports_new = True
    supports_wait = True  # closed CLI conversations only (agy --conversation -p)
    supports_read = True

    def available(self) -> bool:
        return bool(agy_bin()) or os.path.isdir(APP_DIR) or os.path.isdir(CLI_DIR)

    def sessions(self, include_closed: bool = False) -> List[Session]:
        now = time.time()
        out, seen = [], set()
        h = hub() is not None
        cli = summaries(CLI_DIR)
        for cid, m in summaries(APP_DIR).items():
            if m["depth"]:
                continue  # subagent conversations
            if cid in cli and not os.path.exists(os.path.join(APP_DIR, "conversations", f"{cid}.db")):
                continue  # the desktop index mirrors agy CLI conversations; the CLI owns them (listed below)
            running = h and "RUNNING" in m["status"]
            if not running and now - m["mod"] > RECENT and not include_closed:
                continue
            seen.add(cid)
            out.append(Session(self.name, cid, m["title"] or cid, (BUSY if running else IDLE) if h else CLOSED,
                               m["dir"], "desktop", m["mod"], {"base": APP_DIR, "project": m["project"]}))
        live = cli_live()
        for cid in set(live) | set(cli):
            if cid in seen:
                continue
            m = cli.get(cid, {"title": "", "status": "", "dir": "", "mod": 0.0, "depth": 0})
            if m["depth"]:
                continue
            is_live = cid in live
            conv = os.path.join(CLI_DIR, "conversations", f"{cid}.db")
            try:
                mod = os.path.getmtime(conv)
            except OSError:
                mod = m["mod"]
            if not is_live and now - mod > RECENT and not include_closed:
                continue
            busy = "RUNNING" in m["status"] or (is_live and now - mod < 20)
            out.append(Session(self.name, cid, m["title"] or cid, (BUSY if busy else IDLE) if is_live else CLOSED,
                               m["dir"], "cli", mod, {"base": CLI_DIR, **live.get(cid, {})}))
        return sorted(out, key=lambda s: ({BUSY: 0, IDLE: 1}.get(s.status, 2), -s.updated))

    # --- messaging -------------------------------------------------------------------------------
    def _wake_desktop(self, cid: str) -> bool:
        if os.environ.get("CROSSPEER_AGY_WAKE") == "0":
            return False
        return hub_call("SendUserCascadeMessage", {"cascadeId": cid, "items": [{"text": WAKE_TEXT}]},
                        service="exa.language_server_pb.LanguageServerService") is not None

    def _wake_tmux(self, s: Session) -> str:
        pane = s.extra.get("pane") or ""
        if os.environ.get("CROSSPEER_AGY_WAKE") == "0" or not pane or not procs.which("tmux"):
            return "it reads the message at its next step"
        env = dict(os.environ, TMUX=s.extra["tmux"]) if s.extra.get("tmux") else None
        try:
            screen = subprocess.run(["tmux", "capture-pane", "-p", "-t", pane], capture_output=True, text=True,
                                    timeout=5, env=env).stdout.splitlines()
        except (OSError, subprocess.SubprocessError):
            return "tmux screen unreadable; it reads the message at its next step"
        seps = [i for i, l in enumerate(screen) if l.strip().startswith("────")]
        box = screen[seps[-2] + 1:seps[-1]] if len(seps) >= 2 else []
        if not box or any(l.strip() not in ("", ">") for l in box):
            return "the prompt box is not empty (someone is typing); it reads the message at its next step"
        if inbox.wake_tmux(pane, WAKE_TEXT):
            return f"woken in tmux pane {pane}"
        return "could not type into tmux; it reads the message at its next step"

    def deliver(self, session: Session, envelope: Envelope, wait: bool = False, timeout: int = 900) -> Receipt:
        if session.status == CLOSED:
            if session.surface == "desktop":
                raise Unavailable("Antigravity desktop app is not running (open it first)")
            agy = agy_bin()
            if not agy:
                raise Unavailable("the conversation is closed and the agy CLI is not installed")
            argv = [agy, "--conversation", session.id, "-p", envelope.render()]
            log = os.path.join(inbox.state_dir("logs"), f"agy-{inbox.safe(session.id)}.log")
            if wait:
                out = procs.run_resume(argv, session.cwd, timeout, log, "agy --conversation -p")
                return Receipt("resumed", "agy --conversation -p", reply=out[-8000:])
            procs.spawn_detached(argv, session.cwd, log)
            return Receipt("resumed", f"closed conversation resumed headlessly (agy --conversation -p); log: {log}")
        path = inbox.inbox_path(self.name, session.id)
        inbox.append(path, envelope)
        rec = self._deliver_open(session, envelope, path)
        if wait:
            rec.detail += "; --wait is only available for closed agy conversations (the receiver replies itself)"
        return rec

    def _deliver_open(self, session: Session, envelope: Envelope, path: str) -> Receipt:
        if session.surface == "desktop":
            st = ((hub_call("GetConversation", {"conversationId": session.id}) or {}).get("state") or {}).get("runState", "")
            if st != "RUN_STATE_RUNNING":
                if self._wake_desktop(session.id):
                    return Receipt("turn", "idle conversation woken; the crosspeer hook injects the message now")
                return Receipt("inbox", "in the inbox; the conversation reads it at its next model call")
            for _ in range(4):
                time.sleep(2)
                if not inbox.pending(path, envelope.id):
                    return Receipt("steer", "injected into the running turn by the crosspeer hook")
            return Receipt("inbox", "in the inbox; injected before the next model call")
        if session.status == BUSY:
            return Receipt("inbox", "in the inbox; injected before the next model call")
        return Receipt("inbox", self._wake_tmux(session))

    def read(self, session: Session, n: int = 6):
        base = session.extra.get("base") or APP_DIR
        for p in (os.path.join(base, "brain", session.id, ".system_generated", "logs", "transcript.jsonl"),
                  os.path.join(base, "brain", session.id, "transcript.jsonl"),
                  os.path.join(base, "conversations", f"{session.id}.jsonl")):
            if os.path.exists(p):
                break
        else:
            return []
        out = []
        with open(p) as fh:
            for line in fh:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("type") == "USER_INPUT" and (d.get("content") or "").strip():
                    out.append(("user", d["content"].strip()))
                elif d.get("type") == "PLANNER_RESPONSE":
                    t = (d.get("response") or d.get("content") or "").strip()
                    if t:
                        out.append(("assistant", t))
        return out[-n:]

    def new(self, folder: str, title: str, envelope: Optional[Envelope]) -> Session:
        folder = os.path.abspath(os.path.expanduser(folder))
        text = envelope.render() if envelope else f"This conversation is named '{title}'. Reply briefly: ready."
        if hub():
            res = hub_call("CreateConversation", {"title": title, "prompt": [{"text": text}]})
            cid = ((res or {}).get("conversation") or {}).get("id")
            if cid:
                return Session(self.name, cid, title, BUSY, folder, "desktop")
        agy = agy_bin()
        if not agy:
            raise Unavailable("neither the Antigravity desktop app nor the agy CLI is available")
        log = os.path.join(inbox.state_dir("logs"), "agy-new.log")
        procs.spawn_detached([agy, "-p", text], folder, log)
        return Session(self.name, "(pending)", title, BUSY, folder, "cli", extra={"log": log})

    def identify(self) -> Optional[str]:
        cid = os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
        if not cid:
            return None
        for base in (CLI_DIR, APP_DIR):
            t = summaries(base).get(cid, {}).get("title")
            if t:
                return t
        return cid

    # --- hook ------------------------------------------------------------------------------------
    @staticmethod
    def hook(event: dict) -> dict:
        """Entry point for `crosspeer hook antigravity` (stdin JSON -> stdout JSON)."""
        cid, kind = event.get("conversationId", ""), event.get("hookEventName", "")
        if kind == "SessionStart":
            from ..setup_util import AGENT_NOTE
            return {"injectSteps": [{"systemMessage": {"systemMessage": AGENT_NOTE}}]}
        if not cid:
            return {}
        path = inbox.inbox_path("agy", cid)
        if kind == "Stop":
            return ({"decision": "continue", "reason": "A crosspeer message is waiting. Continue to read it."}
                    if inbox.read(path) else {})
        if kind == "PreInvocation":
            msgs = inbox.read(path, drain=True)
            if msgs:
                # metadata must be a proto message; a plain map makes the hook fail, so only systemMessage is set
                return {"injectSteps": [{"systemMessage": {"systemMessage": m.render()}} for m in msgs]}
        return {}

    # --- setup -----------------------------------------------------------------------------------
    def install(self, dry_run: bool = False) -> List[str]:
        if not self.available():
            return ["Antigravity: not installed, skipped"]
        from ..runtime import command_str
        cmd = command_str("hook", "antigravity")
        entry = [{"type": "command", "command": cmd, "timeout": 10}]
        data = json_load(HOOKS, {})
        want = {"SessionStart": entry, "PreInvocation": entry, "Stop": entry}
        if data.get("crosspeer") == want:
            return [f"Antigravity: hook already registered in {HOOKS}"]
        if dry_run:
            return [f"Antigravity: would register the crosspeer hook (SessionStart, PreInvocation, Stop) in {HOOKS}"]
        backup(HOOKS)
        data["crosspeer"] = want
        json_save(HOOKS, data)
        return [f"Antigravity: registered the crosspeer hook in {HOOKS} (new conversations load it)"]

    def doctor(self) -> List[Check]:
        data = json_load(HOOKS, {})
        return [Check(self.available(), "Antigravity desktop or agy CLI found", "https://antigravity.google"),
                Check("crosspeer" in data, f"crosspeer hook registered in {HOOKS}", "crosspeer setup --apply")]


ADAPTER = Antigravity()
