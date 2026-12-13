"""`crosspeer setup` and `crosspeer doctor`.

setup detects the harnesses installed on this machine and connects each one (hooks, extension, MCP server,
instruction notes). Without --apply it only prints what it would change. Every edited file is backed up next to
itself as <file>.bak-crosspeer-<timestamp> first. Running it again is safe (idempotent).
"""
from __future__ import annotations

import os
import shutil
import sys
from typing import List, Optional

from . import config as cfgmod
from .adapters import all_adapters, load_errors
from .adapters.base import Adapter, Check

NO_COLOR = bool(os.environ.get("NO_COLOR")) or not sys.stdout.isatty()


def _c(t: str, code: str) -> str:
    return t if NO_COLOR else f"\033[{code}m{t}\033[0m"


def selected(only: Optional[str]) -> List[Adapter]:
    names = {n.strip().lower() for n in (only or "").split(",") if n.strip()}
    out = []
    for a in all_adapters():
        if a.name == "joined":
            continue
        if names and a.name not in names and not (set(a.aliases) & names):
            continue
        out.append(a)
    return out


def run_setup(apply: bool, only: Optional[str], name: Optional[str]) -> int:
    cfg = cfgmod.load()
    if name or not os.path.exists(cfg.path):
        if name:
            cfg.name = name
        if apply:
            cfg.save()
    print(_c(f"crosspeer setup on '{cfg.name}'" + ("" if apply else " (dry run: nothing changes; add --apply)"), "1"))
    if not shutil.which("crosspeer"):
        print(_c("  note: `crosspeer` is not on PATH here. Agents call it by name, so install it with pipx/uv or put "
                 "the single-file build in ~/.local/bin (see README).", "33"))
    found = 0
    for a in selected(only):
        if not a.available():
            print(_c(f"  - {a.label}: not installed", "2"))
            continue
        found += 1
        try:
            for line in a.install(dry_run=not apply):
                print(f"  + {line}")
        except Exception as e:  # noqa: BLE001 - keep going with the next harness
            print(_c(f"  ! {a.label}: {type(e).__name__}: {e}", "31"))
    if not found:
        print("  no supported harness found on this machine. Any agent can still join: crosspeer join --harness <name>")
    print()
    print("next: crosspeer doctor   then   crosspeer list")
    return 0


def run_doctor(cfg: cfgmod.Config) -> int:
    print(_c(f"crosspeer doctor on '{cfg.name}' (config {cfg.path})", "1"))
    bad = 0
    py = sys.version_info
    print(f"  {_c('ok', '32') if py >= (3, 8) else _c('FAIL', '31')}   python {py.major}.{py.minor}")
    on_path = shutil.which("crosspeer")
    print(f"  {_c('ok', '32') if on_path else _c('warn', '33')}  crosspeer on PATH" + (f" ({on_path})" if on_path else
          " (agents call `crosspeer` by name; install it on PATH)"))
    for mod, err in load_errors().items():
        print(f"  {_c('warn', '33')}  adapter {mod} not loaded: {err}")
    for a in all_adapters():
        if a.name == "joined":
            continue
        if not a.available():
            print(_c(f"  -     {a.label}: not installed", "2"))
            continue
        try:
            checks = a.doctor()
        except Exception as e:  # noqa: BLE001 - one broken harness must not hide the others
            checks = [Check(False, f"check failed: {type(e).__name__}: {e}")]
        for chk in checks:
            if not chk.ok and chk.warn:
                print(f"  {_c('warn', '33')}  {a.label}: {chk.what}")
                continue
            mark = _c("ok", "32") if chk.ok else _c("FAIL", "31")
            bad += 0 if chk.ok else 1
            print(f"  {mark}{'  ' if chk.ok else ''}  {a.label}: {chk.what}")
            if not chk.ok and chk.fix:
                print(_c(f"           fix: {chk.fix}", "2"))
    for m in cfg.machines:
        print(_c(f"  ..    machine {m}: run `crosspeer machines test {m}`", "2"))
    return 1 if bad else 0
