"""File inboxes and the generic session registry.

Any harness without a native message API can still be a peer. It needs three things:

  1. a registry file  $STATE/sessions/<harness>/<id>.json   (who is live, written by `crosspeer join` or by an extension)
  2. an inbox file    $STATE/inbox/<harness>/<id>.jsonl      (one Envelope JSON per line, appended under flock)
  3. something that reads the inbox at the harness's natural checkpoints (a hook, an extension, or the agent itself
     running `crosspeer inbox`)

Optionally the registry names a "wake" so an idle session starts a turn right away:
  {"type": "socket", "path": "/.../pi-<id>.sock", "token": "..."}   push the envelope, get {"ok": true} back
  {"type": "tmux", "pane": "%3"}                                      type one short prompt into an idle pane

$STATE = $CROSSPEER_STATE, else $XDG_STATE_HOME/crosspeer, else ~/.local/state/crosspeer. Directories are 0700.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import socket
import time
from typing import Dict, List, Optional, Tuple

from .config import STATE_DIR
from .envelope import Envelope
from . import procs

SAFE = re.compile(r"[^A-Za-z0-9._-]")
HEARTBEAT_STALE = 6 * 3600  # a registry entry without a pid and without a heartbeat for this long is ignored


_root_ready = False


def state_dir(*parts: str) -> str:
    """$STATE/<parts>, created private (0700) at every level crosspeer creates."""
    global _root_ready
    if not _root_ready:
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        try:
            if os.stat(STATE_DIR).st_uid == os.getuid():
                os.chmod(STATE_DIR, 0o700)
        except OSError:
            pass
        _root_ready = True
    path = STATE_DIR
    for part in parts:
        path = os.path.join(path, part)
        if not os.path.isdir(path):
            os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def safe(part: str) -> str:
    part = SAFE.sub("_", part or "")[:120]
    return part or "_"


# ---- inbox ----------------------------------------------------------------------------------------

def inbox_path(harness: str, sid: str) -> str:
    return os.path.join(state_dir("inbox", safe(harness)), safe(sid) + ".jsonl")


def append(path: str, env: Envelope) -> None:
    """Append one envelope. The line also holds the rendered text, so readers outside Python (the pi extension) show
    the same reply command as everyone else."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    for _ in range(20):
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                same = os.fstat(fh.fileno()).st_ino == os.stat(path).st_ino
            except FileNotFoundError:
                same = False
            if not same:
                continue  # a reader renamed the file away after we opened it (the pi extension does): open again
            fh.write(json.dumps(dict(json.loads(env.to_json()), text=env.render()), ensure_ascii=False) + "\n")
            fh.flush()
            return
    raise OSError(f"could not append to {path}: it keeps being replaced")


def read(path: str, drain: bool = False) -> List[Envelope]:
    if not os.path.exists(path):
        return []
    out: List[Envelope] = []
    with open(path, "r+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        for line in fh.read().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(Envelope.from_json(line))
            except (ValueError, TypeError):
                continue
        if drain:
            fh.seek(0)
            fh.truncate()
    return out


def pending(path: str, msg_id: str) -> bool:
    try:
        with open(path) as fh:
            return msg_id in fh.read()
    except OSError:
        return False


def render_all(envs: List[Envelope]) -> str:
    return "\n\n".join(e.render() for e in envs)


# ---- generic registry ------------------------------------------------------------------------------

def registry_dir(harness: Optional[str] = None) -> str:
    return state_dir("sessions", safe(harness)) if harness else state_dir("sessions")


def registry_path(harness: str, sid: str) -> str:
    return os.path.join(registry_dir(harness), safe(sid) + ".json")


def write_entry(entry: Dict) -> str:
    path = registry_path(entry["harness"], entry["id"])
    entry = dict(entry)
    entry["updated"] = time.time()
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(entry, fh, indent=1)
    os.replace(tmp, path)
    return path


def touch_entry(harness: str, sid: str) -> None:
    """Refresh the heartbeat of an existing registry entry (joined sessions call this through inbox and whoami)."""
    path = os.path.join(STATE_DIR, "sessions", safe(harness), safe(sid) + ".json")  # no mkdir: only existing entries
    try:
        with open(path) as fh:
            e = json.load(fh)
    except (OSError, ValueError):
        return
    if isinstance(e, dict) and e.get("id"):
        try:
            write_entry(e)
        except OSError:
            pass


def remove_entry(harness: str, sid: str) -> bool:
    try:
        os.remove(registry_path(harness, sid))
        return True
    except OSError:
        return False


def entry_live(entry: Dict) -> bool:
    """"pid": the session's own process, liveness follows it exactly.
    "hint_pid": a best guess used only to recognise the session from its shell; liveness follows the heartbeat."""
    pid = int(entry.get("pid") or 0)
    if pid:
        return procs.alive(pid)
    hint = int(entry.get("hint_pid") or 0)
    if hint and procs.alive(hint):
        return True
    return time.time() - float(entry.get("updated") or 0) < HEARTBEAT_STALE


def entries(harness: Optional[str] = None) -> List[Dict]:
    """Live registry entries (stale ones are skipped, not deleted)."""
    base = os.path.join(STATE_DIR, "sessions")
    if not os.path.isdir(base):
        return []
    harnesses = [safe(harness)] if harness else sorted(os.listdir(base))
    out = []
    for h in harnesses:
        d = os.path.join(base, h)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if not f.endswith(".json"):
                continue
            try:
                with open(os.path.join(d, f)) as fh:
                    e = json.load(fh)
            except (OSError, ValueError):
                continue
            if isinstance(e, dict) and e.get("id") and entry_live(e):
                e.setdefault("harness", h)
                out.append(e)
    return out


def registered_harnesses() -> List[str]:
    return sorted({e["harness"] for e in entries()})


# ---- wake ------------------------------------------------------------------------------------------

NOT_CONNECTED = "not-connected"  # nothing was sent: falling back to the inbox is safe
REFUSED = "refused"              # the session answered and did not take the message
UNKNOWN_OUTCOME = "unknown"      # sent, but no clear answer: it may or may not have arrived


def push_socket(path: str, token: str, env: Envelope, timeout: float = 5.0) -> Tuple[str, Dict]:
    """Hand the envelope to a session's own socket. Returns (state, reply): state is "ok", NOT_CONNECTED,
    REFUSED or UNKNOWN_OUTCOME. Only NOT_CONNECTED means the message was certainly not handed over."""
    if not path:
        return NOT_CONNECTED, {}
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        try:
            s.connect(path)
        except OSError:
            return NOT_CONNECTED, {}
        try:
            payload = dict(json.loads(env.to_json()), text=env.render())  # the exact text, rendered on this machine
            s.sendall((json.dumps({"type": "deliver", "token": token, "envelope": payload}, ensure_ascii=False)
                       + "\n").encode())
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            reply = json.loads(buf.split(b"\n", 1)[0] or b"{}")
        except (OSError, ValueError):
            return UNKNOWN_OUTCOME, {}
        if not isinstance(reply, dict):
            return UNKNOWN_OUTCOME, {}
        if reply.get("ok"):
            return "ok", reply
        return (REFUSED if reply.get("error") else UNKNOWN_OUTCOME), reply
    finally:
        s.close()


TMUX_WAKE_TEXT = "You have a new crosspeer message. Run: crosspeer inbox"


def pane_prompt_empty(pane: str, env: Optional[Dict] = None) -> bool:
    """True when the pane's last non-blank line looks like an empty prompt (nothing typed, no output streaming).
    A screen that cannot be read counts as not empty."""
    tmux = procs.which("tmux")
    if not tmux or not pane:
        return False
    import subprocess
    try:
        r = subprocess.run([tmux, "capture-pane", "-p", "-t", pane], capture_output=True, text=True, timeout=5, env=env)
    except (OSError, subprocess.SubprocessError):
        return False
    if r.returncode != 0:
        return False
    borders = "│|╭╮╰╯─━═┃ "
    # the last line that is not only box border or a rule is the input line (or the newest output)
    lines = [l for l in r.stdout.splitlines() if l.strip(borders)]
    if not lines:
        return True
    # strip the box border and the prompt sign, keep what the user typed
    core = lines[-1].strip(borders).lstrip(">$%#❯›→ ").strip()
    return core == ""


def wake_tmux(pane: str, text: str = TMUX_WAKE_TEXT, check_prompt: bool = False) -> bool:
    """Type one prompt into a tmux pane. Only when tmux is installed and the pane exists, and with check_prompt
    only when the pane shows an empty prompt line, so a busy agent or a person typing is never interrupted."""
    tmux = procs.which("tmux")
    if not tmux or not pane:
        return False
    if check_prompt and not pane_prompt_empty(pane):
        return False
    import subprocess
    try:
        r = subprocess.run([tmux, "send-keys", "-t", pane, "-l", text], capture_output=True, timeout=5)
        if r.returncode != 0:
            return False
        subprocess.run([tmux, "send-keys", "-t", pane, "Enter"], capture_output=True, timeout=5)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
