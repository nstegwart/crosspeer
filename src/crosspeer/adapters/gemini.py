"""Gemini (the Gemini desktop app, Gemini CLI) and any other MCP host, through crosspeer's MCP server.

These hosts have no message API and no hook that can inject text, but they all run MCP servers. `crosspeer mcp`
is a stdio MCP server that gives the model four tools: crosspeer_list, crosspeer_send, crosspeer_inbox and
crosspeer_whoami. Messages to `<machine>:gemini[:<channel>]` wait in crosspeer's inbox until the model calls
crosspeer_inbox (it can block for a reply with wait_seconds). This is request/reply: an idle chat is not woken.

`crosspeer setup --apply` registers the server in ~/.gemini/settings.json (Gemini CLI) and
~/.gemini/config/mcp_config.json (Gemini desktop app / Antigravity), with a backup. Other MCP hosts: see
docs/HARNESS-GUIDE.md. Each host can use its own harness name: `crosspeer mcp --harness cursor`.
"""
from __future__ import annotations

import os
import sys
import time
from typing import List, Optional

from .. import inbox, procs
from ..envelope import Envelope
from ..setup_util import Unparsable, backup, json_load, json_save
from .base import IDLE, UNKNOWN, Adapter, Check, Receipt, Session

CONFIGS = [os.path.expanduser("~/.gemini/settings.json"), os.path.expanduser("~/.gemini/config/mcp_config.json")]
PRESENCE_FRESH = 15 * 60


class Gemini(Adapter):
    name = "gemini"
    label = "Gemini (MCP)"

    def available(self) -> bool:
        return os.path.isdir(os.path.expanduser("~/.gemini")) or bool(procs.which("gemini"))

    def sessions(self, include_closed: bool = False) -> List[Session]:
        out = []
        for e in inbox.entries(self.name):
            fresh = time.time() - float(e.get("updated") or 0) < PRESENCE_FRESH
            out.append(Session(self.name, e["id"], e.get("name") or e["id"], IDLE if fresh else UNKNOWN,
                               e.get("cwd") or "", "mcp", float(e.get("updated") or 0)))
        return out

    def find(self, query: str) -> Session:
        q = query or "default"
        for s in self.sessions():
            if s.id == q or s.name == q:
                return s
        # a channel does not have to exist yet: the message waits for the first crosspeer_inbox call
        return Session(self.name, inbox.safe(q), q, UNKNOWN, surface="mcp")

    def deliver(self, session: Session, envelope: Envelope, wait: bool = False, timeout: int = 900) -> Receipt:
        inbox.append(inbox.inbox_path(self.name, session.id), envelope)
        return Receipt("inbox", "waiting for the MCP host to call crosspeer_inbox (no wake for MCP hosts)")

    def identify(self) -> Optional[str]:
        ch = os.environ.get("CROSSPEER_MCP_CHANNEL")
        return ch if ch and os.environ.get("CROSSPEER_MCP_HARNESS", "gemini") == "gemini" else None

    def install(self, dry_run: bool = False) -> List[str]:
        if not self.available():
            return ["Gemini: ~/.gemini not found, skipped"]
        from ..runtime import command
        argv = command() + ["mcp", "--harness", "gemini"]
        server = {"command": argv[0], "args": argv[1:]}
        out = []
        for path in CONFIGS:
            if not os.path.isdir(os.path.dirname(path)):
                continue
            try:
                data = json_load(path, {})
            except Unparsable as e:
                out.append(f"Gemini: {e}")
                continue
            if not isinstance(data, dict) or not isinstance(data.setdefault("mcpServers", {}), dict):
                out.append(f"Gemini: {path} does not hold a JSON object with an mcpServers object; not changing it")
                continue
            servers = data["mcpServers"]
            if servers.get("crosspeer") == server:
                out.append(f"Gemini: MCP server already registered in {path}")
                continue
            if dry_run:
                out.append(f"Gemini: would register the crosspeer MCP server in {path}")
                continue
            backup(path)
            servers["crosspeer"] = server
            json_save(path, data)
            out.append(f"Gemini: registered the crosspeer MCP server in {path}")
        return out or ["Gemini: no config folder found, skipped"]

    def doctor(self) -> List[Check]:
        found = []
        for p in CONFIGS:
            try:
                d = json_load(p, {})
            except Unparsable:
                continue
            if isinstance(d, dict) and isinstance(d.get("mcpServers"), dict) and "crosspeer" in d["mcpServers"]:
                found.append(p)
        return [Check(self.available(), "Gemini config folder (~/.gemini) found"),
                Check(bool(found), "crosspeer MCP server registered" + (f" in {', '.join(found)}" if found else ""),
                      "crosspeer setup --apply")]


ADAPTER = Gemini()
