"""N07: client config preview and safe merge (tools/mcp_config.py), and the acceptance
flow in a temporary profile: write the entry next to other entries, start the stdio
server exactly as the written config says, list tools, ask about Art. 1 of the
Constitution on the bundled sample, read the text with its source, reconnect.

Every path lives in a fresh temporary directory with its own HOME. The real HOME is
never written: its config files are only checked for absence of our backups.
"""

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tools import mcp_config as mc

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
REAL_HOME = Path.home().absolute()  # captured before any test changes HOME

CODEX_BEFORE = """# my settings
model = "some-model"
approval_policy = "on-request"

[mcp_servers.other]
command = "/opt/other/bin/server"
args = ["--flag", "x y"]
env = { TOKEN_NAME = "kept-as-is" }

# profile comment stays
[profiles.fast]
model = "other-model"
"""

CLAUDE_BEFORE = {
    "numStartups": 7,
    "projects": {"/some/project": {"allowedTools": []}},
    "mcpServers": {"other": {"type": "stdio", "command": "other", "args": []}},
}


def real_home_backups():
    """Our backup or temp files in the real HOME's client config locations (read-only)."""
    found = []
    folders = (
        REAL_HOME / ".codex",
        REAL_HOME,
        REAL_HOME / ".gemini" / "config",
        REAL_HOME / ".config" / "Claude",
        REAL_HOME / "Library" / "Application Support" / "Claude",
    )
    for folder in folders:
        if folder.is_dir():
            found += [
                p.name
                for p in folder.iterdir()
                if mc.BACKUP in p.name or ".lexscope-" in p.name
            ]
    return found


class TempHome(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.tmp / "dom użytkownika"
        self.home.mkdir()
        self.appdata = self.tmp / "AppData" / "Roaming"
        self.localappdata = self.tmp / "AppData" / "Local"
        env = {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "APPDATA": str(self.appdata),
            "LOCALAPPDATA": str(self.localappdata),
        }
        self.enterContext(mock.patch.dict(os.environ, env))
        os.environ.pop("CODEX_HOME", None)
        self.assertNotEqual(Path.home().absolute(), REAL_HOME)
        self.backups_before = real_home_backups()
        self.entry = mc.server_entry(
            "/opt/py thon/bin/python", None, self.tmp / "baza ż.sqlite"
        )

    def tearDown(self):
        self.assertEqual(real_home_backups(), self.backups_before)

    def cli(self, *argv):
        env = {k: v for k, v in os.environ.items() if not k.startswith("LEXSCOPE_")}
        env.pop("CODEX_HOME", None)
        env.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            APPDATA=str(self.appdata),
            LOCALAPPDATA=str(self.localappdata),
        )
        return subprocess.run(
            [sys.executable, CLI, *argv],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
            env=env,
        )

    def files(self, folder):
        return sorted(p.name for p in Path(folder).iterdir())


class DefaultPaths(TempHome):
    def test_paths_follow_home_and_codex_home(self):
        self.assertEqual(mc.default_path("codex"), self.home / ".codex" / "config.toml")
        self.assertEqual(mc.default_path("claude"), self.home / ".claude.json")
        self.assertIsNone(mc.default_path("generic"))
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.tmp / "cx")}):
            self.assertEqual(mc.default_path("codex"), self.tmp / "cx" / "config.toml")
        for client in ("codex", "claude"):
            p = mc.default_path(client)
            self.assertFalse(p.absolute().is_relative_to(REAL_HOME / ".codex"))
            self.assertNotEqual(p.absolute(), REAL_HOME / ".claude.json")

    def test_desktop_clients_follow_appdata_and_home(self):
        name = "claude_desktop_config.json"
        self.assertEqual(
            mc.default_path("antigravity"),
            self.home / ".gemini" / "config" / "mcp_config.json",
        )
        win = mc.default_path("claude-desktop", system="win32")
        self.assertEqual(win, self.appdata / "Claude" / name)
        mac = mc.default_path("claude-desktop", system="darwin")
        self.assertEqual(
            mac, self.home / "Library" / "Application Support" / "Claude" / name
        )
        self.assertIsNone(mc.default_path("claude-desktop", system="linux"))
        # Microsoft Store build: used only when its folder exists and the usual one not
        store = self.localappdata.joinpath(*mc.CLAUDE_MSIX)
        store.mkdir(parents=True)
        self.assertEqual(
            mc.default_path("claude-desktop", system="win32"), store / name
        )
        (self.appdata / "Claude").mkdir(parents=True)
        self.assertEqual(mc.default_path("claude-desktop", system="win32"), win)
        (store / name).write_text("{}", encoding="utf-8")
        self.assertEqual(
            mc.default_path("claude-desktop", system="win32"), store / name
        )
        no_appdata = {"USERPROFILE": str(self.home)}
        self.assertEqual(
            mc.default_path("claude-desktop", no_appdata, "win32"),
            self.home / "AppData" / "Roaming" / "Claude" / name,
        )
        for system in ("win32", "darwin", "linux"):
            for client in mc.CLIENTS:
                p = mc.default_path(client, system=system)
                if p is not None:
                    self.assertFalse(p.absolute().is_relative_to(REAL_HOME), p)

    def test_entry_has_no_env_and_quotes_safely(self):
        self.assertEqual(set(self.entry), {"command", "args"})
        odd = {"command": 'C:\\Program Files\\py "x"\\python.exe', "args": ["a\x7fb"]}
        text = mc.snippet("codex", odd)
        self.assertEqual(tomllib.loads(text)["mcp_servers"]["lexscope"], odd)
        data = json.loads(mc.snippet("claude", odd))
        self.assertEqual(data["mcpServers"]["lexscope"], odd)


class CodexToml(TempHome):
    def setUp(self):
        super().setUp()
        self.path = self.home / ".codex" / "config.toml"
        self.path.parent.mkdir()
        self.path.write_text(CODEX_BEFORE, encoding="utf-8")
        os.chmod(self.path, 0o640)

    def test_merge_keeps_other_entries_backup_and_is_idempotent(self):
        before = tomllib.loads(CODEX_BEFORE)
        r = mc.write("codex", self.entry, self.path)
        self.assertEqual(r["status"], "written")
        after = tomllib.loads(self.path.read_text(encoding="utf-8"))
        servers = after.pop("mcp_servers")
        self.assertEqual(servers.pop("lexscope"), self.entry)
        self.assertEqual(servers, before["mcp_servers"])
        before.pop("mcp_servers")
        self.assertEqual(after, before)
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(CODEX_BEFORE))  # appended, nothing rewritten
        self.assertEqual(Path(r["backup"]).read_text(encoding="utf-8"), CODEX_BEFORE)
        self.assertEqual(Path(r["backup"]).parent, self.path.parent)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        listing = self.files(self.path.parent)
        again = mc.write("codex", self.entry, self.path)
        self.assertEqual(again["status"], "unchanged")
        self.assertIsNone(again["backup"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), text)
        self.assertEqual(self.files(self.path.parent), listing)  # no new backup

    def test_update_replaces_only_our_table_and_keeps_its_extra_keys(self):
        old = CODEX_BEFORE.replace(
            "# profile comment stays",
            '[mcp_servers.lexscope]\ncommand = "/old/python"\n'
            'args = ["/old/lexscope.py", "mcp"]\nstartup_timeout_sec = 30\n\n'
            "# profile comment stays",
        )
        self.path.write_text(old, encoding="utf-8")
        r = mc.write("codex", self.entry, self.path, stamp="T1")
        self.assertEqual(r["status"], "written")
        self.assertEqual(r["kept_keys"], ["startup_timeout_sec"])
        text = self.path.read_text(encoding="utf-8")
        doc = tomllib.loads(text)
        self.assertEqual(
            doc["mcp_servers"]["lexscope"], {**self.entry, "startup_timeout_sec": 30}
        )
        self.assertEqual(doc["profiles"], {"fast": {"model": "other-model"}})
        self.assertIn("# profile comment stays", text)
        self.assertNotIn("/old/python", text)
        self.assertTrue(r["backup"].endswith(mc.BACKUP + "T1"))

    def test_update_accepts_crlf(self):
        # Windows editors (and some tools) save config.toml with CRLF line endings.
        crlf = (
            'model = "m"\r\n'
            "\r\n"
            "[mcp_servers.lexscope]\r\n"
            'command = "/old/python"\r\n'
            "args = []\r\n"
            "\r\n"
            "[profiles.fast]\r\n"
            'model = "other-model"\r\n'
        )
        self.path.write_bytes(crlf.encode("utf-8"))
        r = mc.write("codex", self.entry, self.path, stamp="T1")
        self.assertEqual(r["status"], "written")
        doc = tomllib.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(doc["mcp_servers"]["lexscope"], self.entry)
        self.assertEqual(doc["profiles"], {"fast": {"model": "other-model"}})
        self.assertEqual(doc["model"], "m")

    def assert_refused(self, content, code):
        self.path.write_text(content, encoding="utf-8")
        listing = self.files(self.path.parent)
        with self.assertRaises(mc.ConfigRefused) as cm:
            mc.write("codex", self.entry, self.path)
        self.assertEqual(cm.exception.code, code)
        self.assertEqual(self.path.read_text(encoding="utf-8"), content)
        self.assertEqual(self.files(self.path.parent), listing)  # no backup, no tmp
        self.assertEqual(mc.preview("codex", self.entry, self.path)["state"], "refused")

    def test_refuses_unparsable_and_unusual_layouts(self):
        self.assert_refused(CODEX_BEFORE + "\n[broken\n", "unparsable")
        self.assert_refused(
            'mcp_servers = { lexscope = { command = "x", args = [] } }\n',
            "unsupported_layout",
        )
        self.assert_refused(
            '[mcp_servers.lexscope]\ncommand = "x"\nargs = []\n\n'
            '[mcp_servers.lexscope.env]\nA = "b"\n',
            "unsupported_layout",
        )
        self.assert_refused('mcp_servers = "text"\n', "unexpected_shape")
        self.path.write_bytes(b"model = '\xff'\n")
        with self.assertRaises(mc.ConfigRefused):
            mc.write("codex", self.entry, self.path)

    def test_new_file_and_symlinked_config(self):
        fresh = self.tmp / "nowy" / "config.toml"
        r = mc.write("codex", self.entry, fresh)
        self.assertTrue(r["created"])
        self.assertIsNone(r["backup"])
        self.assertEqual(fresh.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            tomllib.loads(fresh.read_text(encoding="utf-8")),
            {"mcp_servers": {"lexscope": self.entry}},
        )
        real = self.tmp / "dotfiles" / "config.toml"
        real.parent.mkdir()
        real.write_text(CODEX_BEFORE, encoding="utf-8")
        link = self.tmp / "link.toml"
        link.symlink_to(real)
        r = mc.write("codex", self.entry, link)
        self.assertTrue(link.is_symlink())  # the link stays a link
        self.assertEqual(Path(r["written_path"]), real.resolve())
        self.assertIn("lexscope", tomllib.loads(link.read_text())["mcp_servers"])

    def test_changed_meanwhile_keeps_theirs(self):
        with self.assertRaises(mc.ConfigRefused) as cm:
            mc._atomic_write(self.path, b"x = 1\n", 0o600, b"something else")
        self.assertEqual(cm.exception.code, "changed_meanwhile")
        self.assertEqual(self.path.read_text(encoding="utf-8"), CODEX_BEFORE)
        self.assertEqual(self.files(self.path.parent), ["config.toml"])


class ClaudeJson(TempHome):
    def test_merge_keeps_other_keys_and_refuses_bad_json(self):
        path = self.home / ".claude.json"
        path.write_text(json.dumps(CLAUDE_BEFORE), encoding="utf-8")
        r = mc.write("claude", self.entry, path)
        self.assertEqual(r["status"], "written")
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(doc["mcpServers"].pop("lexscope"), self.entry)
        self.assertEqual(doc, CLAUDE_BEFORE)
        self.assertEqual(json.loads(Path(r["backup"]).read_text()), CLAUDE_BEFORE)
        self.assertEqual(mc.write("claude", self.entry, path)["status"], "unchanged")
        for bad, code in (
            ('{"a": 1, // comment\n}', "unparsable"),
            ("[1, 2]", "unexpected_shape"),
            ('{"mcpServers": []}', "unexpected_shape"),
        ):
            path.write_text(bad, encoding="utf-8")
            with self.assertRaises(mc.ConfigRefused) as cm:
                mc.write("generic", self.entry, path)
            self.assertEqual(cm.exception.code, code)
            self.assertEqual(path.read_text(encoding="utf-8"), bad)


ANTIGRAVITY_BEFORE = {
    "mcpServers": {
        "github": {"command": "npx", "args": ["-y", "server"], "disabled": True},
        "other": {"command": "other", "args": [], "timeoutSeconds": 60},
    }
}
WINDOWS_ENTRY = {
    "command": r"C:\Dane Jana\lexscope\.venv\Scripts\python.exe",
    "args": [
        r"C:\Dane Jana\lexscope\lexscope.py",
        "--release",
        r"C:\Dane Jana\lexscope\data\releases\pkg-1",
        "mcp",
    ],
}


class DesktopJson(TempHome):
    """Claude Desktop and Antigravity: the same mcpServers JSON, other files."""

    def test_merge_keeps_other_servers_and_is_idempotent(self):
        for client, before in (
            ("antigravity", ANTIGRAVITY_BEFORE),
            ("claude-desktop", CLAUDE_BEFORE),
        ):
            with self.subTest(client=client):
                path = self.tmp / client / "config.json"
                path.parent.mkdir()
                path.write_text(json.dumps(before), encoding="utf-8")
                r = mc.write(client, WINDOWS_ENTRY, path)
                self.assertEqual(r["status"], "written")
                text = path.read_text(encoding="utf-8")
                # backslashes are escaped, the file parses back to the same paths
                self.assertIn(r"C:\\Dane Jana\\lexscope", text)
                doc = json.loads(text)
                self.assertEqual(doc["mcpServers"].pop("lexscope"), WINDOWS_ENTRY)
                self.assertEqual(doc, before)
                self.assertEqual(json.loads(Path(r["backup"]).read_text()), before)
                again = mc.write(client, WINDOWS_ENTRY, path)
                self.assertEqual(again["status"], "unchanged")
                self.assertIsNone(again["backup"])
                self.assertEqual(len(self.files(path.parent)), 2)  # file + 1 backup

    def test_empty_file_and_invalid_file(self):
        path = self.tmp / "mcp_config.json"
        path.write_text("", encoding="utf-8")  # Antigravity may leave an empty file
        self.assertEqual(mc.write("antigravity", self.entry, path)["status"], "written")
        doc = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(doc, {"mcpServers": {"lexscope": self.entry}})
        bad = '{"mcpServers": {"x": {"command": "y",}}}'
        path.write_text(bad, encoding="utf-8")
        before = self.files(self.tmp)
        with self.assertRaises(mc.ConfigRefused) as cm:
            mc.write("claude-desktop", self.entry, path)
        self.assertEqual(cm.exception.code, "unparsable")
        self.assertEqual(path.read_text(encoding="utf-8"), bad)
        self.assertEqual(self.files(self.tmp), before)

    def test_snippet_is_mcp_servers_json(self):
        for client in ("claude-desktop", "antigravity"):
            doc = json.loads(mc.snippet(client, WINDOWS_ENTRY))
            self.assertEqual(doc, {"mcpServers": {"lexscope": WINDOWS_ENTRY}})


class Cli(TempHome):
    def test_preview_writes_nothing_and_generic_needs_a_path(self):
        db = self.tmp / "law.sqlite"
        p = self.cli("--db", str(db), "mcp-config", "codex", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)
        self.assertEqual(r["command"], "mcp-config")
        m = r["mcp"]
        self.assertFalse(m["writes_config"])
        self.assertEqual(m["state"], "missing_file")
        self.assertEqual(m["config_path"], str(self.home / ".codex" / "config.toml"))
        self.assertIn("[mcp_servers.lexscope]", m["snippet"])
        self.assertEqual(m["server"]["args"][-3:], ["--db", str(db), "mcp"])
        self.assertTrue(r["warnings"])  # the sample is not indexed yet
        self.assertEqual(list(self.home.iterdir()), [])
        p = self.cli("--db", str(db), "mcp-config", "generic", "--write", "--json")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stdout)["error"]["parameter"], "--config")
        p = self.cli("mcp-config", "claude", "--name", "bad name", "--json")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_write_path_for_desktop_clients(self):
        db = self.tmp / "law.sqlite"
        cfg = self.home / ".gemini" / "config" / "mcp_config.json"
        p = self.cli("--db", str(db), "mcp-config", "antigravity", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)
        self.assertEqual(r["mcp"]["config_path"], str(cfg))
        self.assertEqual(r["mcp"]["state"], "missing_file")
        self.assertNotIn("write", r)
        self.assertEqual(list(self.home.iterdir()), [])
        own = self.tmp / "inny katalog" / "claude_desktop_config.json"
        own.parent.mkdir()
        own.write_text(json.dumps(CLAUDE_BEFORE), encoding="utf-8")
        argv = ("--db", str(db), "mcp-config", "claude-desktop", "--write", str(own))
        p = self.cli(*argv, "--json")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        r = json.loads(p.stdout)
        self.assertEqual(r["write"]["status"], "written")
        self.assertEqual(Path(r["write"]["written_path"]), own)
        doc = json.loads(own.read_text(encoding="utf-8"))
        self.assertEqual(
            doc["mcpServers"]["other"], CLAUDE_BEFORE["mcpServers"]["other"]
        )
        self.assertEqual(json.loads(self.cli(*argv, "--json").stdout)["write"]["status"], "unchanged")  # fmt: skip
        p = self.cli(*argv, "--config", str(cfg), "--json")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stdout)["error"]["parameter"], "--write")
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertFalse(self.appdata.exists())

    def test_refused_config_is_exit_3_and_untouched(self):
        cfg = self.home / ".codex" / "config.toml"
        cfg.parent.mkdir()
        cfg.write_text("[broken\n", encoding="utf-8")
        p = self.cli("mcp-config", "codex", "--write", "--json")
        self.assertEqual(p.returncode, 3, p.stdout)
        self.assertEqual(json.loads(p.stdout)["write"]["code"], "unparsable")
        self.assertEqual(cfg.read_text(encoding="utf-8"), "[broken\n")
        self.assertEqual(self.files(cfg.parent), ["config.toml"])


QUESTION = "dobrem wspolnym wszystkich obywateli"  # Art. 1 of the Constitution


class Acceptance(TempHome, unittest.IsolatedAsyncioTestCase):
    """N07 acceptance on the bundled sample in a temporary profile."""

    def setUp(self):
        super().setUp()
        self.db = self.tmp / "próbka" / "law.sqlite"
        p = self.cli("--db", str(self.db), "index")
        self.assertEqual(p.returncode, 0, p.stderr)

    async def ask(self, entry):
        """One client session started exactly as the config says."""
        params = StdioServerParameters(
            command=entry["command"], args=entry["args"], env=self.server_env()
        )
        async with contextlib.AsyncExitStack() as stack:
            log = stack.enter_context(open(os.devnull, "w"))  # noqa: ASYNC230, SIM115
            r, w = await stack.enter_async_context(stdio_client(params, log))
            s = await stack.enter_async_context(ClientSession(r, w))
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}
            self.assertEqual(names, {"search_law", "get_article"})
            for t in (await s.list_tools()).tools:
                self.assertTrue(t.annotations.readOnlyHint, t.name)
            found = await s.call_tool("search_law", {"query": QUESTION})
            self.assertFalse(found.isError, found.content)
            hit = found.structuredContent["results"][0]
            self.assertEqual(hit["label"], "Art. 1")
            got = await s.call_tool("get_article", {"id": hit["id"]})
            self.assertFalse(got.isError, got.content)
            return got.structuredContent

    def server_env(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("LEXSCOPE_")}
        env.update(HOME=str(self.home))
        return env

    def check_article(self, article):
        self.assertIn("Rzeczpospolita Polska jest dobrem wspólnym", article["body"])
        self.assertEqual(article["eli"], "DU/1997/483")
        self.assertEqual(article["url"], "https://eli.gov.pl/eli/DU/1997/483/ogl")
        self.assertTrue(article["revision"].startswith("lexifina/poland-law@"))

    async def test_codex_config_session_and_reconnect(self):
        cfg = self.home / ".codex" / "config.toml"
        cfg.parent.mkdir()
        cfg.write_text(CODEX_BEFORE, encoding="utf-8")
        p = await asyncio.to_thread(
            self.cli, "--db", str(self.db), "mcp-config", "codex", "--write", "--json"
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        r = json.loads(p.stdout)
        self.assertEqual(r["write"]["status"], "written")
        self.assertEqual(Path(r["write"]["written_path"]), cfg)
        self.assertTrue(Path(r["write"]["written_path"]).is_relative_to(self.tmp))
        doc = tomllib.loads(cfg.read_text(encoding="utf-8"))
        before = tomllib.loads(CODEX_BEFORE)
        entry = doc["mcp_servers"].pop("lexscope")
        self.assertEqual(doc, before)  # other entries intact
        self.assertEqual(entry["command"], sys.executable)
        first = await self.ask(entry)
        self.check_article(first)
        second = await self.ask(entry)  # disconnected; a new session works
        self.assertEqual(second, first)
        p = await asyncio.to_thread(
            self.cli, "--db", str(self.db), "mcp-config", "codex", "--write", "--json"
        )
        self.assertEqual(json.loads(p.stdout)["write"]["status"], "unchanged")

    async def test_claude_json_config_and_check(self):
        cfg = self.home / ".claude.json"
        cfg.write_text(json.dumps(CLAUDE_BEFORE), encoding="utf-8")
        p = await asyncio.to_thread(
            self.cli,
            "--db",
            str(self.db),
            "mcp-config",
            "claude",
            "--write",
            "--check",
            "--json",
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        r = json.loads(p.stdout)
        self.assertEqual(r["check"], {"ok": True, "tools": ["get_article", "search_law"], "count": 2})  # fmt: skip
        doc = json.loads(cfg.read_text(encoding="utf-8"))
        entry = doc["mcpServers"].pop("lexscope")
        self.assertEqual(doc, CLAUDE_BEFORE)
        self.check_article(await self.ask(entry))


if __name__ == "__main__":
    unittest.main()
