# -*- coding: utf-8 -*-
"""Claude 程序管理 單元測試。

全部以 mock 取代 ps / lsof / os.kill / open：測試中絕不對真實程序送訊號、不開啟任何 URL。
"""
import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app  # noqa: E402

SID = "local_11111111-2222-3333-4444-555555555555"
SID2 = "local_aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
DESK = app.DESKTOP_EXE_PREFIX + "2.1.0/000000000000/claude.app/Contents/MacOS/claude"
NOW = 1_800_000_000_000
FAKE_TOKEN = "sk-ant-oat01-FAKEFAKEFAKE-SECRET"


def ps_line(pid, ppid, rss, cpu, etime, path):
    return "%6d %6d %8d %5.1f %12s %s" % (pid, ppid, rss, cpu, etime, path)


class FakeRunner:
    """依指令回傳預設輸出；未定義的指令回 (1, "")。"""

    def __init__(self, table_lines, envs=None, alive=None):
        self.table = "\n".join(table_lines) + "\n"
        self.envs = envs or {}
        self.alive = set(alive or [])
        self.calls = []

    def __call__(self, args, timeout=8.0):
        self.calls.append(list(args))
        if args[:2] == ["/bin/ps", "-axo"]:
            return 0, self.table
        if args[:2] == ["/bin/ps", "eww"]:
            pid = int(args[-1])
            return (0, self.envs[pid]) if pid in self.envs else (1, "")
        if args[:3] == ["/bin/ps", "-o", "pid="]:
            pid = int(args[-1])
            return (0, "%d\n" % pid) if pid in self.alive else (1, "")
        if args[:3] == ["/bin/ps", "-o", "command="]:
            return 0, "claude --dangerously-skip-permissions --model=opus secretvalue\n"
        if args and args[0] == "/usr/sbin/lsof":
            return 0, ""
        return 1, ""


def env_for(sid):
    return ("/path/claude HOME=/home/demo CLAUDE_CODE_OAUTH_TOKEN=%s "
            "CLAUDE_CODE_HOST_SESSION_ID=%s ANTHROPIC_API_KEY=%s\n" % (FAKE_TOKEN, sid, FAKE_TOKEN))


def forbidden_kill(pid, sig):
    raise AssertionError("測試中不得對程序送訊號（pid=%s sig=%s）" % (pid, sig))


def forbidden_open(args):
    raise AssertionError("測試中不得呼叫 open：%r" % (args,))


class BaseCase(unittest.TestCase):
    def setUp(self):
        self._saved = (
            app.RUNNER,
            app.KILL_FN,
            app.OPEN_FN,
            app.SLEEP_FN,
            app.ACTIONS_LOG,
            app.LOG_DIR,
            app.PORT,
            app._STATE_SNAPSHOT,
        )
        app.configure_port(app.DEFAULT_PORT)
        app._STATE_SNAPSHOT = None
        app.KILL_FN = forbidden_kill
        app.OPEN_FN = forbidden_open
        app.SLEEP_FN = lambda s: None
        self.tmp = tempfile.TemporaryDirectory()
        app.LOG_DIR = Path(self.tmp.name)
        app.ACTIONS_LOG = Path(self.tmp.name) / "actions.log"
        self.p_now = mock.patch.object(app, "now_ms", return_value=NOW)
        self.p_now.start()

    def tearDown(self):
        self.p_now.stop()
        (
            app.RUNNER,
            app.KILL_FN,
            app.OPEN_FN,
            app.SLEEP_FN,
            app.ACTIONS_LOG,
            app.LOG_DIR,
            saved_port,
            app._STATE_SNAPSHOT,
        ) = self._saved
        app.configure_port(saved_port)
        self.tmp.cleanup()

    def meta(self, sid=SID, minutes_ago=600, archived=False, title="測試 session"):
        return {sid: {"sessionId": sid, "title": title, "cwd": "/workspace/demo/專案 A", "model": "claude-opus-5-5",
                      "effort": "high", "isArchived": archived, "lastActivityAt": NOW - minutes_ago * 60000,
                      "createdAt": NOW - 10 ** 8, "remoteControlAutoEligible": True}}


class ParseTests(BaseCase):
    def test_ps_path_with_spaces(self):
        text = ps_line(4965, 4964, 145648, 0.1, "01-07:04:57", DESK) + "\n" + \
            ps_line(1986, 1979, 1000, 0.0, "06-23:28:12", "-/bin/zsh") + "\n"
        rows = app.parse_ps_output(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["pid"], 4965)
        self.assertEqual(rows[0]["ppid"], 4964)
        self.assertEqual(rows[0]["rss_kb"], 145648)
        self.assertEqual(rows[0]["path"], DESK)
        self.assertIn("Application Support", rows[0]["path"])
        self.assertEqual(app.comm_basename(rows[0]["path"]), "claude")
        self.assertEqual(app.comm_basename(rows[1]["path"]), "zsh")
        self.assertTrue(app.is_desktop_exe(rows[0]["path"]))
        self.assertFalse(app.is_desktop_exe("claude"))

    def test_ps_ignores_garbage(self):
        self.assertEqual(app.parse_ps_output("abc def\n\n  12 x 3 4 5 /a\n"), [])

    def test_etime(self):
        self.assertEqual(app.etime_to_seconds("05:03"), 303)
        self.assertEqual(app.etime_to_seconds("03:17:04"), 3 * 3600 + 17 * 60 + 4)
        self.assertEqual(app.etime_to_seconds("01-07:04:57"), 86400 + 7 * 3600 + 4 * 60 + 57)
        self.assertEqual(app.etime_to_seconds("bad"), 0)

    def test_extract_session_id_only(self):
        sid = app.extract_host_session_id(env_for(SID))
        self.assertEqual(sid, SID)
        self.assertNotIn("sk-ant", sid)
        self.assertNotIn("TOKEN", sid)
        self.assertNotIn(FAKE_TOKEN, json.dumps(sid))

    def test_extract_session_id_missing_or_ambiguous(self):
        self.assertIsNone(app.extract_host_session_id("HOME=/x TOKEN=%s" % FAKE_TOKEN))
        both = "CLAUDE_CODE_HOST_SESSION_ID=%s CLAUDE_CODE_HOST_SESSION_ID=%s" % (SID, SID2)
        self.assertIsNone(app.extract_host_session_id(both))

    def test_read_host_session_id_never_leaks(self):
        app.RUNNER = FakeRunner([], envs={4965: env_for(SID)})
        self.assertEqual(app.read_host_session_id(4965), SID)
        self.assertIsNone(app.read_host_session_id(1234))

    def test_sanitize_args_drops_values(self):
        out = app.sanitize_args("claude --dangerously-skip-permissions --model=opus --api-key %s -p hi" % FAKE_TOKEN)
        self.assertEqual(out, ["claude", "--dangerously-skip-permissions", "--model", "--api-key"])
        self.assertNotIn(FAKE_TOKEN, json.dumps(out))

    def test_session_id_format(self):
        self.assertTrue(app.is_valid_session_id(SID))
        for bad in ("local_123", SID.upper(), SID + "x", "x" + SID, "local_../../etc", None, 123, SID + "\n"):
            self.assertFalse(app.is_valid_session_id(bad), bad)


class ClassifyTests(BaseCase):
    def test_active_by_cpu(self):
        st, can, _ = app.classify(5.0, 600, [], 99999, True)
        self.assertEqual((st, can), ("active", False))

    def test_active_by_recent_activity(self):
        st, can, _ = app.classify(0.1, 2.5, [], 99999, True)
        self.assertEqual((st, can), ("active", False))

    def test_busy_children(self):
        for child in ("zsh", "bash", "sh", "python", "python3", "Python"):
            st, can, reason = app.classify(0.1, 600, ["demo_mcp_server", child], 99999, True)
            self.assertEqual((st, can), ("busy_children", False), child)
            self.assertIn(child, reason)

    def test_mcp_children_do_not_block(self):
        st, can, _ = app.classify(0.1, 600, ["demo_mcp_server", "node", "zshrc-helper"], 99999, True)
        self.assertEqual((st, can), ("idle", True))

    def test_idle(self):
        st, can, _ = app.classify(0.1, 600, [], 99999, True)
        self.assertEqual((st, can), ("idle", True))

    def test_unknown_without_session_id(self):
        st, can, _ = app.classify(0.1, None, [], 99999, False)
        self.assertEqual(can, False)
        self.assertEqual(st, "unknown")

    def test_fresh_process_without_metadata_is_active(self):
        st, can, _ = app.classify(0.1, None, [], 60, True)
        self.assertEqual((st, can), ("active", False))


class TerminateTests(BaseCase):
    def _runner(self, path=DESK, cpu=0.1, env_sid=SID, children=(), alive=(4965,)):
        lines = [ps_line(4964, 1, 1000, 0.0, "02-00:00:00", "/Applications/Claude.app/Contents/Helpers/disclaimer"),
                 ps_line(4965, 4964, 145648, cpu, "01-07:04:57", path)]
        for i, c in enumerate(children):
            lines.append(ps_line(5000 + i, 4965, 100, 0.0, "01:00", c))
        return FakeRunner(lines, envs={4965: env_for(env_sid)}, alive=alive)

    def _with_meta(self, **kw):
        return mock.patch.object(app, "load_sessions_metadata", return_value=self.meta(**kw))

    def test_refuse_session_mismatch(self):
        app.RUNNER = self._runner(env_sid=SID2)
        with self._with_meta():
            res = app.terminate_one(4965, SID)
        self.assertEqual(res["result"], "refused")
        self.assertIn("不符", res["reason"])

    def test_refuse_path_not_desktop(self):
        app.RUNNER = self._runner(path="/usr/local/bin/claude")
        with self._with_meta():
            res = app.terminate_one(4965, SID)
        self.assertEqual(res["result"], "refused")
        self.assertIn("claude-code", res["reason"])

    def test_refuse_path_traversal_lookalike(self):
        app.RUNNER = self._runner(path=app.DESKTOP_EXE_PREFIX + "../../../tmp/claude")
        with self._with_meta():
            res = app.terminate_one(4965, SID)
        self.assertEqual(res["result"], "refused")

    def test_refuse_not_claude(self):
        app.RUNNER = self._runner(path=app.DESKTOP_EXE_PREFIX + "x/node")
        with self._with_meta():
            res = app.terminate_one(4965, SID)
        self.assertEqual(res["result"], "refused")

    def test_refuse_active_cpu(self):
        app.RUNNER = self._runner(cpu=12.0)
        with self._with_meta():
            res = app.terminate_one(4965, SID)
        self.assertEqual(res["result"], "refused")
        self.assertIn("不是閒置", res["reason"])

    def test_refuse_active_recent(self):
        app.RUNNER = self._runner()
        with self._with_meta(minutes_ago=1):
            res = app.terminate_one(4965, SID)
        self.assertEqual(res["result"], "refused")

    def test_refuse_busy_children(self):
        app.RUNNER = self._runner(children=["-/bin/zsh"])
        with self._with_meta():
            res = app.terminate_one(4965, SID)
        self.assertEqual(res["result"], "refused")

    def test_refuse_missing_process(self):
        app.RUNNER = FakeRunner([])
        with self._with_meta():
            res = app.terminate_one(4965, SID)
        self.assertEqual(res["result"], "refused")

    def test_success_uses_sigterm_only(self):
        runner = self._runner()
        app.RUNNER = runner
        sent = []

        def fake_kill(pid, sig):
            sent.append((pid, sig))
            runner.alive.discard(pid)

        app.KILL_FN = fake_kill
        with self._with_meta():
            res = app.terminate_one(4965, SID)
        self.assertEqual(res["result"], "terminated")
        self.assertEqual(sent, [(4965, signal.SIGTERM)])
        self.assertEqual(res["title"], "測試 session")

    def test_still_running_never_sigkill(self):
        runner = self._runner()
        app.RUNNER = runner
        sent = []
        app.KILL_FN = lambda pid, sig: sent.append((pid, sig))
        with self._with_meta(), mock.patch.object(app, "TERM_WAIT_SECONDS", 0):
            res = app.terminate_one(4965, SID)
        self.assertEqual(res["result"], "still_running")
        self.assertEqual(sent, [(4965, signal.SIGTERM)])

    def test_handle_terminate_validation_and_log(self):
        status, payload = app.handle_terminate({"items": [{"pid": 4965, "session_id": "bad"}]})
        self.assertEqual(status, 400)
        status, payload = app.handle_terminate({"items": [{"pid": i, "session_id": SID} for i in range(2, 50)]})
        self.assertEqual(status, 400)
        status, payload = app.handle_terminate({"items": [{"pid": True, "session_id": SID}]})
        self.assertEqual(status, 400)
        app.RUNNER = self._runner(env_sid=SID2)
        with self._with_meta():
            status, payload = app.handle_terminate({"items": [{"pid": 4965, "session_id": SID}]})
        self.assertEqual(status, 200)
        self.assertEqual(payload["results"][0]["result"], "refused")
        log = app.ACTIONS_LOG.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(log), 1)
        rec = json.loads(log[0])
        self.assertEqual(set(rec), {"time", "action", "pid", "session_id", "title", "result", "reason"})
        self.assertNotIn("sk-ant", log[0])


class StateTests(BaseCase):
    def test_state_has_no_secrets(self):
        lines = [ps_line(4964, 1, 1000, 0.0, "02-00:00:00", "/Applications/Claude.app/Contents/Helpers/disclaimer"),
                 ps_line(4965, 4964, 145648, 0.1, "01-07:04:57", DESK),
                 ps_line(1979, 1840, 100, 0.0, "07-00:00:00", "/usr/bin/login"),
                 ps_line(1840, 1, 100, 0.0, "07-00:00:00", "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal"),
                 ps_line(1986, 1979, 100, 0.0, "07-00:00:00", "-/bin/zsh"),
                 ps_line(3473, 1986, 209424, 0.6, "06-23:28:12", "claude")]
        app.RUNNER = FakeRunner(lines, envs={4965: env_for(SID)})
        meta = self.meta()
        meta.update(self.meta(sid=SID2, minutes_ago=60 * 24 * 3, title="已關閉"))
        with mock.patch.object(app, "load_sessions_metadata", return_value=meta), \
                mock.patch.object(app, "read_governor_lines", return_value=[]):
            st = app.collect_state(14)
        text = json.dumps(st, ensure_ascii=False)
        for word in ("sk-ant", "TOKEN", "API_KEY", "secretvalue", "opus secret"):
            self.assertNotIn(word, text)
        self.assertEqual(st["summary"]["desktop"], 1)
        self.assertEqual(st["summary"]["terminal"], 1)
        self.assertEqual(st["summary"]["idle"], 1)
        self.assertEqual(st["desktop"][0]["session_id"], SID)
        self.assertEqual(st["terminal"][0]["parent_chain"], ["zsh", "login", "Terminal"])
        self.assertEqual(st["terminal"][0]["args"], ["claude", "--dangerously-skip-permissions", "--model"])
        self.assertEqual([c["session_id"] for c in st["closed"]], [SID2])

    def test_unknown_session_title(self):
        lines = [ps_line(4965, 1, 1000, 0.1, "01-00:00:00", DESK)]
        app.RUNNER = FakeRunner(lines, envs={4965: env_for(SID)})
        with mock.patch.object(app, "load_sessions_metadata", return_value={}), \
                mock.patch.object(app, "read_governor_lines", return_value=[]):
            st = app.collect_state(14)
        self.assertEqual(st["desktop"][0]["title"], "（未知 session）")

    def test_metadata_whitelist(self):
        with tempfile.TemporaryDirectory() as d:
            sub = Path(d) / "a" / "b"
            sub.mkdir(parents=True)
            (sub / ("%s.json" % SID)).write_text(json.dumps({
                "sessionId": SID, "title": "t", "cwd": "/x", "model": "m", "isArchived": False,
                "lastActivityAt": 5, "createdAt": 1, "secretThing": FAKE_TOKEN}), encoding="utf-8")
            (sub / ("deleted_%s" % SID2[6:])).write_text("x", encoding="utf-8")
            meta = app.load_sessions_metadata(Path(d))
        self.assertEqual(list(meta), [SID])
        self.assertNotIn("secretThing", meta[SID])
        self.assertNotIn(FAKE_TOKEN, json.dumps(meta))

    def test_governor_lines(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "main.log"
            lines = ["line %d" % i for i in range(3000)]
            lines[100] = "[CliGovernor] too old"
            lines[2500] = "[CliGovernor] at cap; yielding warm spawn"
            lines[2600] = "[CliGovernor] memory pressure (warning) token=%s" % FAKE_TOKEN
            lines[2700] = "[CliGovernor] c"
            lines[2800] = "[CliGovernor] d"
            p.write_text("\n".join(lines) + "\n", encoding="utf-8")
            got = app.read_governor_lines(p)
            self.assertEqual(len(got), 3)
            self.assertNotIn("too old", " ".join(got))
            self.assertNotIn(FAKE_TOKEN, " ".join(got))
            self.assertEqual(app.read_governor_lines(Path(d) / "missing.log"), [])


class PortConfigTests(BaseCase):
    def test_resolve_port_priority(self):
        self.assertEqual(app.resolve_port(cli_port=None, env_port=""), app.DEFAULT_PORT)
        self.assertEqual(app.resolve_port(cli_port=None, env_port="5123"), 5123)
        self.assertEqual(app.resolve_port(cli_port=5200, env_port="5123"), 5200)

    def test_invalid_port_rejected(self):
        for bad in (0, -1, 65536, True, "abc", "0", "70000", ""):
            with self.assertRaises(ValueError, msg=repr(bad)):
                app.parse_port(bad)

    def test_configure_port_updates_security_allowlists(self):
        app.configure_port(5123)
        self.assertTrue(app.check_host("127.0.0.1:5123"))
        self.assertTrue(app.check_host("localhost:5123"))
        self.assertFalse(app.check_host("127.0.0.1:5098"))
        self.assertTrue(app.check_origin("http://127.0.0.1:5123"))
        self.assertFalse(app.check_origin("http://127.0.0.1:5098"))
        status, _, _ = app.dispatch("GET", "/api/health", {"host": "127.0.0.1:5123"}, b"")
        self.assertEqual(status, 200)
        status, _, _ = app.dispatch("GET", "/api/health", {"host": "127.0.0.1:5098"}, b"")
        self.assertEqual(status, 403)


class HttpSecurityTests(BaseCase):
    H = {"host": "127.0.0.1:5098"}

    def test_host_check(self):
        self.assertTrue(app.check_host("127.0.0.1:5098"))
        self.assertTrue(app.check_host("localhost:5098"))
        for bad in (None, "", "evil.com", "evil.com:5098", "127.0.0.1", "127.0.0.1:5099", "localhost"):
            self.assertFalse(app.check_host(bad), bad)
        status, _, _ = app.dispatch("GET", "/api/health", {"host": "attacker.example:5098"}, b"")
        self.assertEqual(status, 403)
        status, _, body = app.dispatch("GET", "/api/health", dict(self.H), b"")
        self.assertEqual((status, json.loads(body)), (200, {"ok": True}))

    def test_origin_check(self):
        h = dict(self.H, origin="http://evil.example")
        status, _, _ = app.dispatch("GET", "/api/health", h, b"")
        self.assertEqual(status, 403)

    def test_post_requires_headers(self):
        body = json.dumps({"session_id": SID}).encode()
        cases = [
            {},
            {"content-type": "application/json"},
            {"x-requested-with": "claude-proc-manager"},
            {"content-type": "text/plain", "x-requested-with": "claude-proc-manager"},
            {"content-type": "application/json", "x-requested-with": "XMLHttpRequest"},
        ]
        for extra in cases:
            h = dict(self.H, **extra)
            status, _, _ = app.dispatch("POST", "/api/open", h, body)
            self.assertEqual(status, 403, extra)
            status, _, _ = app.dispatch("POST", "/api/terminate", h, b'{"items":[]}')
            self.assertEqual(status, 403, extra)

    def test_post_body_limit(self):
        h = dict(self.H, **{"content-type": "application/json", "x-requested-with": "claude-proc-manager"})
        status, _, _ = app.dispatch("POST", "/api/open", h, b" " * (64 * 1024 + 1))
        self.assertEqual(status, 413)

    def test_open_validation(self):
        h = dict(self.H, **{"content-type": "application/json; charset=utf-8",
                            "x-requested-with": "claude-proc-manager"})
        status, _, _ = app.dispatch("POST", "/api/open", h, json.dumps({"session_id": "local_x; rm -rf"}).encode())
        self.assertEqual(status, 400)
        with mock.patch.object(app, "load_sessions_metadata", return_value={}):
            status, _, _ = app.dispatch("POST", "/api/open", h, json.dumps({"session_id": SID}).encode())
        self.assertEqual(status, 404)
        calls = []
        app.OPEN_FN = lambda args: calls.append(args) or 0
        with mock.patch.object(app, "load_sessions_metadata", return_value=self.meta()):
            status, _, body = app.dispatch("POST", "/api/open", h, json.dumps({"session_id": SID}).encode())
        self.assertEqual(status, 200)
        self.assertEqual(calls, [["/usr/bin/open", "claude://claude.ai/epitaxy/%s" % SID]])

    def test_static_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "static"
            base.mkdir()
            (base / "index.html").write_text("<p>ok</p>", encoding="utf-8")
            (base / "app.js").write_text("1", encoding="utf-8")
            (base / ".hidden.js").write_text("1", encoding="utf-8")
            (Path(d) / "secret.json").write_text("{}", encoding="utf-8")
            os.symlink(str(Path(d) / "secret.json"), str(base / "link.json"))
            ok = app.resolve_static("/", base)
            self.assertEqual(ok.name, "index.html")
            self.assertEqual(app.resolve_static("/static/app.js?v=1", base).name, "app.js")
            for bad in ("/static/../secret.json", "/static/%2e%2e/secret.json", "/static/..%2fsecret.json",
                        "/../secret.json", "/static/.hidden.js", "/static/link.json", "/app.py",
                        "/static/%2e%2e%2f%2e%2e%2fapp.py", "/static/..\\secret.json", "/static/a%00.js",
                        "/static/"):
                self.assertIsNone(app.resolve_static(bad, base), bad)

    def test_dispatch_static_404(self):
        status, _, _ = app.dispatch("GET", "/static/../app.py", dict(self.H), b"")
        self.assertEqual(status, 404)
        status, _, _ = app.dispatch("GET", "/app.py", dict(self.H), b"")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
