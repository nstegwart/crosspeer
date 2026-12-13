"""Small process helpers (POSIX). Stdlib only."""
from __future__ import annotations

import os
import shutil
import subprocess
from typing import Iterator, Optional, Tuple


def alive(pid: int) -> bool:
    if not pid or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def ps_info(pid: int) -> Optional[Tuple[int, str]]:
    """(parent pid, command line) of pid, or None."""
    try:
        out = subprocess.run(["ps", "-o", "ppid=,command=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not out:
        return None
    ppid, _, cmd = out.partition(" ")
    try:
        return int(ppid.strip() or 0), cmd.strip()
    except ValueError:
        return None


def ancestors(start: Optional[int] = None, limit: int = 40) -> Iterator[Tuple[int, str]]:
    """(pid, command) for the parent of this process and up, nearest first."""
    pid = start if start is not None else os.getppid()
    seen = set()
    while pid and pid > 1 and pid not in seen and len(seen) < limit:
        seen.add(pid)
        info = ps_info(pid)
        if info is None:
            return
        ppid, cmd = info
        yield pid, cmd
        pid = ppid


def command_of(pid: int) -> str:
    info = ps_info(pid)
    return info[1] if info else ""


def which(*names: str) -> Optional[str]:
    for n in names:
        p = shutil.which(n) if os.sep not in n else (n if os.path.exists(os.path.expanduser(n)) else None)
        if p:
            return os.path.expanduser(p)
    return None


def clean_env() -> dict:
    """Environment for a harness process we spawn: drop variables that would make it think it runs inside
    the session that called us (so its own identity and messaging socket are its own)."""
    env = dict(os.environ)
    for k in list(env):
        if k.startswith(("CLAUDE_CODE_MESSAGING_", "CODEX_THREAD_ID", "OPENCODE_SESSION_ID",
                         "ANTIGRAVITY_CONVERSATION_ID", "PI_SESSION_", "CROSSPEER_SESSION", "CROSSPEER_MCP_")):
            env.pop(k, None)
    return env


def spawn_detached(argv, cwd: Optional[str], log_path: str) -> int:
    """Start argv in its own session, output to log_path. Returns the pid."""
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    with open(log_path, "ab") as out:
        p = subprocess.Popen(argv, cwd=cwd or None, stdout=out, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, start_new_session=True, env=clean_env())
    return p.pid


def run_resume(argv, cwd: Optional[str], timeout: int, log_path: str, what: str) -> str:
    """Run a headless resume (`pi --session <id> -p ...` and the like) and return its stdout.

    Output goes to log_path, so when the timeout passes the process keeps running and finishes its turn instead of
    being killed mid-work. Raises DeliveryTimeout on timeout and PeerError on a nonzero exit."""
    from .adapters.base import EXIT_TRANSPORT, DeliveryTimeout, PeerError
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    err_path = log_path + ".err"
    with open(log_path, "wb") as out, open(err_path, "wb") as err:
        p = subprocess.Popen(argv, cwd=cwd or None, stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                             start_new_session=True, env=clean_env())
    try:
        code = p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        raise DeliveryTimeout(f"{what}: resumed, but no answer within {timeout}s; it keeps running "
                              f"(output: {log_path})")
    with open(log_path, "rb") as fh:
        stdout = fh.read().decode(errors="replace")
    if code != 0:
        try:
            with open(err_path, "rb") as fh:
                last = (fh.read().decode(errors="replace").strip().splitlines() or [""])[-1]
        except OSError:
            last = ""
        raise PeerError(f"{what} exited with code {code}" + (f": {last[:300]}" if last else "") +
                        f" (output: {log_path})", EXIT_TRANSPORT)
    return stdout


SHELLS = {"sh", "bash", "zsh", "dash", "fish", "ksh", "env", "timeout", "nohup", "sudo", "python", "python3", "crosspeer"}
# Terminals, multiplexers and login wrappers: many unrelated shells share them, so they never name a session.
WRAPPERS = {"tmux", "tmux:", "screen", "SCREEN", "zellij", "sshd", "sshd:", "login", "su", "script", "mosh-server",
            "Terminal", "iTerm2", "ghostty", "alacritty", "kitty", "wezterm-gui", "WezTerm", "konsole",
            "gnome-terminal-server", "xterm", "launchd", "systemd", "init"}


def harness_pid() -> int:
    """Best guess at the agent process that ran this command: the nearest ancestor that is not a shell or wrapper."""
    for pid, cmd in ancestors():
        exe = os.path.basename((cmd.split() or [""])[0]).lstrip("-")
        if exe in WRAPPERS or exe.startswith(("tmux", "sshd")):
            return 0  # reached the terminal: no agent process in between
        if exe and exe not in SHELLS and not exe.startswith("python3."):
            return pid
    return 0
