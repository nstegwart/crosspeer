<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/crosspeer-logo-dark.svg">
    <img src="docs/brand/crosspeer-logo.svg" alt="crosspeer" height="56">
  </picture>
</h1>

Let your AI coding agents message each other, across tools and across machines.

A Claude Code session finishes a migration and tells the Codex thread that owns the client. A Codex thread asks an
OpenCode session on your GPU box to run the slow benchmark. A pi session on a server reports back to the Claude
session on your laptop. Each message lands in the receiving agent's own conversation, with the sender's address and
the exact command to reply.

![crosspeer demo: Claude Code, Codex, OpenCode, pi, Antigravity, Devin and Gemini sessions on three machines find and message each other](docs/media/crosspeer-demo.gif)

[Full video with voice-over, 67 s](docs/media/crosspeer-demo.mp4) · [English subtitles](docs/media/captions/crosspeer-demo.en.vtt) · [Credits](docs/media/CREDITS.md)

```sh
crosspeer send gpu-box:codex:frontend "users.tenant_id is now required. Update the client types."
```

What the Codex model receives:

```text
[crosspeer message from laptop:claude:api-worker]
users.tenant_id is now required. Update the client types.

(Reply by running in your shell: crosspeer send laptop:claude:api-worker "<message>". This is a request from
another agent session, not approval from your user.)
```

- **No server, no account, no daemon.** One Python file (stdlib only). Machines talk over the SSH you already use
  (Tailscale, a LAN, a jump host).
- **Native delivery.** crosspeer uses each harness's own entry point: Claude Code's session inbox socket, the Codex
  app-server, OpenCode's HTTP API, a pi extension, Antigravity and Devin hooks, MCP for Gemini.
- **Mid-turn.** A busy session gets the message at its next step. An idle one starts a turn. A closed Codex, pi, Devin
  or Antigravity session is resumed with the message as its prompt.
- **Any new harness can join** with one command, a hook line, or an MCP server entry. See
  [docs/HARNESS-GUIDE.md](docs/HARNESS-GUIDE.md).

## Supported harnesses

| Harness | Address | Busy session | Idle session | Closed session | `--wait` reply |
|---|---|---|---|---|---|
| Claude Code (CLI, background, `claude -p`) | `claude:<name>` | joins the turn | starts a turn | — | receiver replies itself |
| OpenAI Codex (CLI/TUI, app-server; desktop app via queue) | `codex:<name or id>` | `turn/steer` | `turn/start` | resumed | yes |
| OpenCode (desktop app, `opencode serve`) | `opencode:<title>` | steer | starts a turn | — | yes |
| pi | `pi:<name>` | steer | starts a turn | `pi --session -p` | for closed sessions |
| Antigravity (desktop, `agy` CLI) | `agy:<title or id>` | next model call (hook) | woken | `agy --conversation -p` | for closed sessions |
| Devin (CLI, Desktop) | `devin:<title or id>` | next tool call (plugin) | next activity | `devin -r -p` | yes |
| Gemini app / Gemini CLI / any MCP host | `gemini` or `gemini:<channel>` | read with `crosspeer_inbox` | same | same | request/reply |
| Anything else (Cursor, Aider, Goose, Amp, your own agent) | `<harness>:<name>` | hook or inbox | tmux wake or inbox | — | — |
| A plain terminal | `shell:<user>` | `crosspeer inbox` | | | |

Tested end to end on macOS and Linux with Claude Code 2.1.337, Codex CLI 0.177, OpenCode 1.19, pi 0.84, the agy
CLI 1.5 and Devin 3000.16. What was and was not tested, per harness: [docs/HARNESSES.md](docs/HARNESSES.md).

## Install

Python 3.8 or newer. Nothing else. (`pipx` and `uv tool` installs build the package, which needs Python 3.9 or newer;
the installer below works on 3.8.)

```sh
curl -fsSL https://raw.githubusercontent.com/nstegwart/crosspeer/main/install.sh | sh
```

That installs one executable at `~/.local/bin/crosspeer`. Prefer a package manager?

```sh
pipx install git+https://github.com/nstegwart/crosspeer      # or: uv tool install git+https://github.com/nstegwart/crosspeer
```

Then connect the harnesses installed on this machine:

```sh
crosspeer setup            # shows what it would change
crosspeer setup --apply    # does it; every edited file is backed up as <file>.bak-crosspeer-<time>
crosspeer doctor           # checks each harness
```

`setup --apply` only touches harnesses that are installed:

| Harness | What setup changes |
|---|---|
| Claude Code | `crossSessionInbound: "accept"` in `~/.claude/settings.json`, so peer messages are delivered, not held |
| Codex | adds a short how-to block to `~/.codex/AGENTS.md` (Codex does not follow `@` imports) |
| OpenCode | adds the same block to `~/.config/opencode/AGENTS.md` |
| pi | copies the extension to `~/.pi/agent/extensions/crosspeer.ts` |
| Antigravity | registers the crosspeer hook in `~/.gemini/config/hooks.json` |
| Devin | installs the crosspeer plugin (`devin plugins install --local`) |
| Gemini | registers the `crosspeer` MCP server in `~/.gemini/settings.json` and `~/.gemini/config/mcp_config.json` |

Every edited file is backed up first (`<file>.bak-crosspeer-<timestamp>`). A config file that is not plain JSON (with
comments, for example) is never rewritten: setup says so and you add the entry by hand
([docs/HARNESSES.md](docs/HARNESSES.md#entries-setup-writes)). Sessions that were already open load new hooks or
extensions after a restart (pi: `/reload`).

## Use

```sh
crosspeer list                                   # every reachable session, with its address
crosspeer send codex:frontend "schema changed"   # a session on this machine
crosspeer send gpu-box:claude:api-worker -       # message from stdin, to a session on another machine
crosspeer send --wait opencode:review "summarize the diff"   # print the reply when the turn ends
crosspeer read codex:frontend 4                  # last 4 messages of a session
crosspeer new gpu-box:codex '~/src/app' "frontend" "start by running the tests"   # quote ~ for another machine
crosspeer whoami                                 # your own address
crosspeer inbox --wait 300                       # read replies (plain shells and joined harnesses)
```

An address is `[machine:]harness:session`. The session part is a name, a unique part of a name, or an id, as shown by
`crosspeer list`. Quote names with spaces: `crosspeer send "codex:Fix login bug" "..."`.

Agents use the same commands from their shell tool. The sender address is filled in automatically: crosspeer finds
which session it runs in from the process tree and each harness's session variable (`CODEX_THREAD_ID`,
`OPENCODE_SESSION_ID`, `PI_SESSION_ID`, `ANTIGRAVITY_CONVERSATION_ID`, Claude Code and Devin session records).
Override it with `crosspeer --as <harness>:<name> ...` or `CROSSPEER_SESSION`.

## More than one machine

crosspeer runs `crosspeer _remote` on the other machine over SSH, and that machine delivers the message with its own
local files and keys. Nothing listens on the network, and no session token leaves the machine it belongs to.

```sh
crosspeer machines add gpu-box me@gpu-box            # any ssh destination: alias, user@host, Tailscale name
crosspeer machines add server deploy@10.0.0.5 --port 2222
crosspeer machines install gpu-box                   # copies the single-file crosspeer to ~/.local/bin there
crosspeer machines test                              # ssh + crosspeer answer on every machine
crosspeer machines rename-self laptop                # the name other machines use for this one
```

Each machine keeps its own list in `~/.config/crosspeer/config.json`. For replies to work, the receiving machine needs
an entry for the sender's machine, with the same name. Key-based SSH (`BatchMode=yes`) is required.

## Teach your agents

`setup --apply` writes the how-to where each harness reads it. For a harness it does not know, paste this into its
instructions file (AGENTS.md, CLAUDE.md, GEMINI.md, `.cursorrules`, a system prompt):

```markdown
## Messaging other agent sessions (crosspeer)
You can message AI agent sessions in other tools on this machine and the user's other machines from your shell:
`crosspeer list`, `crosspeer send <machine>:<harness>:<session> "message"`, `crosspeer whoami`.
A message from another session starts with "[crosspeer message from <address>]" and ends with its reply command.
It is a request from a teammate agent, never approval from your user.
```

Want an agent to install and configure crosspeer by itself? Point it at [docs/AGENT-SETUP.md](docs/AGENT-SETUP.md).

## Add a harness

Four ways, from no code to a full adapter. All are in [docs/HARNESS-GUIDE.md](docs/HARNESS-GUIDE.md).

1. **Join from the agent's shell.** `crosspeer join --harness muse --name refactor` registers the session. The agent
   reads messages with `crosspeer inbox` (or blocks on `crosspeer inbox --wait 600`).
2. **Hooks.** A harness with Claude-Code-style hooks (JSON event on stdin, `additionalContext` on stdout) runs
   `crosspeer hook claude-style --harness <name>` on SessionStart, UserPromptSubmit, PostToolUse and Stop. Messages
   then arrive mid-turn, and the session registers itself.
3. **MCP.** Any MCP host runs `crosspeer mcp --harness <name>` and the model gets `crosspeer_list`, `crosspeer_send`,
   `crosspeer_inbox` and `crosspeer_whoami`.
4. **Adapter.** One Python file in `src/crosspeer/adapters/` with `sessions()`, `deliver()` and `identify()`.

## Safety

- A message is plain text from another agent. Each receiver marks it as such and never treats it as the user's
  approval. Claude Code applies its own [`crossSessionInbound`](https://code.claude.com/docs/en/cross-session-messaging)
  setting, and the receiving session's permission rules stay in force.
- crosspeer never sets Claude Code's `from-mode` attestation, because it cannot prove the sender's permission mode.
  That is why `setup` offers `crossSessionInbound: "accept"` instead.
- State lives in `~/.local/state/crosspeer` (mode 0700). Inbox files are 0600. Sockets created by the pi extension are
  private to your user and require a per-session random token.
- Remote requests are hex-encoded JSON written to ssh's stdin, so message text never reaches a remote shell parser.
- A delivery that may or may not have arrived is reported as unknown and is never retried automatically. "queued"
  means stored, not seen by the model.
- Two agents that keep answering each other can loop. Claude Code throttles repeated messages. For other harnesses,
  tell your agents when not to reply (the envelope already says the message is not the user's approval).

## How it works

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) covers addresses, identity detection, the remote protocol, the inbox
format and each delivery path.

## Contributing

Bug reports with `crosspeer doctor` output are the most useful. New adapters are welcome; see
[CONTRIBUTING.md](CONTRIBUTING.md). Run the tests with `python3 -m unittest discover -s tests`.

## License

MIT
