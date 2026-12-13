"""Configuration: which machines exist and how to reach them.

File: $CROSSPEER_CONFIG, else $XDG_CONFIG_HOME/crosspeer/config.json, else ~/.config/crosspeer/config.json

    {
      "name": "laptop",                         # this machine's name (default: short hostname)
      "machines": {
        "laptop":  {"ssh": "me@100.64.0.10", "port": 22},
        "gpu-box": {"ssh": "me@gpu-box"},      # any ssh destination: alias, user@host, Tailscale name
        "server":  {"ssh": "deploy@10.0.0.5", "port": 2222, "crosspeer": "~/.local/bin/crosspeer"}
      }
    }

`crosspeer` on the remote machine is found through the login shell's PATH, then ~/.local/bin, unless
"crosspeer" sets an explicit path. Nothing here is a secret: SSH keys stay in ~/.ssh.
"""
from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .adapters.base import EXIT_NOT_FOUND, EXIT_USAGE, PeerError

STATE_DIR = os.path.expanduser(os.environ.get("CROSSPEER_STATE") or
                               os.path.join(os.environ.get("XDG_STATE_HOME") or "~/.local/state", "crosspeer"))


def config_path() -> str:
    if os.environ.get("CROSSPEER_CONFIG"):
        return os.path.expanduser(os.environ["CROSSPEER_CONFIG"])
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "crosspeer", "config.json")


@dataclass
class Machine:
    name: str
    ssh: str = ""
    port: Optional[int] = None
    crosspeer: str = ""          # remote command; default is resolved by the remote login shell
    options: List[str] = field(default_factory=list)  # extra ssh -o options, e.g. ["ProxyJump=bastion"]

    def ssh_argv(self) -> List[str]:
        argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
        for opt in self.options:
            argv += ["-o", opt]
        if self.port:
            argv += ["-p", str(self.port)]
        argv.append(self.ssh or self.name)
        return argv

    def remote_command(self) -> str:
        if self.crosspeer:
            return self.crosspeer
        # A non-interactive ssh shell often lacks ~/.local/bin and pipx/uv paths: try them in order.
        return ('"$(command -v crosspeer || ls ~/.local/bin/crosspeer 2>/dev/null || '
                'echo crosspeer-not-installed)"')


@dataclass
class Config:
    name: str
    machines: Dict[str, Machine]
    path: str

    def machine(self, name: str) -> Machine:
        if name in self.machines:
            return self.machines[name]
        known = ", ".join(sorted(self.machines)) or "(none configured)"
        raise PeerError(f"unknown machine '{name}' (known: {known}; add it with: crosspeer machines add {name} <ssh-target>)",
                        EXIT_NOT_FOUND)

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        data = {"name": self.name, "machines": {}}
        for m in self.machines.values():
            row = {"ssh": m.ssh}
            if m.port:
                row["port"] = m.port
            if m.crosspeer:
                row["crosspeer"] = m.crosspeer
            if m.options:
                row["options"] = m.options
            data["machines"][m.name] = row
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, self.path)


def default_name() -> str:
    return os.environ.get("CROSSPEER_MACHINE") or socket.gethostname().split(".")[0].lower() or "local"


def load() -> Config:
    path = config_path()
    raw: dict = {}
    if os.path.exists(path):
        try:
            with open(path) as fh:
                raw = json.load(fh) or {}
        except (OSError, ValueError) as e:
            raise PeerError(f"cannot read {path}: {e}", EXIT_USAGE)
    name = os.environ.get("CROSSPEER_MACHINE") or raw.get("name") or default_name()
    machines = {}
    for key, row in (raw.get("machines") or {}).items():
        if isinstance(row, str):
            row = {"ssh": row}
        machines[key] = Machine(name=key, ssh=row.get("ssh", ""), port=row.get("port"),
                                crosspeer=row.get("crosspeer", ""), options=list(row.get("options") or []))
    return Config(name=name, machines=machines, path=path)
