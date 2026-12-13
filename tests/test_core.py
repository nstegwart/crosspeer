"""Core behaviour that does not need any harness installed. Run: python3 -m unittest discover -s tests"""
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

TMP = tempfile.mkdtemp(prefix="crosspeer-test-")
os.environ["CROSSPEER_STATE"] = os.path.join(TMP, "state")
os.environ["CROSSPEER_CONFIG"] = os.path.join(TMP, "config.json")
os.environ["CROSSPEER_MACHINE"] = "testbox"
os.environ.pop("CROSSPEER_SESSION", None)

from crosspeer import cli, config, inbox  # noqa: E402
from crosspeer.adapters.base import Ambiguous, NotFound, Session, pick, BUSY, IDLE, CLOSED  # noqa: E402
from crosspeer.envelope import Envelope  # noqa: E402
from crosspeer.hooks import claude_style  # noqa: E402


def run(*argv):
    out = io.StringIO()
    with redirect_stdout(out):
        code = cli.main(list(argv))
    return code, out.getvalue()


class AddressTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config.Config("laptop", {"gpu-box": config.Machine("gpu-box", "me@gpu")}, "/dev/null")

    def test_three_parts(self):
        self.assertEqual(cli.parse_address("gpu-box:codex:frontend", self.cfg), ("gpu-box", "codex", "frontend"))

    def test_harness_and_session(self):
        self.assertEqual(cli.parse_address("codex:frontend", self.cfg), ("laptop", "codex", "frontend"))

    def test_machine_and_session(self):
        self.assertEqual(cli.parse_address("gpu-box:frontend", self.cfg), ("gpu-box", "", "frontend"))

    def test_bare_session(self):
        self.assertEqual(cli.parse_address("frontend", self.cfg), ("laptop", "", "frontend"))

    def test_session_name_with_colon(self):
        self.assertEqual(cli.parse_address("codex:fix: login bug", self.cfg), ("laptop", "codex", "fix: login bug"))

    def test_bare_gemini_means_its_default_channel(self):
        self.assertEqual(cli.parse_address("gemini", self.cfg), ("laptop", "gemini", ""))
        self.assertEqual(cli.parse_address("gpu-box:gemini", self.cfg), ("gpu-box", "gemini", ""))
        self.assertEqual(cli.parse_address("gemini:review", self.cfg), ("laptop", "gemini", "review"))

    def test_unknown_machine_is_kept_for_a_clear_error(self):
        self.assertEqual(cli.parse_address("nowhere:codex:x", self.cfg), ("nowhere", "codex", "x"))


class PickTest(unittest.TestCase):
    rows = [Session("codex", "aaaa1111-2222", "frontend", IDLE), Session("codex", "bbbb3333-4444", "frontend-v2", BUSY),
            Session("codex", "cccc5555-6666", "backend", CLOSED)]

    def test_exact_name_beats_substring(self):
        self.assertEqual(pick(self.rows, "frontend", "Codex").id, "aaaa1111-2222")

    def test_id_prefix(self):
        self.assertEqual(pick(self.rows, "bbbb33", "Codex").name, "frontend-v2")

    def test_ambiguous_substring(self):
        with self.assertRaises(Ambiguous):
            pick(self.rows, "end", "Codex")

    def test_not_found(self):
        with self.assertRaises(NotFound):
            pick(self.rows, "nothing", "Codex")

    def test_same_id_in_two_harnesses_is_ambiguous(self):
        rows = [Session("codex", "abc123", "one", IDLE), Session("pi", "abc123", "two", IDLE)]
        with self.assertRaises(Ambiguous):
            pick(rows, "abc123", "agent")

    def test_live_wins_over_closed_duplicate(self):
        rows = [Session("x", "1", "same", CLOSED), Session("x", "2", "same", IDLE)]
        self.assertEqual(pick(rows, "same", "X").id, "2")


class EnvelopeTest(unittest.TestCase):
    def test_render_has_sender_body_and_reply(self):
        e = Envelope(sender="laptop:claude:api-worker", body="schema changed")
        text = e.render()
        self.assertTrue(text.startswith("[crosspeer message from laptop:claude:api-worker]\nschema changed"))
        self.assertIn("send laptop:claude:api-worker", text)
        self.assertIn("not approval from your user", text)

    def test_reply_address_with_spaces_is_quoted(self):
        e = Envelope(sender="laptop:opencode:Fix login", body="x")
        self.assertIn("send 'laptop:opencode:Fix login'", e.render())

    def test_json_round_trip(self):
        e = Envelope(sender="a:b:c", body="ünïcode ✓")
        self.assertEqual(Envelope.from_json(e.to_json()), e)


class InboxTest(unittest.TestCase):
    def test_append_read_drain(self):
        p = inbox.inbox_path("muse", "t1")
        inbox.append(p, Envelope("a:b:c", "one"))
        inbox.append(p, Envelope("a:b:c", "two"))
        self.assertEqual([m.body for m in inbox.read(p)], ["one", "two"])
        self.assertEqual(len(inbox.read(p, drain=True)), 2)
        self.assertEqual(inbox.read(p), [])

    def test_files_are_private(self):
        p = inbox.inbox_path("muse", "t2")
        inbox.append(p, Envelope("a:b:c", "x"))
        self.assertEqual(os.stat(p).st_mode & 0o077, 0)
        self.assertEqual(os.stat(os.path.dirname(p)).st_mode & 0o077, 0)

    def test_unsafe_ids_cannot_escape_the_state_dir(self):
        p = inbox.inbox_path("../../etc", "../passwd")
        self.assertTrue(os.path.realpath(p).startswith(os.path.realpath(os.environ["CROSSPEER_STATE"])))


class JoinedHarnessTest(unittest.TestCase):
    """A harness with no adapter: join, receive, read the inbox, leave."""

    def test_round_trip(self):
        code, out = run("join", "--harness", "muse", "--name", "refactor", "--pid", str(os.getpid()))
        self.assertEqual(code, 0, out)
        code, out = run("list", "--json")
        rows = json.loads(out)["testbox"]
        self.assertIn(("muse", "refactor"), [(r["harness"], r["name"]) for r in rows])

        code, out = run("--as", "shell:tester", "send", "muse:refactor", "please rename foo")
        self.assertEqual(code, 0, out)
        self.assertIn("[inbox]", out)

        code, out = run("inbox", "--as", "muse:refactor", "--json")
        msgs = json.loads(out)
        self.assertEqual(msgs[0]["body"], "please rename foo")
        self.assertEqual(msgs[0]["sender"], "testbox:shell:tester")

        code, out = run("leave", "muse:refactor")
        self.assertEqual(code, 0)

    def test_shell_inbox_needs_no_registration(self):
        code, out = run("--as", "muse:someone", "send", "shell:alice", "hi alice")
        self.assertEqual(code, 0, out)
        code, out = run("inbox", "--as", "shell:alice", "--json")
        self.assertEqual(json.loads(out)[0]["body"], "hi alice")

    def test_unregistered_harness_gives_join_hint(self):
        code, _ = run("send", "nosuch:abc", "x")
        self.assertEqual(code, 3)


class SocketWakeTest(unittest.TestCase):
    """The socket push used by the pi extension (and any harness that wants live delivery)."""

    def test_push_socket_with_token(self):
        path = os.path.join(tempfile.mkdtemp(dir="/tmp"), "s.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(1)
        got = {}

        def serve():
            conn, _ = srv.accept()
            req = json.loads(conn.recv(65536).split(b"\n")[0])
            got.update(req)
            conn.sendall(json.dumps({"ok": req["token"] == "t0k"}).encode() + b"\n")
            conn.close()

        threading.Thread(target=serve, daemon=True).start()
        self.assertEqual(inbox.push_socket(path, "t0k", Envelope("a:b:c", "hello"))[0], "ok")
        self.assertEqual(got["envelope"]["body"], "hello")
        srv.close()

    def test_push_socket_missing_is_not_connected(self):
        state, _ = inbox.push_socket("/tmp/does-not-exist.sock", "x", Envelope("a:b:c", "x"))
        self.assertEqual(state, inbox.NOT_CONNECTED)

    def test_push_socket_without_reply_is_unknown(self):
        # the envelope was sent and the session hung up without answering: never treat that as "not delivered"
        path = os.path.join(tempfile.mkdtemp(dir="/tmp"), "s.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(1)

        def serve():
            conn, _ = srv.accept()
            conn.recv(65536)
            conn.close()

        threading.Thread(target=serve, daemon=True).start()
        state, _ = inbox.push_socket(path, "t", Envelope("a:b:c", "x"))
        self.assertEqual(state, inbox.UNKNOWN_OUTCOME)
        srv.close()


class ClaudeStyleHookTest(unittest.TestCase):
    def test_session_start_registers_and_drains(self):
        out = claude_style({"session_id": "s-42", "hook_event_name": "SessionStart", "cwd": "/tmp/proj"}, "cursor")
        self.assertIn("crosspeer", out["hookSpecificOutput"]["additionalContext"])
        self.assertTrue(any(e["id"] == "s-42" for e in inbox.entries("cursor")))
        inbox.append(inbox.inbox_path("cursor", "s-42"), Envelope("a:b:c", "ping"))
        out = claude_style({"session_id": "s-42", "hook_event_name": "PostToolUse"}, "cursor")
        self.assertIn("ping", out["hookSpecificOutput"]["additionalContext"])
        inbox.append(inbox.inbox_path("cursor", "s-42"), Envelope("a:b:c", "stop-check"))
        out = claude_style({"session_id": "s-42", "hook_event_name": "Stop"}, "cursor")
        self.assertEqual(out["decision"], "block")
        self.assertEqual(claude_style({"session_id": "s-42", "hook_event_name": "Stop"}, "cursor"), {})


class CliTest(unittest.TestCase):
    def test_global_as_reaches_inbox(self):
        inbox.append(inbox.inbox_path("shell", "carol"), Envelope("a:b:c", "for carol"))
        code, out = run("--as", "shell:carol", "inbox", "--peek")
        self.assertEqual(code, 0)
        self.assertIn("for carol", out)
        os.environ.pop("CROSSPEER_SESSION", None)

    def test_hook_fails_open_with_a_broken_config(self):
        path = os.path.join(TMP, "broken.json")
        with open(path, "w") as fh:
            fh.write("{not json")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"CROSSPEER_CONFIG": path}), mock.patch("sys.stdin", io.StringIO("{}")), \
                redirect_stdout(out):
            code = cli.main(["hook", "claude-style", "--harness", "x"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "{}")

    def test_machines_remove_needs_a_name(self):
        self.assertEqual(run("machines", "remove")[0], 2)


class AuditFixesTest(unittest.TestCase):
    def test_unknown_machine_is_not_found(self):
        self.assertEqual(run("send", "nosuchbox:codex:x", "hi")[0], 3)

    def test_inbox_wait_without_message_times_out(self):
        code, out = run("--as", "shell:nobody-waits", "inbox", "--wait", "1")
        self.assertEqual(code, 6)
        os.environ.pop("CROSSPEER_SESSION", None)

    def test_leave_clears_unread_messages(self):
        d = tempfile.mkdtemp()
        old = os.getcwd()
        os.chdir(d)
        try:
            run("join", "--harness", "muse", "--name", "leaver", "--pid", str(os.getpid()))
            inbox.append(inbox.inbox_path("muse", "leaver"), Envelope("a:b:c", "old"))
            self.assertEqual(run("leave", "muse:leaver")[0], 0)
            run("join", "--harness", "muse", "--name", "leaver", "--pid", str(os.getpid()))
            self.assertEqual(inbox.read(inbox.inbox_path("muse", "leaver")), [])
            run("leave", "muse:leaver")
        finally:
            os.chdir(old)

    def test_join_refuses_a_name_taken_in_another_folder(self):
        a, b = tempfile.mkdtemp(), tempfile.mkdtemp()
        old = os.getcwd()
        try:
            os.chdir(a)
            self.assertEqual(run("join", "--harness", "muse", "--name", "twin", "--pid", str(os.getpid()))[0], 0)
            os.chdir(b)
            self.assertEqual(run("join", "--harness", "muse", "--name", "twin", "--pid", str(os.getpid()))[0], 2)
            os.chdir(a)
            run("leave", "muse:twin")
        finally:
            os.chdir(old)

    def test_join_refuses_a_name_a_hook_session_uses(self):
        claude_style({"session_id": "hook-sess-1", "hook_event_name": "UserPromptSubmit", "cwd": "/tmp/hookproj"}, "kiro")
        d = tempfile.mkdtemp()
        old = os.getcwd()
        os.chdir(d)
        try:
            self.assertEqual(run("join", "--harness", "kiro", "--name", "hookproj")[0], 2)
            self.assertEqual(run("leave", "kiro:hookproj")[0], 3)  # a hook entry is never removed by leave
            self.assertTrue(os.path.exists(inbox.registry_path("kiro", "hook-sess-1")))
        finally:
            os.chdir(old)

    def test_two_sessions_in_one_process_do_not_borrow_an_identity(self):
        from crosspeer import identity, procs
        inbox.write_entry({"harness": "same", "id": "s1", "name": "one", "hint_pid": 4242, "status": "idle"})
        inbox.write_entry({"harness": "same", "id": "s2", "name": "two", "hint_pid": 4242, "status": "idle"})
        with mock.patch.object(procs, "ancestors", return_value=iter([(4242, "myagent")])), \
                mock.patch.object(procs, "alive", return_value=True):
            me = identity._from_tree()
        self.assertTrue(me is None or me.harness != "same", me)
        inbox.remove_entry("same", "s1")
        inbox.remove_entry("same", "s2")

    def test_list_of_one_unknown_machine_fails(self):
        self.assertEqual(run("list", "nosuchbox")[0], 3)

    def test_leave_without_target_is_usage(self):
        os.environ.pop("CROSSPEER_SESSION", None)
        self.assertEqual(run("leave")[0], 2)

    def test_hook_sessions_in_one_folder_get_distinct_names(self):
        claude_style({"session_id": "aaaa1111", "hook_event_name": "SessionStart", "cwd": "/tmp/samefolder"}, "dup")
        claude_style({"session_id": "bbbb2222", "hook_event_name": "SessionStart", "cwd": "/tmp/samefolder"}, "dup")
        names = sorted(e["name"] for e in inbox.entries("dup"))
        self.assertEqual(len(set(names)), 2, names)
        self.assertIn("samefolder", names)

    def test_socket_and_inbox_carry_the_rendered_text(self):
        path = inbox.inbox_path("pi", "render-check")
        env = Envelope("laptop:claude:x", "hello")
        inbox.append(path, env)
        with open(path) as fh:
            line = json.loads(fh.readline())
        self.assertEqual(line["text"], env.render())
        self.assertEqual(inbox.read(path, drain=True)[0].body, "hello")

    def test_second_mcp_server_takes_its_own_channel(self):
        from crosspeer.mcp import Server
        inbox.write_entry({"harness": "muse", "id": "shared", "name": "shared", "pid": os.getppid(), "status": "idle"})
        srv = Server("muse", "shared")
        self.assertNotEqual(srv.channel, "shared")
        srv.leave()
        self.assertTrue(os.path.exists(inbox.registry_path("muse", "shared")))
        inbox.remove_entry("muse", "shared")
        os.environ.pop("CROSSPEER_SESSION", None)


class SetupFilesTest(unittest.TestCase):
    def test_unparsable_file_is_never_rewritten(self):
        from crosspeer.setup_util import Unparsable, json_load
        path = os.path.join(TMP, "with-comments.json")
        with open(path, "w") as fh:
            fh.write('{\n  // a comment\n  "theme": "dark"\n}\n')
        with self.assertRaises(Unparsable):
            json_load(path, {})
        self.assertEqual(json_load(os.path.join(TMP, "missing.json"), {"d": 1}), {"d": 1})

    def test_save_keeps_mode_and_follows_symlinks(self):
        from crosspeer.setup_util import json_save
        real = os.path.join(TMP, "real.json")
        link = os.path.join(TMP, "link.json")
        with open(real, "w") as fh:
            fh.write("{}")
        os.chmod(real, 0o600)
        os.symlink(real, link)
        json_save(link, {"a": 1})
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.stat(real).st_mode & 0o777, 0o600)
        with open(real) as fh:
            self.assertEqual(json.load(fh), {"a": 1})

    def test_non_utf8_file_is_unparsable(self):
        from crosspeer.setup_util import Unparsable, json_load
        path = os.path.join(TMP, "latin1.json")
        with open(path, "wb") as fh:
            fh.write(b'{"name": "\xe9"}')
        with self.assertRaises(Unparsable):
            json_load(path, {})

    def test_spawned_harness_does_not_inherit_the_mcp_identity(self):
        from crosspeer import procs
        with mock.patch.dict(os.environ, {"CROSSPEER_MCP_CHANNEL": "c", "CROSSPEER_MCP_HARNESS": "gemini"}):
            env = procs.clean_env()
        self.assertNotIn("CROSSPEER_MCP_CHANNEL", env)
        self.assertNotIn("CROSSPEER_MCP_HARNESS", env)

    def test_harness_pid_stops_at_terminal_wrappers(self):
        from crosspeer import procs
        tree = [(11, "-zsh"), (10, "sshd-session: me@ttys001"), (9, "codex")]
        with mock.patch.object(procs, "ancestors", return_value=iter(tree)):
            self.assertEqual(procs.harness_pid(), 0)
        tree = [(11, "-zsh"), (10, "tmux: server"), (9, "codex")]
        with mock.patch.object(procs, "ancestors", return_value=iter(tree)):
            self.assertEqual(procs.harness_pid(), 0)
        with mock.patch.object(procs, "ancestors", return_value=iter([(11, "bash"), (9, "/usr/bin/muse run")])):
            self.assertEqual(procs.harness_pid(), 9)

    def test_state_root_is_private(self):
        inbox.state_dir("inbox")
        self.assertEqual(os.stat(os.environ["CROSSPEER_STATE"]).st_mode & 0o777, 0o700)


class McpTest(unittest.TestCase):
    def test_send_of_dash_and_flags_is_a_message(self):
        from crosspeer.mcp import Server
        srv = Server("gemini", "mcp-test")
        for body in ("-", "--help"):
            code, text = srv.call("crosspeer_send", {"to": "shell:dave", "message": body})
            self.assertEqual(code, 0, text)
        got = [m.body for m in inbox.read(inbox.inbox_path("shell", "dave"), drain=True)]
        self.assertEqual(got, ["-", "--help"])
        os.environ.pop("CROSSPEER_SESSION", None)

    def test_non_object_request_does_not_stop_the_server(self):
        from crosspeer import mcp
        rin = io.BytesIO(b'null\n[1]\n{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
        rout = io.BytesIO()
        with mock.patch.object(mcp.sys, "stdin", mock.Mock(buffer=rin)), \
                mock.patch.object(mcp.sys, "stdout", mock.Mock(buffer=rout)):
            mcp.serve("gemini", "mcp-test2")
        replies = [json.loads(l) for l in rout.getvalue().splitlines()]
        self.assertEqual(replies[-1], {"jsonrpc": "2.0", "id": 1, "result": {}})
        os.environ.pop("CROSSPEER_SESSION", None)


class RemoteProtocolTest(unittest.TestCase):
    """`_remote` is what runs on the far side of ssh: it must answer one JSON line, also on errors."""

    def _remote(self, payload):
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["_remote", json.dumps(payload).encode().hex()])
        return json.loads(out.getvalue().strip().splitlines()[-1])

    def test_ping(self):
        r = self._remote({"op": "ping"})
        self.assertTrue(r["ok"])

    def test_send_to_shell(self):
        env = json.loads(Envelope("laptop:claude:x", "over ssh").to_json())
        r = self._remote({"op": "send", "harness": "shell", "session": "bob", "envelope": env})
        self.assertTrue(r["ok"], r)
        self.assertEqual(inbox.read(inbox.inbox_path("shell", "bob"), drain=True)[0].body, "over ssh")

    def test_error_is_json(self):
        r = self._remote({"op": "send", "harness": "nosuch", "session": "x",
                          "envelope": json.loads(Envelope("a:b:c", "x").to_json())})
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], 3)

    def test_ssh_command_is_built_without_shell_injection(self):
        cfg = config.Config("laptop", {"m": config.Machine("m", "me@host", 2222)}, "/dev/null")
        with mock.patch("subprocess.run") as run_:
            run_.return_value = mock.Mock(stdout='{"ok": true}\n', stderr="", returncode=0)
            cli.remote(cfg, "m", {"op": "send", "envelope": {"body": "$(rm -rf ~); `x`"}})
            argv = run_.call_args[0][0]
        self.assertEqual(argv[:2], ["ssh", "-o"])
        self.assertIn("-p", argv)
        self.assertTrue(argv[-1].endswith(" _remote -"))
        hexed = run_.call_args[1]["input"].strip()
        self.assertTrue(all(ch in "0123456789abcdef" for ch in hexed))
        self.assertNotIn("rm -rf", argv[-1])

    def test_request_on_stdin(self):
        payload = json.dumps({"op": "ping"}).encode().hex()
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(payload + "\n")), redirect_stdout(out):
            cli.main(["_remote", "-"])
        self.assertTrue(json.loads(out.getvalue().strip().splitlines()[-1])["ok"])


class BundleTest(unittest.TestCase):
    def test_single_file_build_runs(self):
        import subprocess
        out = os.path.join(TMP, "crosspeer.pyz")
        code, _ = run("bundle", out)
        self.assertEqual(code, 0)
        r = subprocess.run([sys.executable, out, "--version"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("crosspeer", r.stdout)


if __name__ == "__main__":
    unittest.main()
