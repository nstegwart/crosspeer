"""Where crosspeer itself lives: the command hooks should run, bundled integration files, and the single-file build."""
from __future__ import annotations

import io
import os
import shlex
import shutil
import stat
import sys
import zipfile
from typing import List

PKG_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.expanduser(os.environ.get("CROSSPEER_DATA") or
                              os.path.join(os.environ.get("XDG_DATA_HOME") or "~/.local/share", "crosspeer"))


def _zip_root() -> str:
    """Path of the .pyz when crosspeer runs from a single-file build, else ''."""
    p = PKG_DIR
    while p and p != os.path.dirname(p):
        if os.path.isfile(p) and zipfile.is_zipfile(p):
            return p
        p = os.path.dirname(p)
    return ""


def command() -> List[str]:
    """argv that runs this same crosspeer from any environment (hooks often run with a minimal PATH)."""
    z = _zip_root()
    if z:
        return [sys.executable, z]
    exe = shutil.which("crosspeer")
    if exe:
        exe = os.path.abspath(exe)
        try:
            with open(exe, "rb") as fh:
                if zipfile.is_zipfile(fh):
                    return [sys.executable, exe]
        except OSError:
            pass
        return [exe]
    # Not installed on PATH (a venv that is not active, or the source tree). `python -m` would put the current folder
    # first on sys.path, and hooks run in the user's project folder, so pin the package folder instead.
    root = os.path.dirname(PKG_DIR)
    return [sys.executable, "-c", f"import sys; sys.path[0] = {root!r}; from crosspeer.cli import main; sys.exit(main())"]


def command_str(*args: str) -> str:
    return " ".join(shlex.quote(a) for a in command() + list(args))


COMMON_BINS = ("~/.local/bin", "~/bin", "/usr/local/bin", "/opt/homebrew/bin", "/usr/bin", "/bin",
               "~/.cargo/bin", "~/.local/share/pipx/venvs/crosspeer/bin")


def reply_word() -> str:
    """How the envelope tells the receiving agent to call crosspeer. The bare name only when it sits in a directory
    that agent shells normally have on PATH; otherwise the absolute command, so the reply works from any harness."""
    if os.environ.get("CROSSPEER_REPLY_COMMAND"):
        return os.environ["CROSSPEER_REPLY_COMMAND"]
    exe = shutil.which("crosspeer")
    if exe:
        d = os.path.realpath(os.path.dirname(os.path.abspath(exe)))
        if d in {os.path.realpath(os.path.expanduser(b)) for b in COMMON_BINS}:
            return "crosspeer"
    return command_str()


def resource_bytes(rel: str) -> bytes:
    z = _zip_root()
    if z:
        inner = os.path.relpath(os.path.join(PKG_DIR, rel), z).replace(os.sep, "/")
        with zipfile.ZipFile(z) as zf:
            return zf.read(inner)
    with open(os.path.join(PKG_DIR, rel), "rb") as fh:
        return fh.read()


def materialize(rel_files: List[str], dest: str) -> str:
    """Copy bundled files (paths relative to the package) into dest, keeping their relative layout under the
    first common folder. Returns dest."""
    prefix = os.path.commonpath([os.path.dirname(r) for r in rel_files]) if len(rel_files) > 1 else os.path.dirname(rel_files[0])
    for rel in rel_files:
        out = os.path.join(dest, os.path.relpath(rel, prefix))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "wb") as fh:
            fh.write(resource_bytes(rel))
    return dest


def build_pyz() -> bytes:
    """A single executable file: '#!/usr/bin/env python3' + a zip of the package + __main__.py."""
    z = _zip_root()
    if z:
        with open(z, "rb") as fh:
            return fh.read()
    buf = io.BytesIO()
    buf.write(b"#!/usr/bin/env python3\n")
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("__main__.py", "import sys\nfrom crosspeer.cli import main\nsys.exit(main())\n")
        for root, dirs, files in os.walk(PKG_DIR):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for f in files:
                if f.endswith((".pyc", ".pyo")):
                    continue
                full = os.path.join(root, f)
                arc = os.path.join("crosspeer", os.path.relpath(full, PKG_DIR)).replace(os.sep, "/")
                zf.write(full, arc)
    return buf.getvalue()


def write_pyz(path: str) -> str:
    data = build_pyz()
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.chmod(tmp, os.stat(tmp).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    os.replace(tmp, path)
    return path
