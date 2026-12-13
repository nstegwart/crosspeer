"""Adapter registry.

Each module in this package defines one Adapter subclass and exposes it as ADAPTER. Order matters twice:
  * identify(): env-var based adapters first (exact), process-tree based adapters later (heuristic);
  * list output order.
An adapter that fails to import (e.g. a platform-only module) is skipped, never fatal.
"""
from __future__ import annotations

import importlib
from typing import Dict, List

from .base import Adapter

# module names, in identify() priority order
MODULES = [
    "codex",        # CODEX_THREAD_ID
    "opencode",     # OPENCODE_SESSION_ID
    "antigravity",  # ANTIGRAVITY_CONVERSATION_ID
    "pi",           # PI_SESSION_ID
    "gemini",       # CROSSPEER_GEMINI_CHANNEL / MCP bridge
    "claude",       # process tree -> ~/.claude/sessions/<pid>.json
    "devin",        # process tree -> session_locks/<id>.lock
    "generic",      # CROSSPEER_SESSION or process tree -> crosspeer registry
]

_cache: Dict[str, Adapter] = {}
_errors: Dict[str, str] = {}


def all_adapters() -> List[Adapter]:
    if not _cache and not _errors:
        for mod in MODULES:
            try:
                m = importlib.import_module(f"{__name__}.{mod}")
                a = getattr(m, "ADAPTER")
                _cache[a.name] = a
            except Exception as e:  # noqa: BLE001 - an optional adapter must never break the CLI
                _errors[mod] = f"{type(e).__name__}: {e}"
    return list(_cache.values())


def load_errors() -> Dict[str, str]:
    all_adapters()
    return dict(_errors)


def by_name(name: str) -> Adapter:
    name = (name or "").lower()
    for a in all_adapters():
        if a.name == name or name in a.aliases:
            return a
    # any other prefix is a generic, self-registered harness (e.g. "muse", "my-agent")
    from .generic import GenericHarness
    return GenericHarness(name)


def is_known(name: str) -> bool:
    name = (name or "").lower()
    if any(a.name == name or name in a.aliases for a in all_adapters()):
        return True
    from .. import inbox
    return name in inbox.registered_harnesses()


def names() -> List[str]:
    return [a.name for a in all_adapters()]
