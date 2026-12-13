#!/bin/sh
# crosspeer installer: puts one self-contained executable in ~/.local/bin (or $CROSSPEER_BIN).
# Needs python3 >= 3.8 and git or curl. No other dependencies, no root.
#
#   curl -fsSL https://raw.githubusercontent.com/nstegwart/crosspeer/main/install.sh | sh
#   curl -fsSL .../install.sh | sh -s -- --setup        # also connect the harnesses installed here
#
# Safe to run again: it replaces the executable and changes nothing else (unless --setup is given, which runs
# `crosspeer setup --apply`; that backs up every file it edits).
set -eu

REPO="${CROSSPEER_REPO:-https://github.com/nstegwart/crosspeer}"
REF="${CROSSPEER_REF:-main}"
BIN_DIR="${CROSSPEER_BIN:-$HOME/.local/bin}"
SETUP=0
for arg in "$@"; do
  case "$arg" in
    --setup) SETUP=1 ;;
    -h|--help)
      cat <<'HELP'
crosspeer installer: puts one self-contained executable in ~/.local/bin (or $CROSSPEER_BIN).
  curl -fsSL https://raw.githubusercontent.com/nstegwart/crosspeer/main/install.sh | sh
  curl -fsSL .../install.sh | sh -s -- --setup     # also run `crosspeer setup --apply`
Environment: CROSSPEER_BIN (install folder), CROSSPEER_REPO and CROSSPEER_REF (source to build from).
HELP
      exit 0 ;;
  esac
done

PY="$(command -v python3 || true)"
[ -n "$PY" ] || { echo "crosspeer: python3 is required" >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' || { echo "crosspeer: python3 >= 3.8 is required" >&2; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
if command -v git >/dev/null 2>&1; then
  git clone --quiet --depth 1 --branch "$REF" "$REPO" "$TMP/src"
else
  curl -fsSL "$REPO/archive/refs/heads/$REF.tar.gz" | tar -xz -C "$TMP"
  mv "$TMP"/crosspeer-* "$TMP/src"
fi

mkdir -p "$BIN_DIR"
# run from the temp folder: `python -m` puts the current folder first on sys.path
(cd "$TMP" && PYTHONPATH="$TMP/src/src" "$PY" -m crosspeer bundle "$BIN_DIR/crosspeer" >/dev/null)
echo "installed $("$BIN_DIR/crosspeer" --version) at $BIN_DIR/crosspeer"

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) echo "note: $BIN_DIR is not on PATH. Add this to your shell profile: export PATH=\"$BIN_DIR:\$PATH\"" ;;
esac

if [ "$SETUP" = 1 ]; then
  "$BIN_DIR/crosspeer" setup --apply
else
  echo "next: crosspeer setup            (shows what it would connect; then crosspeer setup --apply)"
fi
