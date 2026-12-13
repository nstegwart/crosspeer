# Harness details

How crosspeer reaches each harness, what `setup --apply` changes for it, and what it cannot do. For a harness that
is not listed, see [HARNESS-GUIDE.md](HARNESS-GUIDE.md).

Run `crosspeer doctor` to see which of these are installed and connected on a machine.

## Claude Code

- **Sessions:** every running session writes `~/.claude/sessions/<pid>.json` (or under `$CLAUDE_CONFIG_DIR`) with the
  path of its inbox socket, and a sibling key file holds the session's token.
- **Delivery:** crosspeer writes one auth line and one message frame to that socket. This is what Claude Code's own
  cross-session messaging does on one machine. A busy session reads the message at its next step, and an idle session
  starts a turn. The token is read on the machine that owns the session and never sent anywhere.
- **Receiver's choice:** Claude Code applies its `crossSessionInbound` setting:
  - `accept`: the message is delivered;
  - `hold`: the message is shown to the user, not delivered;
  - `refuse`: the message is dropped;
  - unset: the message is delivered when the receiver prompts for permissions, and held for approval when it bypasses
    them.
  `setup --apply` sets `accept` in `~/.claude/settings.json`.
- **Not supported:** the `from-mode` attestation. crosspeer cannot prove the sender's permission mode, so it does not
  claim one.
- **Closed sessions:** a closed session has no socket, so crosspeer cannot reach it. Start Claude Code in the folder
  yourself (`claude`); the new session is listed as soon as it runs.
- **`--wait`:** not available. The receiver replies itself with the command in the envelope.
- **Identity:** found from the session file of the Claude Code process that runs the shell.

## Codex

- **Sessions:** crosspeer talks JSON-RPC to the Codex app-server over its control socket,
  `<CODEX_HOME>/app-server-control/app-server-control.sock`. `list` shows Codex threads while that daemon runs;
  `send`, `read` and `new` start it when needed (`codex app-server daemon start`). Set `CROSSPEER_CODEX_HOMES`
  (colon-separated) to include extra Codex homes.
- **Delivery to a loaded thread:** `turn/steer` when a turn is running, otherwise `turn/start`.
- **Delivery to a closed thread:** the thread is resumed (`thread/resume`), then the message starts a turn (receipt
  `resumed`).
- **Desktop app:** a thread the desktop app owns cannot be written by another client. crosspeer puts the message in
  the thread's queue (`thread/queue/add`) and opens `codex://threads/wake/<id>`. If the app takes the message within
  12 seconds, the receipt says `direct`. Otherwise it says `queued`, which means stored, not yet seen by the model.
- **`--wait`:** prints the agent's answer when the turn ends. Not available for desktop-owned threads.
- **Instructions:** `setup --apply` adds a short how-to block to `AGENTS.md` in each Codex home (Codex does not follow
  `@` imports).
- **Identity:** the `CODEX_THREAD_ID` variable that Codex sets for its shell tool.

## OpenCode

- **Sessions:** the OpenCode HTTP API (`/api/session`, `/api/session/active`). crosspeer finds the server in this
  order:
  1. `$OPENCODE_URL`, with `$OPENCODE_SERVER_USERNAME` and `$OPENCODE_SERVER_PASSWORD`;
  2. a listening `opencode serve` process on 127.0.0.1;
  3. the last URL that worked, which is cached without the password.
  The desktop app's password is read from `~/.config/opencode/service.json`.
- **Listing:** shows sessions that are busy or were updated in the last 7 days. `list --closed --all` shows
  everything.
- **Delivery:** `POST /api/session/<id>/prompt`. A busy session gets delivery `steer`, and an idle one starts a turn.
- **`--wait`:** yes.
- **Instructions:** `setup --apply` adds the how-to block to `~/.config/opencode/AGENTS.md`.
- **Identity:** `OPENCODE_SESSION_ID`.

## pi

- **Live sessions:** the crosspeer extension (`~/.pi/agent/extensions/crosspeer.ts`, copied by `setup --apply`)
  registers each session and listens on a private Unix socket (mode 0600, per-session random token). crosspeer pushes
  the envelope there, and the extension puts it on pi's own message queue: it starts a turn when pi is idle and steers
  the running turn when busy. Messages that arrive while pi prepares a prompt or compacts wait and join that turn, so
  messages sent back to back all arrive, once each.
- **Closed sessions:** a session file in `~/.pi/agent/sessions` is resumed headlessly with
  `pi --session <id> -p "<envelope>"`. If a pi process runs in the session's folder without the extension, crosspeer
  refuses, because the session may be open (run `/reload` in it, or set `CROSSPEER_PI_RESUME=force`).
- **`--wait`:** for closed sessions only.
- **Loading:** sessions that were already open load the extension after `/reload`.
- **Identity:** `PI_SESSION_ID`.

## Antigravity (desktop app and `agy` CLI)

- **Sessions:** the conversation summaries database under `~/.gemini/antigravity` and `~/.gemini/antigravity-cli`. A
  running CLI holds `presence/<id>.lock`.
- **Delivery:** the envelope goes into crosspeer's inbox for the conversation, and the crosspeer hook (registered in
  `~/.gemini/config/hooks.json`) injects it before the next model call. The Stop hook keeps a finishing turn going
  while messages wait.
- **Idle sessions:**
  - an idle desktop conversation is woken through the app's local service;
  - an idle CLI session inside tmux is woken by typing one short prompt into its pane, only when the prompt line is
    empty.
  Set `CROSSPEER_AGY_WAKE=0` to never wake a session.
- **Closed CLI conversations:** resumed with `agy --conversation <id> -p "<envelope>"`.
- **Identity:** `ANTIGRAVITY_CONVERSATION_ID`.

## Devin (CLI and Desktop)

- **Sessions:** `~/.local/share/devin/cli/sessions.db` and `session_locks/<id>.lock`.
- **Live sessions:** the crosspeer Devin plugin (installed with `devin plugins install --local` by `setup --apply`)
  reads the inbox on UserPromptSubmit, SessionStart, PostToolUse and Stop.
- **Idle open sessions:** Devin has no API to wake one, so it reads the message at its next activity.
- **Closed sessions:** resumed with `devin -r <id> -p "<envelope>"`, and `--wait` prints the answer.
- **`--wait` on a live session:** waits until the plugin reads the message, then prints only the answers written after
  that, once the session has been quiet for 30 seconds.
- **Loading:** plugin hooks load when a session starts, so sessions that were open before the install need a restart.

## Gemini and other MCP hosts

- **How it works:** `crosspeer mcp` is a stdio MCP server with four tools: `crosspeer_list`, `crosspeer_send`,
  `crosspeer_inbox` and `crosspeer_whoami`. `setup --apply` registers it for the Gemini CLI (`~/.gemini/settings.json`)
  and the Gemini desktop app (`~/.gemini/config/mcp_config.json`).
- **Address:** `gemini` (or `<machine>:gemini`) is the default channel; `gemini:<channel>` names another one. Messages
  wait until the model calls `crosspeer_inbox`.
- **Not supported:** an idle chat cannot be woken. Use it as request and reply: the model sends a message, then calls
  `crosspeer_inbox` with `wait_seconds`.

## Joined harnesses and plain shells

- **Joined:** any harness can register a session with `crosspeer join`, or automatically with the Claude-style hook.
  See [HARNESS-GUIDE.md](HARNESS-GUIDE.md).
- **Delivery to a joined session:** crosspeer tries the session's own socket if it registered one, otherwise writes to
  its inbox and wakes its tmux pane if it has one and the pane shows an empty prompt.
- **Shell:** `shell:<name>` is an inbox for a plain terminal. It needs no registration. Read it with
  `crosspeer inbox --as shell:<name>`.

## Entries setup writes

Use these when setup refused a file that is not plain JSON, or when you prefer to edit by hand. `<crosspeer>` is the
output of `command -v crosspeer` (or `~/.local/bin/crosspeer`).

- **Claude Code**, `~/.claude/settings.json`: `"crossSessionInbound": "accept"`.
- **Antigravity**, `~/.gemini/config/hooks.json`, a top-level key:

  ```json
  "crosspeer": {
    "SessionStart":  [{"type": "command", "command": "<crosspeer> hook antigravity", "timeout": 10}],
    "PreInvocation": [{"type": "command", "command": "<crosspeer> hook antigravity", "timeout": 10}],
    "Stop":          [{"type": "command", "command": "<crosspeer> hook antigravity", "timeout": 10}]
  }
  ```

- **Gemini CLI and Gemini app**, `~/.gemini/settings.json` and `~/.gemini/config/mcp_config.json`:

  ```json
  "mcpServers": {"crosspeer": {"command": "<crosspeer>", "args": ["mcp", "--harness", "gemini"]}}
  ```

- **Codex, OpenCode:** the block between `<!-- crosspeer:start -->` and `<!-- crosspeer:end -->` in `AGENTS.md`
  (`crosspeer setup` prints it as part of the plan).
- **pi:** copy `src/crosspeer/integrations/pi/crosspeer.ts` to `~/.pi/agent/extensions/`.
- **Devin:** `devin plugins install --local -y <folder>` with the folder from `src/crosspeer/integrations/devin/`.

## What was tested

| Path | Result |
|---|---|
| Claude Code → Claude Code (same machine) | delivered into the running session |
| Claude Code → Codex (new thread via app-server), reply back | delivered, reply arrived; `--wait` printed the answer |
| Claude Code → pi (extension), reply back | turn started, reply arrived |
| Claude Code → pi, 5 messages sent at the same moment | all 5 arrived, once each |
| Claude Code → OpenCode (`crosspeer new` + send), reply back | delivered, reply arrived |
| macOS → Linux over SSH, joined harness, reply back | delivered to the inbox, reply arrived |
| Claude Code → closed Antigravity CLI conversation (`--wait`) | resumed, answer printed |
| Claude Code → closed Devin session (`--wait`), reply back | resumed, answer printed, reply arrived |
| MCP server (stdio, as an MCP host would call it): whoami, inbox, send | message received, reply arrived |
| Antigravity desktop wake, Devin live-session plugin, Gemini app itself | not yet tested end to end. Reports welcome |

Versions: Claude Code 2.1.337, Codex CLI 0.177, OpenCode 1.19.5, pi 0.84.4, agy 1.5.30, Devin 3000.16, on macOS 26 and
Ubuntu.
