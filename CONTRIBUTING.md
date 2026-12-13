# Contributing

## Report a problem

Open an issue with:

- the command you ran and its full output;
- `crosspeer --version` and `crosspeer doctor` output from the machines involved;
- the harness and its version (for example `codex --version`).

Remove session tokens, passwords and private paths before you paste. `doctor` does not print secrets.

## Develop

```sh
git clone https://github.com/nstegwart/crosspeer && cd crosspeer
python3 -m unittest discover -s tests      # no dependencies to install
PYTHONPATH=src python3 -m crosspeer list   # run from the source tree
python3 -m crosspeer bundle /tmp/crosspeer # build the single-file executable (PYTHONPATH=src)
```

To try changes without touching your real setup, also give crosspeer a throwaway home, because harness files
(`~/.claude`, `~/.codex`, `~/.gemini`, `~/.pi`, ...) are found from `HOME`:

```sh
T=$(mktemp -d)
env -u CODEX_HOME -u CLAUDE_CONFIG_DIR -u XDG_CONFIG_HOME -u XDG_STATE_HOME -u XDG_DATA_HOME -u OPENCODE_URL \
    HOME=$T CROSSPEER_STATE=$T/state CROSSPEER_CONFIG=$T/config.json PYTHONPATH=src python3 -m crosspeer setup --apply
```

`send` still reaches real running sessions (their sockets and APIs are not under `HOME`), so send test messages only
to `shell:<name>` or to sessions you started for the test.

## Rules for code

- Python 3.8 or newer, standard library only. crosspeer must run as one file on a machine with only `python3`.
- Never print, log or send a token, password or key. Read credentials on the machine that owns them and use them there.
- Never retry a delivery whose outcome is unknown. Report it as unknown.
- `setup --apply` must be idempotent and must back up every file before it changes it (`setup_util.backup`).
  A dry run must change nothing.
- `list` must be fast and must not start anything, except the Codex app-server, which Codex starts on demand
  anyway.
- Hooks must fail open: on any error, print `{}` and exit 0, so a crosspeer bug never blocks someone's agent.
- Every user-facing string is plain English: say what happened and what to run next.

## Add a harness adapter

Read [docs/HARNESS-GUIDE.md](docs/HARNESS-GUIDE.md), section D. A pull request for a new adapter should include:

1. the adapter module in `src/crosspeer/adapters/` and its name in `MODULES`;
2. a test in `tests/` that runs without the harness installed;
3. a row in the table in `README.md` and a section in `docs/HARNESSES.md`, including what does not work;
4. in the pull request description, the manual test you ran against the real harness: a busy session, an idle session,
   a closed session if the harness has them, and a reply back with `crosspeer send`.

## License

By contributing you agree that your contribution is licensed under the MIT license of this project.
