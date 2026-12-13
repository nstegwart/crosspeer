"""crosspeer command line.

Addresses:  [<machine>:]<harness>:<session>
  machine   a name from `crosspeer machines`, or omitted for this machine
  harness   claude, codex, opencode, pi, agy, devin, gemini, shell, or any self-registered harness name
  session   name (or part of it) or id, as shown by `crosspeer list`
Bare `<session>` with no harness searches every harness on this machine.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from typing import List, Optional, Tuple

from . import __version__, config as cfgmod, identity, inbox
from .adapters import all_adapters, by_name, is_known, load_errors
from .adapters.base import (BUSY, CLOSED, EXIT_NOT_FOUND, EXIT_TIMEOUT, EXIT_TRANSPORT, EXIT_USAGE, IDLE, Adapter,
                            NotFound, PeerError, Receipt, Session, pick)
from .envelope import Envelope

MAX_CHARS = 100_000
CHANNEL_HARNESSES = {"gemini"}  # a bare `gemini` or `<machine>:gemini` means that harness's default inbox
WIRE_VERSION = 1
NO_COLOR = bool(os.environ.get("NO_COLOR")) or not sys.stdout.isatty()


def c(text: str, code: str) -> str:
    return text if NO_COLOR else f"\033[{code}m{text}\033[0m"


# ---- addresses -------------------------------------------------------------------------------------

def parse_address(addr: str, cfg: cfgmod.Config) -> Tuple[str, str, str]:
    """-> (machine, harness, session). harness may be '' (search all)."""
    a = addr.strip()
    if not a:
        raise PeerError("empty address", EXIT_USAGE)
    local = {cfg.name, cfgmod.default_name(), "local", "localhost"}
    parts = a.split(":", 2)
    if parts[0] in local - {cfg.name} and parts[0] not in cfg.machines:
        parts[0] = cfg.name  # this machine also answers to its hostname
    if len(parts) == 3:
        m, h, s = parts
        if m in cfg.machines or m == cfg.name:
            return m, h.lower(), s
        # "codex:some:thing" with no machine: harness + session that contains ':'
        if is_known(m):
            return cfg.name, m.lower(), f"{h}:{s}"
        return m, h.lower(), s  # unknown machine -> a clear error later
    if len(parts) == 2:
        x, y = parts
        if x in cfg.machines or x == cfg.name:
            if y.lower() in CHANNEL_HARNESSES:
                return x, y.lower(), ""  # gpu-box:gemini -> its default channel
            return x, "", y
        return cfg.name, x.lower(), y
    if a.lower() in CHANNEL_HARNESSES:
        return cfg.name, a.lower(), ""
    return cfg.name, "", a


def my_address(cfg: cfgmod.Config) -> str:
    me = identity.whoami()
    return f"{cfg.name}:{me.harness}:{me.name}"


# ---- remote ----------------------------------------------------------------------------------------

def remote(cfg: cfgmod.Config, machine: str, payload: dict, timeout: int = 1200) -> dict:
    """Run `crosspeer _remote -` on machine over ssh, with the hex-encoded JSON request on its stdin (argv would
    cap the size at the remote kernel's argument limit), and return its JSON reply."""
    m = cfg.machine(machine)
    payload = dict(payload, v=WIRE_VERSION, as_machine=machine)
    hexed = json.dumps(payload, ensure_ascii=False).encode().hex()
    argv = m.ssh_argv() + [f"{m.remote_command()} _remote -"]
    try:
        r = subprocess.run(argv, input=hexed + "\n", capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise PeerError(f"{machine}: no answer within {timeout}s (the message may or may not have arrived)", EXIT_TRANSPORT)
    except OSError as e:
        raise PeerError(f"{machine}: cannot run ssh: {e}", EXIT_TRANSPORT)
    out = (r.stdout or "").strip().splitlines()
    line = out[-1] if out else ""
    try:
        reply = json.loads(line)
    except ValueError:
        err = (r.stderr or r.stdout or "").strip().splitlines()[-1:] or [f"exit {r.returncode}"]
        hint = ""
        if "crosspeer-not-installed" in (r.stderr + r.stdout) or "not found" in (r.stderr or ""):
            hint = f" (install crosspeer on {machine}: crosspeer machines install {machine})"
        raise PeerError(f"{machine}: {err[0]}{hint}", EXIT_TRANSPORT)
    if not reply.get("ok"):
        err = str(reply.get("error") or "")
        if "fromhex" in err or "non-hexadecimal" in err:
            err += f" (crosspeer on {machine} is older than this one; update it: crosspeer machines install {machine})"
        raise PeerError(f"{machine}: {err}", int(reply.get("code") or 1))
    return reply


def serve_remote(hexed: str) -> int:
    """The receiving side of `remote()`. Reads the hex request from argv, or from stdin when given "-".
    Always prints exactly one JSON line."""
    try:
        if hexed == "-":
            hexed = sys.stdin.readline().strip()
        req = json.loads(bytes.fromhex(hexed).decode())
        if req.get("as_machine"):
            os.environ.setdefault("CROSSPEER_MACHINE", req["as_machine"])
        cfg = cfgmod.load()
        op = req.get("op")
        if op == "list":
            rows = collect(include_closed=bool(req.get("closed")))
            print(json.dumps({"ok": True, "machine": cfg.name,
                              "sessions": [s.to_json() for s in rows], "version": __version__}))
        elif op == "send":
            env = Envelope.from_json(json.dumps(req["envelope"]))
            rec = deliver_local(req.get("harness", ""), req["session"], env, bool(req.get("wait")),
                                int(req.get("timeout") or 900))
            print(json.dumps({"ok": True, "receipt": rec[1].to_json(), "session": rec[0].to_json()}))
        elif op == "read":
            a, s = resolve_local(req.get("harness", ""), req["session"])
            print(json.dumps({"ok": True, "session": s.to_json(), "messages": a.read(s, int(req.get("n") or 6))}))
        elif op == "new":
            env = Envelope.from_json(json.dumps(req["envelope"])) if req.get("envelope") else None
            s = by_name(req["harness"]).new(req["folder"], req["title"], env)
            print(json.dumps({"ok": True, "session": s.to_json()}))
        elif op == "ping":
            print(json.dumps({"ok": True, "machine": cfg.name, "version": __version__}))
        else:
            print(json.dumps({"ok": False, "error": f"unknown op {op!r}", "code": EXIT_USAGE}))
    except PeerError as e:
        print(json.dumps({"ok": False, "error": str(e), "code": e.code}))
    except Exception as e:  # noqa: BLE001 - always answer in JSON
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}", "code": 1}))
    return 0


# ---- local discovery and delivery ------------------------------------------------------------------

def adapters_for_listing() -> List[Adapter]:
    from .adapters.generic import GenericHarness, native_names
    out = [a for a in all_adapters() if a.name != "joined"]
    for h in inbox.registered_harnesses():
        if h not in native_names():
            out.append(GenericHarness(h))
    return out


def collect(include_closed: bool = False, harness: str = "") -> List[Session]:
    rows: List[Session] = []
    for a in adapters_for_listing():
        if harness and a.name != harness and harness not in getattr(a, "aliases", ()):
            continue
        try:
            if a.available() or a.name not in [x.name for x in all_adapters()]:
                rows += a.sessions(include_closed=include_closed)
        except PeerError:
            continue
        except Exception as e:  # noqa: BLE001 - one broken harness must not hide the others
            sys.stderr.write(f"crosspeer: {a.label}: {type(e).__name__}: {e}\n")
    return rows


def resolve_local(harness: str, query: str) -> Tuple[Adapter, Session]:
    if harness:
        a = by_name(harness)
        return a, a.find(query)
    rows = collect(include_closed=False)
    s = pick(rows, query, "agent")
    return by_name(s.harness), s


def deliver_local(harness: str, query: str, env: Envelope, wait: bool, timeout: int) -> Tuple[Session, Receipt]:
    a, s = resolve_local(harness, query)
    if wait and not a.supports_wait:
        wait = False
    return s, a.deliver(s, env, wait=wait, timeout=timeout)


# ---- output ----------------------------------------------------------------------------------------

STATUS_STYLE = {BUSY: "33", IDLE: "32", CLOSED: "2"}


ORDER = {BUSY: 0, IDLE: 1, CLOSED: 3}


def trim(rows: List[dict], limit: int) -> Tuple[List[dict], int]:
    """Busy and idle first, newest first; at most `limit` rows per harness (0 = no limit)."""
    rows = sorted(rows, key=lambda r: (r["harness"], ORDER.get(r["status"], 2), -float(r.get("updated") or 0)))
    if not limit:
        return rows, 0
    kept, per, hidden = [], {}, 0
    for r in rows:
        per[r["harness"]] = per.get(r["harness"], 0) + 1
        if per[r["harness"]] <= limit or r["status"] == BUSY:
            kept.append(r)
        else:
            hidden += 1
    return kept, hidden


def print_rows(machine: str, rows: List[dict], me: str, limit: int = 0) -> None:
    head = f"== {machine}" + (" (this machine)" if machine == me else "")
    print(c(head, "1"))
    if not rows:
        print("   (no sessions)")
        return
    rows, hidden = trim(rows, limit)
    width = min(48, max(len(r["name"]) for r in rows))
    for r in rows:
        addr = f"{machine}:{r['harness']}:{r['name'] if ' ' not in r['name'] else shlex.quote(r['name'])}"
        status = c(f"{r['status']:<6}", STATUS_STYLE.get(r["status"], "0"))
        print(f"   {r['harness']:<9} {status} {r['name'][:width]:<{width}}  {c(addr, '36')}")
        if r.get("cwd"):
            print(c(f"   {'':<9} {'':<6} {r['cwd']}", "2"))
    if hidden:
        print(c(f"   ... {hidden} older session(s) not shown (crosspeer list --all)", "2"))


# ---- commands --------------------------------------------------------------------------------------

def cmd_list(args, cfg) -> int:
    targets = [args.machine] if args.machine else [cfg.name] + [m for m in cfg.machines if m != cfg.name]
    data, codes = {}, {}
    for m in targets:
        try:
            if m == cfg.name:
                rows = [s.to_json() for s in collect(args.closed, args.harness or "")]
            else:
                rows = remote(cfg, m, {"op": "list", "closed": args.closed}, timeout=60)["sessions"]
                if args.harness:
                    rows = [r for r in rows if r["harness"] == args.harness]
            data[m] = rows
        except PeerError as e:
            data[m] = {"error": str(e)}
            codes[m] = e.code
    # one machine asked for by name: its failure is the command's failure. A full listing reports them inline.
    code = codes.get(args.machine, 0) if args.machine else 0
    if args.json:
        print(json.dumps(data, indent=1))
        return code
    for m, rows in data.items():
        if isinstance(rows, dict):
            print(c(f"== {m}", "1"))
            print(c(f"   unreachable: {rows['error']}", "31"))
            continue
        print_rows(m, rows, cfg.name, 0 if args.all else args.limit)
    return code


def send_message(cfg, to: str, body: str, wait: bool = False, timeout: int = 900) -> Tuple[str, Envelope, Receipt]:
    """Deliver body to the address `to`. Returns (resolved target address, envelope, receipt)."""
    if not body.strip():
        raise PeerError("empty message", EXIT_USAGE)
    if len(body) > MAX_CHARS:
        raise PeerError(f"message too long ({len(body)} > {MAX_CHARS} characters); send a file path instead", EXIT_USAGE)
    machine, harness, session = parse_address(to, cfg)
    env = Envelope(sender=my_address(cfg), body=body)
    if machine == cfg.name:
        s, rec = deliver_local(harness, session, env, wait, timeout)
    else:
        reply = remote(cfg, machine, {"op": "send", "harness": harness, "session": session,
                                      "envelope": json.loads(env.to_json()), "wait": wait,
                                      "timeout": timeout}, timeout=timeout + 60)
        s, rec = Session.from_json(reply["session"]), Receipt(**reply["receipt"])
    return f"{machine}:{s.harness}:{s.name}", env, rec


def describe(target: str, rec: Receipt, color: bool = True) -> str:
    verb = {"queued": "queued for", "inbox": "left in the inbox of", "resumed": "resumed",
            "handed": "handed to"}.get(rec.how, "delivered to")
    paint = c if color else (lambda t, _code: t)
    out = f"{paint(verb, '32' if rec.how not in ('queued', 'inbox') else '33')} {target} [{rec.how}] {paint(rec.detail, '2')}"
    if rec.reply is not None:
        out += "\n" + paint("--- reply", "1") + "\n" + (rec.reply or "(no text)")
    return out


def cmd_send(args, cfg) -> int:
    body = sys.stdin.read() if args.message == ["-"] else " ".join(args.message)
    target, env, rec = send_message(cfg, args.to, body, args.wait, args.timeout)
    if args.json:
        print(json.dumps({"to": target, "id": env.id, **rec.to_json()}))
        return 0
    print(describe(target, rec))
    return 0


def cmd_read(args, cfg) -> int:
    machine, harness, session = parse_address(args.target, cfg)
    if machine == cfg.name:
        a, s = resolve_local(harness, session)
        msgs = a.read(s, args.n)
    else:
        r = remote(cfg, machine, {"op": "read", "harness": harness, "session": session, "n": args.n}, timeout=120)
        s, msgs = Session.from_json(r["session"]), r["messages"]
    print(c(f"== {machine}:{s.harness}:{s.name} ({s.status})", "1"))
    for role, text in msgs:
        print(c(f"--- {role}", "36"))
        print(text[:4000])
    return 0


def cmd_new(args, cfg) -> int:
    machine, harness, _ = parse_address(args.harness + ":_", cfg)
    body = " ".join(args.message or [])
    env = Envelope(sender=my_address(cfg), body=body) if body else None
    if machine == cfg.name:
        s = by_name(harness).new(args.folder, args.title, env)
    else:
        r = remote(cfg, machine, {"op": "new", "harness": harness, "folder": args.folder, "title": args.title,
                                  "envelope": json.loads(env.to_json()) if env else None}, timeout=180)
        s = Session.from_json(r["session"])
    print(f"started {machine}:{s.harness}:{s.name} (id {s.id}) in {s.cwd or args.folder}")
    return 0


def _me_key() -> Tuple[str, str]:
    me = identity.whoami()
    return me.harness, me.id


def cmd_inbox(args, cfg) -> int:
    if getattr(args, "as_", None):
        os.environ["CROSSPEER_SESSION"] = args.as_
    harness, sid = _me_key()
    inbox.touch_entry(harness, sid)  # a joined session that reads its inbox is alive
    path = inbox.inbox_path(harness, sid)
    end = time.time() + max(0, args.wait)
    while True:
        msgs = inbox.read(path, drain=not args.peek)
        if msgs or time.time() >= end:
            break
        time.sleep(1)
    if args.json:
        print(json.dumps([json.loads(m.to_json()) for m in msgs]))
        return EXIT_TIMEOUT if (args.wait > 0 and not msgs) else 0
    if not msgs:
        print(f"(no messages for {cfg.name}:{harness}:{sid})")
        return EXIT_TIMEOUT if args.wait > 0 else 0
    print(inbox.render_all(msgs))
    return 0


def cmd_whoami(args, cfg) -> int:
    me = identity.whoami()
    inbox.touch_entry(me.harness, me.id)
    if args.json:
        print(json.dumps({"machine": cfg.name, "harness": me.harness, "name": me.name, "id": me.id,
                          "address": f"{cfg.name}:{me.harness}:{me.name}"}))
    else:
        print(f"{cfg.name}:{me.harness}:{me.name}")
    return 0


def cmd_join(args, cfg) -> int:
    harness = inbox.safe(args.harness.lower())
    name = args.name or os.path.basename(os.getcwd())
    sid = inbox.safe(args.id or name)
    entry = {"harness": harness, "id": sid, "name": name, "cwd": os.getcwd(), "surface": "joined", "status": "unknown"}
    from . import procs
    if args.pid:
        entry["pid"] = args.pid
    else:
        entry["hint_pid"] = procs.harness_pid()
    if args.tmux_pane or os.environ.get("TMUX_PANE"):
        entry["wake"] = {"type": "tmux", "pane": args.tmux_pane or os.environ["TMUX_PANE"]}
    for e in inbox.entries(harness):
        if (e["id"] == sid or e.get("name") == name) and e.get("cwd") != entry["cwd"]:
            raise PeerError(f"{harness}:{name} is already in use by a session in {e.get('cwd')}; pick another --name",
                            EXIT_USAGE)
    path = inbox.write_entry(entry)
    print(f"joined as {cfg.name}:{harness}:{name}")
    print(f"  registry: {path}")
    print(f"  read messages:  crosspeer inbox --as {shlex.quote(harness + ':' + name)}   (add --wait 600 to block)")
    print(f"  or once per shell:  export CROSSPEER_SESSION={shlex.quote(harness + ':' + name)}")
    return 0


def cmd_leave(args, cfg) -> int:
    target = args.session or os.environ.get("CROSSPEER_SESSION", "")
    if not target:
        raise PeerError("usage: crosspeer leave <harness:name>   (or set CROSSPEER_SESSION)", EXIT_USAGE)
    harness, _, name = target.partition(":")
    # only sessions registered with `join`: hook, MCP and pi entries are removed by their own harness
    joined = [e for e in inbox.entries(harness or None) if e.get("surface") == "joined"]
    hits = [e for e in joined if e.get("id") == name] or [e for e in joined if e.get("name") == name]
    if len(hits) > 1:
        raise PeerError(f"{target!r} matches more than one joined session; use the id: "
                        + ", ".join(f"{e['harness']}:{e['id']}" for e in hits), EXIT_NOT_FOUND)
    for e in hits:
        inbox.remove_entry(e["harness"], e["id"])
        try:  # unread messages belong to this session, not to the next one that joins with the same name
            os.remove(inbox.inbox_path(e["harness"], e["id"]))
        except OSError:
            pass
        print(f"left {cfg.name}:{e['harness']}:{e.get('name') or e['id']}")
        return 0
    raise NotFound(f"no joined session {target!r} (see: crosspeer list)")


def cmd_machines(args, cfg) -> int:
    sub = args.sub or "list"
    if sub == "list":
        print(f"this machine: {cfg.name}   (config: {cfg.path})")
        for m in cfg.machines.values():
            port = f" -p {m.port}" if m.port else ""
            print(f"  {m.name:<14} ssh {m.ssh or m.name}{port}")
        if not cfg.machines:
            print("  (no other machines; add one: crosspeer machines add <name> <ssh-target>)")
        return 0
    if sub == "add":
        if not args.name or not args.ssh:
            raise PeerError("usage: crosspeer machines add <name> <user@host or ssh alias> [--port N]", EXIT_USAGE)
        cfg.machines[args.name] = cfgmod.Machine(args.name, args.ssh, args.port, args.remote_cmd or "")
        cfg.save()
        print(f"added {args.name} -> ssh {args.ssh}" + (f" -p {args.port}" if args.port else ""))
        print(f"next: crosspeer machines test {args.name}")
        return 0
    if sub in ("rename-self", "remove") and not args.name:
        raise PeerError(f"usage: crosspeer machines {sub} <name>", EXIT_USAGE)
    if sub == "rename-self":
        cfg.name = args.name
        cfg.save()
        print(f"this machine is now '{args.name}'")
        return 0
    if sub == "remove":
        if args.name not in cfg.machines:
            raise NotFound(f"no machine named {args.name!r} (see: crosspeer machines list)")
        cfg.machines.pop(args.name)
        cfg.save()
        print(f"removed {args.name}")
        return 0
    if sub == "test":
        names = [args.name] if args.name else list(cfg.machines)
        bad = 0
        for n in names:
            try:
                r = remote(cfg, n, {"op": "ping"}, timeout=40)
                print(f"  {c('ok', '32')}   {n}: crosspeer {r.get('version')} answers as '{r.get('machine')}'")
            except PeerError as e:
                bad += 1
                print(f"  {c('FAIL', '31')} {n}: {e}")
        return 1 if bad else 0
    if sub == "install":
        from .runtime import build_pyz
        names = [args.name] if args.name else list(cfg.machines)
        data = build_pyz()
        bad = 0
        for n in names:
            m = cfg.machine(n)
            script = ('set -e; mkdir -p ~/.local/bin; cat > ~/.local/bin/crosspeer.tmp; '
                      'chmod +x ~/.local/bin/crosspeer.tmp; mv ~/.local/bin/crosspeer.tmp ~/.local/bin/crosspeer; '
                      'python3 ~/.local/bin/crosspeer --version')
            try:
                r = subprocess.run(m.ssh_argv() + [script], input=data, capture_output=True, timeout=120)
                ok, tail = r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr or r.stdout)
                tail = (tail.decode(errors="replace").strip().splitlines() or [f"exit {r.returncode}"])[-1]
            except (OSError, subprocess.SubprocessError) as e:
                ok, tail = False, str(e)
            bad += 0 if ok else 1
            print(f"  {c('ok', '32') if ok else c('FAIL', '31')} {n}: {tail[:200]}")
        print("then on each machine run once: crosspeer setup --apply")
        return EXIT_TRANSPORT if bad else 0
    raise PeerError(f"unknown machines command {sub!r}", EXIT_USAGE)


def cmd_setup(args, cfg) -> int:
    from .setup import run_setup
    return run_setup(apply=args.apply, only=args.only, name=args.name)


def cmd_doctor(args, cfg) -> int:
    from .setup import run_doctor
    return run_doctor(cfg)


def cmd_hook(args, cfg) -> int:
    from .hooks import run
    return run(args.kind, args.harness or "")


def cmd_mcp(args, cfg) -> int:
    from .mcp import serve
    return serve(args.harness, args.channel)


def cmd_bundle(args, cfg) -> int:
    from .runtime import write_pyz
    print(write_pyz(os.path.abspath(args.out)))
    return 0


# ---- argument parsing ------------------------------------------------------------------------------

EPILOG = """\
examples:
  crosspeer list                                    every reachable session, with its address
  crosspeer send codex:frontend "schema changed"    a Codex thread on this machine
  crosspeer send gpu-box:claude:api-worker -        message from stdin, to a Claude session on gpu-box
  crosspeer send --wait opencode:review "summarize the diff"
  crosspeer whoami                                  your own address (others reply to it)
  crosspeer inbox --wait 300                        read replies (plain shells and joined harnesses)
  crosspeer setup --apply                           connect the harnesses installed here
  crosspeer machines add gpu-box me@gpu-box         reach another machine over ssh

docs: https://github.com/nstegwart/crosspeer
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="crosspeer", description="Message AI coding-agent sessions across harnesses "
                                "(Claude Code, Codex, OpenCode, pi, Antigravity, Devin, Gemini, ...) and machines.",
                                epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"crosspeer {__version__}")
    p.add_argument("--as", dest="as_", metavar="HARNESS:NAME", help="send as this session (default: detected)")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("list", aliases=["ls"], help="list sessions on every machine")
    s.add_argument("machine", nargs="?")
    s.add_argument("--harness", help="only this harness")
    s.add_argument("--closed", action="store_true", help="include older closed sessions that can be resumed")
    s.add_argument("--all", action="store_true", help="show every session (default: up to --limit per harness)")
    s.add_argument("--limit", type=int, default=6)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_list)

    s = sub.add_parser("send", help="send a message: crosspeer send <address> \"message\" (or - for stdin)")
    s.add_argument("to")
    s.add_argument("message", nargs="+")
    s.add_argument("--wait", action="store_true", help="wait for the turn to end and print the reply (where supported)")
    s.add_argument("--timeout", type=int, default=900)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_send)

    s = sub.add_parser("read", help="last messages of a session")
    s.add_argument("target")
    s.add_argument("n", nargs="?", type=int, default=6)
    s.set_defaults(fn=cmd_read)

    s = sub.add_parser("new", help="start a session: crosspeer new [machine:]<harness> <folder> <title> [message]")
    s.add_argument("harness")
    s.add_argument("folder")
    s.add_argument("title")
    s.add_argument("message", nargs="*")
    s.set_defaults(fn=cmd_new)

    s = sub.add_parser("inbox", help="read messages sent to this session")
    s.add_argument("--wait", type=int, default=0, metavar="SECONDS", help="block until a message arrives")
    s.add_argument("--peek", action="store_true", help="do not clear them")
    s.add_argument("--json", action="store_true")
    s.add_argument("--as", dest="as_", metavar="HARNESS:NAME", default=argparse.SUPPRESS,
                   help="read the inbox of this session (same as the global --as)")
    s.set_defaults(fn=cmd_inbox)

    s = sub.add_parser("whoami", help="this session's own address")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_whoami)

    s = sub.add_parser("join", help="register a session of a harness crosspeer has no adapter for")
    s.add_argument("--harness", required=True, help="e.g. muse, aider, goose")
    s.add_argument("--name", help="session name (default: folder name)")
    s.add_argument("--id")
    s.add_argument("--pid", type=int, help="the harness process; the entry disappears when it exits")
    s.add_argument("--tmux-pane", help="wake an idle session by typing into this tmux pane")
    s.set_defaults(fn=cmd_join)

    s = sub.add_parser("leave", help="remove a joined session")
    s.add_argument("session", nargs="?", help="harness:name (default: $CROSSPEER_SESSION)")
    s.set_defaults(fn=cmd_leave)

    s = sub.add_parser("machines", help="machines reachable over ssh: list | add | remove | test | install | rename-self")
    s.add_argument("sub", nargs="?", choices=["list", "add", "remove", "test", "install", "rename-self"])
    s.add_argument("name", nargs="?")
    s.add_argument("ssh", nargs="?")
    s.add_argument("--port", type=int)
    s.add_argument("--remote-cmd", help="crosspeer command on that machine (default: found on its PATH)")
    s.set_defaults(fn=cmd_machines)

    s = sub.add_parser("setup", help="detect installed harnesses and connect them (dry run unless --apply)")
    s.add_argument("--apply", action="store_true")
    s.add_argument("--only", help="comma-separated harness names")
    s.add_argument("--name", help="name of this machine")
    s.set_defaults(fn=cmd_setup)

    s = sub.add_parser("doctor", help="check every harness and machine")
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("hook", help="(used by harness hooks) read a hook event on stdin")
    s.add_argument("kind", choices=["antigravity", "devin", "claude-style"])
    s.add_argument("--harness")
    s.set_defaults(fn=cmd_hook)

    s = sub.add_parser("mcp", help="run the MCP server (for MCP hosts such as Gemini)")
    s.add_argument("--harness", default="gemini")
    s.add_argument("--channel", default="default")
    s.set_defaults(fn=cmd_mcp)

    s = sub.add_parser("bundle", help="write crosspeer as one executable file (for machines without pip)")
    s.add_argument("out")
    s.set_defaults(fn=cmd_bundle)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["_remote"] and len(argv) == 2:
        return serve_remote(argv[1])
    if argv[:1] == ["hook"]:
        return _hook_fail_open(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "as_", None):
        os.environ["CROSSPEER_SESSION"] = args.as_
    if not getattr(args, "fn", None):
        parser.print_help()
        return 0
    try:
        cfg = cfgmod.load()
        if os.environ.get("CROSSPEER_DEBUG"):
            for mod, err in load_errors().items():
                sys.stderr.write(f"crosspeer: adapter {mod} not loaded: {err}\n")
        return int(args.fn(args, cfg) or 0)
    except PeerError as e:
        sys.stderr.write(f"crosspeer: {e}\n")
        return e.code
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # noqa: BLE001 - one line instead of a traceback
        sys.stderr.write(f"crosspeer: unexpected {type(e).__name__}: {e} (set CROSSPEER_DEBUG=1 for details)\n")
        if os.environ.get("CROSSPEER_DEBUG"):
            raise
        return 1


def _hook_fail_open(argv: List[str]) -> int:
    """`crosspeer hook <kind> [--harness H]` runs without loading the config, and never fails the harness."""
    try:
        p = argparse.ArgumentParser(prog="crosspeer hook", add_help=False)
        p.add_argument("kind")
        p.add_argument("--harness", default="")
        a, _ = p.parse_known_args(argv)
        from .hooks import run
        return run(a.kind, a.harness or "")
    except BaseException:  # noqa: BLE001 - fail open, also on argparse's SystemExit
        sys.stdout.write("{}\n")
        return 0
