"""Who is running this command? The answer becomes the sender address <machine>:<harness>:<name>.

Order:
  1. $CROSSPEER_SESSION="<harness>:<name>" (or `crosspeer --as <harness>:<name> ...`): explicit, always wins.
  2. The process tree, nearest ancestor first, so the innermost harness wins when one runs inside another
     (e.g. `claude -p` started from a Codex shell tool): a Claude Code session record, a Devin session lock,
     a crosspeer registry entry (pi, joined sessions), or a Codex / OpenCode / Antigravity / pi process whose own
     session variable is set.
  3. The harness variables alone (CODEX_THREAD_ID, OPENCODE_SESSION_ID, ANTIGRAVITY_CONVERSATION_ID, PI_SESSION_ID).
  4. Every other adapter's identify(), in MODULES order (how a new adapter names its sessions).
  5. shell:<user>, a plain terminal. Replies to it are read with `crosspeer inbox`.
"""
from __future__ import annotations

import getpass
import os
from typing import NamedTuple, Optional

from . import inbox, procs


class Me(NamedTuple):
    harness: str
    name: str
    id: str


ENV_HARNESSES = [  # (harness, variable, words in the process command line)
    ("codex", "CODEX_THREAD_ID", ("codex",)),
    ("opencode", "OPENCODE_SESSION_ID", ("opencode",)),
    ("agy", "ANTIGRAVITY_CONVERSATION_ID", ("agy", "antigravity", "Antigravity")),
    ("pi", "PI_SESSION_ID", ("pi-coding-agent", "/pi ", "bin/pi")),
]


def shell_user() -> str:
    try:
        return inbox.safe(getpass.getuser()) or "default"
    except Exception:  # noqa: BLE001
        return "default"


def _explicit() -> Optional[Me]:
    v = os.environ.get("CROSSPEER_SESSION", "").strip()
    if not v:
        return None
    harness, _, name = v.partition(":")
    if not name:
        harness, name = "shell", harness
    harness = harness.lower()
    sid = name
    if harness not in ("shell",):
        for e in inbox.entries(harness):  # a joined session: its inbox key is the registry id
            if name in (e.get("name"), e.get("id")):
                sid = e["id"]
                break
    return Me(harness, name, inbox.safe(sid) if harness in ("shell",) else sid)


def _named(harness: str, sid: str) -> str:
    from .adapters import by_name
    try:
        return by_name(harness).identify() or sid
    except Exception:  # noqa: BLE001 - identity must never fail a send
        return sid


def _from_tree() -> Optional[Me]:
    from .adapters import claude as claude_mod, devin as devin_mod
    claude_dirs = claude_mod.session_dirs()
    devin_holders = {}
    if os.path.isdir(devin_mod.LOCKS):
        for f in os.listdir(devin_mod.LOCKS):
            if f.endswith(".lock"):
                pid = devin_mod.lock_pid(f[:-5])
                if pid:
                    devin_holders[pid] = f[:-5]
    registry, shared = {}, set()
    for e in inbox.entries():
        for key in ("pid", "hint_pid"):
            if e.get(key):
                pid = int(e[key])
                if pid in registry and registry[pid]["id"] != e["id"]:
                    shared.add(pid)  # one harness process runs several sessions: the pid cannot tell them apart
                registry.setdefault(pid, e)
    for pid, cmd in procs.ancestors():
        for d in claude_dirs:
            if os.path.exists(os.path.join(d, f"{pid}.json")):
                return Me("claude", claude_mod.ADAPTER.identify() or str(pid), str(pid))
        if pid in devin_holders and "devin" in cmd:
            sid = devin_holders[pid]
            return Me("devin", _named("devin", sid), sid)
        if pid in registry and pid not in shared:
            e = registry[pid]
            return Me(e["harness"], e.get("name") or e["id"], e["id"])
        for harness, var, words in ENV_HARNESSES:
            if os.environ.get(var) and any(w in cmd for w in words):
                return Me(harness, _named(harness, os.environ[var]), os.environ[var])
    return None


def _from_env() -> Optional[Me]:
    for harness, var, _ in ENV_HARNESSES:
        if os.environ.get(var):
            return Me(harness, _named(harness, os.environ[var]), os.environ[var])
    return None


BUILT_IN = {"codex", "opencode", "agy", "pi", "claude", "devin", "joined"}  # handled by the steps above


def _from_adapters() -> Optional[Me]:
    """Any other adapter, in MODULES order: its identify() returns the session name (also used as its id), or a
    (name, id) pair."""
    from .adapters import all_adapters
    for a in all_adapters():
        if a.name in BUILT_IN:
            continue
        try:
            got = a.identify()
        except Exception:  # noqa: BLE001 - identity must never fail a send
            continue
        if got:
            name, sid = (got if isinstance(got, tuple) else (got, got))
            return Me(a.name, str(name), str(sid))
    return None


def whoami() -> Me:
    return (_explicit() or _from_tree() or _from_env() or _from_adapters()
            or Me("shell", shell_user(), shell_user()))
