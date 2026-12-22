"""Local MCP client configuration (N07, INSTALL.md, agents/install.md).

lexscope.py [--release R | --db D] mcp-config CLIENT [--config PATH] [--name NAME]
    [--write [PATH]] [--check] [--json]
CLIENT: codex, claude, claude-desktop, antigravity, generic

Preview by default: the exact entry and the file it belongs in; nothing is written.
--write (optionally with the config path, same as --config) merges one stdio server entry
into an existing client config:

- codex: TOML, $CODEX_HOME/config.toml or ~/.codex/config.toml, table
  [mcp_servers.<name>] with command and args;
- claude: JSON, ~/.claude.json (Claude Code user scope), {"mcpServers": {name: {...}}};
- claude-desktop: JSON of the same shape, claude_desktop_config.json in the Claude folder
  of %APPDATA% (Windows; the Microsoft Store build keeps it under %LOCALAPPDATA%/Packages)
  or ~/Library/Application Support/Claude (macOS); no default on Linux;
- antigravity: JSON of the same shape, ~/.gemini/config/mcp_config.json;
- generic: JSON of the same shape, only with an explicit path.

Safety: unrelated keys and other servers stay as they are (checked by parsing the result
and comparing it with the original plus this one entry), an existing entry keeps its own
extra keys (env, timeouts), the original is copied next to it before the change, the new
file replaces the old one atomically, a second run changes nothing, an unparsable config
or one changed meanwhile is refused and left untouched. The entry has no env and no
secrets. ~ is resolved from HOME (USERPROFILE without HOME) and %APPDATA% from APPDATA,
so tests use a temporary HOME and APPDATA. Synchronisation and installation stay in the
CLI; the server's tools only read.
"""

import contextlib
import copy
import json
import math
import os
import re
import shutil
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from tools import winfs

ROOT = Path(__file__).resolve().parent.parent
CLIENTS = ("codex", "claude", "claude-desktop", "antigravity", "generic")
NAME = "lexscope"
NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
BACKUP = ".lexscope-backup-"
FORMATS = {
    "codex": "toml",
    "claude": "json",
    "claude-desktop": "json",
    "antigravity": "json",
    "generic": "json",
}
LOCATIONS = {
    "codex": "$CODEX_HOME/config.toml, domyślnie ~/.codex/config.toml",
    "claude": "~/.claude.json (Claude Code, zakres użytkownika)",
    "claude-desktop": "Windows: %APPDATA%\\Claude\\claude_desktop_config.json (wersja ze "
    "Sklepu Microsoft: %LOCALAPPDATA%\\Packages\\Claude_…\\LocalCache\\Roaming\\Claude), "
    "macOS: ~/Library/Application Support/Claude/claude_desktop_config.json; Linux: "
    "brak oficjalnej aplikacji, podaj plik",
    "antigravity": "~/.gemini/config/mcp_config.json "
    "(Windows: %USERPROFILE%\\.gemini\\config\\mcp_config.json)",
    "generic": "plik konfiguracji MCP klienta (stdio), tylko przez --config",
}
# Claude Desktop from the Microsoft Store (MSIX) keeps its roaming data in the package
CLAUDE_MSIX = ("Packages", "Claude_pzs8sxrjxfjjc", "LocalCache", "Roaming", "Claude")


class ConfigRefused(Exception):
    """The config cannot be merged safely; the file was left as it was."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


# The entry ---------------------------------------------------------------------------


def server_entry(
    python=None, release=None, db=None, model=None, embeddings=None, target=None
):
    """The stdio server as a client starts it: this interpreter, lexscope.py, mcp.

    target (B06): the data directory of lexscope setup; the server reads its active
    release at every start, so the entry survives an update. release: a fixed folder
    (development, tests); db: the bundled sample."""
    args = [str(ROOT / "lexscope.py")]
    if target:
        args += ["--target", str(Path(target).expanduser().absolute())]
    elif release:
        args += ["--release", str(Path(release).absolute())]
    elif db:
        args += ["--db", str(Path(db).absolute())]
    if model:
        args += ["--model", str(Path(model).absolute())]
    if embeddings:
        args += ["--embeddings", embeddings]
    args.append("mcp")
    # sys.executable, not resolved: a venv interpreter is a link to the base Python
    return {"command": str(python or sys.executable), "args": args}


def is_lexscope(entry):
    """A stdio entry that starts some LexScope's lexscope.py mcp (any name, any path)."""
    if not isinstance(entry, dict):
        return False
    args = entry.get("args")
    if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
        return False
    script = any(re.search(r"(^|[\\/])lexscope\.py$", x) for x in args)
    return script and "mcp" in args


def describe_entry(entry):
    """What an existing LexScope entry points at, and whether it still starts."""
    args = entry.get("args", [])
    out = {"command": entry.get("command"), "args": args}
    for flag, key in (("--target", "target"), ("--release", "release"), ("--db", "db")):
        if flag in args and args.index(flag) + 1 < len(args):
            out[key] = args[args.index(flag) + 1]
    script = next((x for x in args if re.search(r"(^|[\\/])lexscope\.py$", x)), None)
    out["code"] = str(Path(script).parent) if script else None
    problems = []
    cmd = entry.get("command")
    if cmd and (os.sep in cmd or "/" in cmd) and not Path(cmd).exists():
        problems.append("interpreter_missing")
    if script and not Path(script).is_file():
        problems.append("code_missing")
    if "release" in out:
        problems.append("fixed_release")  # beta.1 entries: break after an update
        if not (Path(out["release"]) / "acts.sqlite").is_file():
            problems.append("release_missing")
    if "target" in out and not (Path(out["target"]) / "releases" / "ACTIVE").is_file():
        problems.append("target_not_installed")
    out["problems"] = problems
    out["ok"] = not [x for x in problems if x != "fixed_release"]
    return out


def home(environ=None):
    environ = os.environ if environ is None else environ
    h = environ.get("HOME") or environ.get("USERPROFILE")
    return Path(h) if h else Path.home()


def default_path(client, environ=None, system=None):
    """Default config file of a client from HOME, CODEX_HOME, APPDATA or LOCALAPPDATA;
    None for generic and for Claude Desktop on Linux (no official build there)."""
    environ = os.environ if environ is None else environ
    system = system or sys.platform
    if client == "codex":
        base = environ.get("CODEX_HOME")
        return (Path(base) if base else home(environ) / ".codex") / "config.toml"
    if client == "claude":
        return home(environ) / ".claude.json"
    if client == "antigravity":
        return home(environ) / ".gemini" / "config" / "mcp_config.json"
    if client == "claude-desktop":
        name = "claude_desktop_config.json"
        if system == "darwin":
            return home(environ) / "Library" / "Application Support" / "Claude" / name
        if not system.startswith("win"):
            return None
        appdata = environ.get("APPDATA")
        roaming = Path(appdata) if appdata else home(environ) / "AppData" / "Roaming"
        folders = [roaming / "Claude"]
        if local := environ.get("LOCALAPPDATA"):
            folders.append(Path(local).joinpath(*CLAUDE_MSIX))
        for test in (lambda d: (d / name).is_file(), Path.is_dir):
            for folder in folders:
                if test(folder):
                    return folder / name
        return folders[0] / name
    return None


def snippet(client, entry, name=NAME):
    """The exact text a client config gets for this server."""
    if FORMATS[client] == "toml":
        return f"[mcp_servers.{name}]\n" + "".join(
            f"{_toml_key(k)} = {_toml_value(v)}\n" for k, v in entry.items()
        )
    return json.dumps({"mcpServers": {name: entry}}, ensure_ascii=False, indent=2)


# TOML: a minimal writer for one table; the result is always re-read with tomllib ----------

_BARE = re.compile(r"[A-Za-z0-9_-]+")
_ESC = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n"}
_ESC |= {"\f": "\\f", "\r": "\\r"}


def _toml_str(s):
    out = []
    for c in s:
        if c in _ESC:
            out.append(_ESC[c])
        elif ord(c) < 0x20 or ord(c) == 0x7F:
            out.append(f"\\u{ord(c):04x}")
        else:
            out.append(c)
    return '"' + "".join(out) + '"'


def _toml_key(k):
    return k if _BARE.fullmatch(k) else _toml_str(k)


def _toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return _toml_str(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float) and math.isfinite(v):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        inner = ", ".join(f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items())
        return "{ " + inner + " }" if inner else "{}"
    raise ConfigRefused(
        "unsupported_value",
        "Istniejący wpis zawiera wartość, której nie da się bezpiecznie przepisać "
        f"({type(v).__name__}). Zmień wpis ręcznie według podglądu.",
    )


def _header(name):
    n = re.escape(name)
    return re.compile(
        rf"^[ \t]*\[[ \t]*mcp_servers[ \t]*\.[ \t]*(?:{n}|\"{n}\"|'{n}')[ \t]*\]"
        r"[ \t]*(?:#.*)?\r?$",
        re.MULTILINE,
    )


_ANY_HEADER = re.compile(r"^[ \t]*\[", re.MULTILINE)
_TRAILER = re.compile(r"^[ \t]*(?:#.*)?$")


def _merge_toml(text, entry, name):
    """New TOML text with [mcp_servers.<name>] set to entry; other keys untouched."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigRefused("unparsable", f"Plik nie jest poprawnym TOML: {e}") from e
    servers = doc.get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ConfigRefused("unexpected_shape", "Klucz mcp_servers nie jest tabelą.")
    old = servers.get(name)
    if old is not None and not isinstance(old, dict):
        raise ConfigRefused("unexpected_shape", f"mcp_servers.{name} nie jest tabelą.")
    new = {**(old or {}), **entry}
    if old == new:
        return None, sorted(set(old) - set(entry))
    block = f"[mcp_servers.{name}]\n" + "".join(
        f"{_toml_key(k)} = {_toml_value(v)}\n" for k, v in new.items()
    )
    if old is None:
        sep = "" if not text.strip() else "\n" if text.endswith("\n") else "\n\n"
        result = (text if text.strip() else "") + sep + block
    else:
        found = list(_header(name).finditer(text))
        if len(found) != 1:
            raise ConfigRefused(
                "unsupported_layout",
                f"Wpis mcp_servers.{name} nie jest zapisany jako osobna tabela "
                f"[mcp_servers.{name}]. Zmień go ręcznie według podglądu.",
            )
        start = found[0].start()
        nxt = _ANY_HEADER.search(text, found[0].end())
        end = nxt.start() if nxt else len(text)
        lines = text[start:end].splitlines(keepends=True)
        while len(lines) > 1 and _TRAILER.fullmatch(lines[-1].rstrip("\r\n")):
            lines.pop()  # blank lines and comments before the next table stay there
        tail = text[start + len("".join(lines)) :]
        result = text[:start] + block + tail
    expected = copy.deepcopy(doc)
    expected.setdefault("mcp_servers", {})[name] = new
    try:
        ok = tomllib.loads(result) == expected
    except tomllib.TOMLDecodeError:
        ok = False
    if not ok:
        raise ConfigRefused(
            "unsupported_layout",
            "Bezpieczne scalenie się nie udało (wynik różniłby się od oryginału poza "
            f"wpisem {name}). Plik pozostał bez zmian. Dodaj wpis ręcznie według podglądu.",
        )
    return result, sorted(set(new) - set(entry))


def _merge_json(text, entry, name):
    try:
        doc = json.loads(text) if text.strip() else {}
    except ValueError as e:
        raise ConfigRefused("unparsable", f"Plik nie jest poprawnym JSON: {e}") from e
    if not isinstance(doc, dict):
        raise ConfigRefused("unexpected_shape", "Plik JSON nie jest obiektem.")
    servers = doc.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ConfigRefused("unexpected_shape", "Klucz mcpServers nie jest obiektem.")
    old = servers.get(name)
    if old is not None and not isinstance(old, dict):
        raise ConfigRefused("unexpected_shape", f"mcpServers.{name} nie jest obiektem.")
    new = {**(old or {}), **entry}
    if old == new:
        return None, sorted(set(old) - set(entry))
    expected = copy.deepcopy(doc)
    expected.setdefault("mcpServers", {})[name] = new
    try:
        result = json.dumps(expected, ensure_ascii=False, indent=2, allow_nan=False)
    except ValueError as e:
        raise ConfigRefused(
            "unparsable", f"Plik zawiera wartości spoza JSON: {e}"
        ) from e
    if json.loads(result) != expected:
        raise ConfigRefused("unsupported_layout", "Nie da się wiernie zapisać pliku.")
    return result + "\n", sorted(set(new) - set(entry))


# Existing entries, the name, removal (B06) ------------------------------------------------


def servers_in(client, text):
    """The server table of a config text ({} for an empty file). Raises ConfigRefused."""
    if not text.strip():
        return {}
    if FORMATS[client] == "toml":
        try:
            doc = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ConfigRefused(
                "unparsable", f"Plik nie jest poprawnym TOML: {e}"
            ) from e
        servers = doc.get("mcp_servers", {})
    else:
        try:
            doc = json.loads(text)
        except ValueError as e:
            raise ConfigRefused(
                "unparsable", f"Plik nie jest poprawnym JSON: {e}"
            ) from e
        servers = doc.get("mcpServers", {}) if isinstance(doc, dict) else None
    if not isinstance(servers, dict):
        raise ConfigRefused(
            "unexpected_shape", "Lista serwerów MCP ma nieznany kształt."
        )
    return servers


def lexscope_entries(client, text):
    """{name: entry} of every LexScope server in a config text."""
    return {n: e for n, e in servers_in(client, text).items() if is_lexscope(e)}


def choose_name(client, text, name=NAME, explicit=False):
    """The entry name to write: never a second LexScope entry next to an existing one
    under another name, never over a different server that happens to use the name.
    Returns (name, note or None, other LexScope entry names)."""
    servers = servers_in(client, text)
    found = [n for n, e in servers.items() if is_lexscope(e)]
    if name in servers and not is_lexscope(servers[name]):
        raise ConfigRefused(
            "name_taken",
            f"W pliku jest już inny serwer o nazwie {name}. Nic nie zmieniono. "
            "Podaj inną nazwę przez --name.",
        )
    if name in servers or explicit or len(found) != 1:
        return name, None, [n for n in found if n != name]
    return (
        found[0],
        f"Zaktualizowano istniejący wpis LexScope {found[0]} zamiast dodawać drugi.",
        [],
    )


def _remove_toml(text, name):
    doc = tomllib.loads(text)
    found = list(_header(name).finditer(text))
    if len(found) != 1:
        raise ConfigRefused(
            "unsupported_layout",
            f"Wpis mcp_servers.{name} nie jest osobną tabelą. Usuń go ręcznie.",
        )
    start = found[0].start()
    nxt = _ANY_HEADER.search(text, found[0].end())
    end = nxt.start() if nxt else len(text)
    lines = text[start:end].splitlines(keepends=True)
    while len(lines) > 1 and _TRAILER.fullmatch(lines[-1].rstrip("\r\n")):
        lines.pop()
    result = text[:start] + text[start + len("".join(lines)) :]
    expected = copy.deepcopy(doc)
    del expected["mcp_servers"][name]
    if not expected["mcp_servers"]:
        del expected["mcp_servers"]
    try:
        got = tomllib.loads(result)
    except tomllib.TOMLDecodeError:
        got = None
    if got is not None and "mcp_servers" in got and not got["mcp_servers"]:
        del got["mcp_servers"]
    if got != expected:
        raise ConfigRefused(
            "unsupported_layout",
            f"Bezpieczne usunięcie wpisu {name} się nie udało. Plik pozostał bez zmian.",
        )
    return result


def _remove_json(text, name):
    doc = json.loads(text)
    del doc["mcpServers"][name]
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def remove(client, path, name, stamp=None):
    """Delete one server entry; a backup of the file stays next to it."""
    target = _target(path)
    original, text = _read(target)
    if original is None or name not in servers_in(client, text):
        return {"client": client, "name": name, "status": "absent",
                "config_path": str(path), "backup": None}  # fmt: skip
    if FORMATS[client] == "toml":
        new = _remove_toml(text, name)
    else:
        new = _remove_json(text, name)
    backup = _backup_path(target, stamp)
    shutil.copy2(target, backup)
    _atomic_write(target, new.encode("utf-8"), target.stat().st_mode & 0o777, original)
    return {"client": client, "name": name, "status": "removed",
            "config_path": str(path), "backup": str(backup)}  # fmt: skip


DETECTED_CLIENTS = ("codex", "claude-desktop", "antigravity", "claude")


def signals(client, environ=None, system=None):
    """Hints that a client is installed for this user (folders, commands on PATH)."""
    environ = os.environ if environ is None else environ
    h = home(environ)
    found = []
    path = default_path(client, environ, system)
    if path is not None and path.is_file():
        found.append(f"config:{path}")
    folders = {
        "codex": [Path(environ["CODEX_HOME"])] if environ.get("CODEX_HOME") else [h / ".codex"],
        "claude": [h / ".claude"],
        "antigravity": [h / ".gemini"],
        "claude-desktop": [path.parent] if path is not None else [],
    }[client]  # fmt: skip
    found += [f"folder:{f}" for f in folders if f.is_dir()]
    command = {"codex": "codex", "claude": "claude", "antigravity": "antigravity"}
    if client in command and shutil.which(command[client]):
        found.append(f"command:{shutil.which(command[client])}")
    return found


def scan(environ=None, system=None):
    """Every known client of this user: its config file and the LexScope entries in it."""
    out = []
    for client in DETECTED_CLIENTS:
        path = default_path(client, environ, system)
        rec = {
            "client": client,
            "config_path": str(path) if path else None,
            "config_location": LOCATIONS[client],
            "config_exists": bool(path and path.is_file()),
            "signals": signals(client, environ, system),
            "entries": {},
        }
        rec["detected"] = bool(rec["signals"])
        if rec["config_exists"]:
            try:
                _data, text = _read(_target(path))
                rec["entries"] = {
                    n: describe_entry(e)
                    for n, e in lexscope_entries(client, text).items()
                }
            except (ConfigRefused, OSError) as e:
                rec["error"] = {"code": getattr(e, "code", "error"), "message": str(e)}
        out.append(rec)
    return out


# Reading, preview and the write -----------------------------------------------------------


def _target(path):
    """The real file behind a link (a dotfile manager's link stays a link)."""
    path = Path(path).expanduser()
    if path.is_symlink():
        path = path.resolve()
    if path.exists() and not path.is_file():
        raise ConfigRefused("not_a_file", f"{path} nie jest zwykłym plikiem.")
    return path


def _read(path):
    if not path.exists():
        return None, ""
    data = path.read_bytes()
    try:
        return data, data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ConfigRefused("unparsable", f"Plik nie jest w UTF-8: {e}") from e


def merge(client, text, entry, name=NAME):
    """(new text or None when unchanged, preserved extra key names of the entry)."""
    if FORMATS[client] == "toml":
        return _merge_toml(text, entry, name)
    return _merge_json(text, entry, name)


def check_name(name):
    if not NAME_RE.fullmatch(name or ""):
        raise ValueError("Nazwa serwera: litery, cyfry, _ i -, najwyżej 64 znaki.")


def preview(client, entry, path=None, name=NAME):
    """What --write would do; reads the config if it exists, never writes."""
    check_name(name)
    out = {
        "client": client,
        "name": name,
        "format": FORMATS[client],
        "server": entry,
        "snippet": snippet(client, entry, name),
        "config_path": str(path) if path else None,
        "config_location": str(path) if path else LOCATIONS[client],
        "writes_config": False,
    }
    if path is None:
        out["state"] = "no_path"
        return out
    try:
        target = _target(path)
        _data, text = _read(target)
        new, kept = merge(client, text, entry, name)
    except ConfigRefused as e:
        out.update(state="refused", refused={"code": e.code, "message": str(e)})
        return out
    exists = target.exists()
    out["state"] = (
        "missing_file" if not exists else "unchanged" if new is None else "would_change"
    )
    out["kept_keys"] = kept
    return out


def write(client, entry, path, name=NAME, stamp=None):
    """Merge the entry into the config file. Raises ConfigRefused, OSError."""
    check_name(name)
    target = _target(path)
    original, text = _read(target)
    new, kept = merge(client, text, entry, name)
    result = {
        "client": client,
        "name": name,
        "config_path": str(Path(path)),
        "written_path": str(target),
        "kept_keys": kept,
        "backup": None,
        "created": original is None,
    }
    if new is None:
        return {**result, "status": "unchanged"}
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o600
    if original is not None:
        mode = target.stat().st_mode & 0o777
        backup = _backup_path(target, stamp)
        shutil.copy2(target, backup)
        result["backup"] = str(backup)
    _atomic_write(target, new.encode("utf-8"), mode, original)
    return {**result, "status": "written"}


def _backup_path(target, stamp=None):
    stamp = stamp or datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    p = target.with_name(target.name + BACKUP + stamp)
    n = 1
    while p.exists():
        p = target.with_name(f"{target.name}{BACKUP}{stamp}-{n}")
        n += 1
    return p


def _atomic_write(target, data, mode, original):
    tmp = target.with_name(f".{target.name}.lexscope-{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        now = target.read_bytes() if target.exists() else None
        if now != original:  # another program wrote it meanwhile: keep theirs
            raise ConfigRefused(
                "changed_meanwhile",
                "Plik zmienił się w trakcie zapisu. Nic nie zmieniono, spróbuj ponownie.",
            )
        winfs.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    if hasattr(os, "O_DIRECTORY"):
        with contextlib.suppress(OSError):
            d = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(d)
            finally:
                os.close(d)


# Start the server as the config says and list its tools -----------------------------------


def check_server(entry, timeout=60):
    """Start the configured stdio server once, list its tools, disconnect."""
    try:
        import anyio
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError as e:
        return {"ok": False, "error": f"Brak zależności ({e.name}): uv sync --locked"}

    params = StdioServerParameters(command=entry["command"], args=entry["args"])

    async def run(log):
        with anyio.fail_after(timeout):
            async with (
                stdio_client(params, log) as (r, w),
                ClientSession(r, w) as s,
            ):
                await s.initialize()
                tools = (await s.list_tools()).tools
                return sorted(t.name for t in tools)

    try:
        with open(os.devnull, "w", encoding="utf-8") as log:
            names = anyio.run(run, log)
    except Exception as e:  # noqa: BLE001 (reported, not raised)
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:500]}
    return {"ok": bool(names), "tools": names, "count": len(names)}


APP_NAMES = {
    "codex": "Codex",
    "claude": "Claude Code",
    "claude-desktop": "Claude Desktop",
    "antigravity": "Antigravity",
    "generic": "klient MCP",
}


def client_app_note(client, written=None):
    """B06: a working server (check) is not a tool visible in the app; only the user
    sees the app. Said plainly in every mcp-config result."""
    app = APP_NAMES.get(client, client)
    changed = bool(written and written.get("status") == "written")
    return {
        "app": app,
        "visible_verified": False,
        "restart_needed": changed,
        "note": (
            f"Wpis zapisany. {app} wczyta LexScope dopiero po ponownym uruchomieniu "
            "(zamknij aplikację całkowicie i otwórz ją ponownie, potem nowa rozmowa). "
            if changed
            else f"{app}: "
        )
        + "Z terminala można sprawdzić tylko serwer (check). Czy narzędzie jest "
        "widoczne w aplikacji, potwierdza dopiero pytanie w nowej rozmowie, np. "
        "„Użyj LexScope. Co mówi art. 1 Konstytucji?”.",
    }


# CLI ------------------------------------------------------------------------------------


def options(p):
    p.add_argument("client", choices=CLIENTS)
    p.add_argument(
        "--config",
        type=Path,
        help="client config file (default from HOME/APPDATA: codex "
        "~/.codex/config.toml, claude ~/.claude.json, claude-desktop "
        "claude_desktop_config.json, antigravity ~/.gemini/config/mcp_config.json; "
        "generic has none)",
    )
    p.add_argument(
        "--target",
        type=Path,
        help="data directory of lexscope setup: serve its active release",
    )
    p.add_argument("--name", default=NAME, help="server name in the config")
    p.add_argument(
        "--write",
        nargs="?",
        const=True,
        default=False,
        type=Path,
        metavar="PATH",
        help="merge the entry into the config file (PATH, else --config, else the "
        "client default); backup next to it. Without --write: preview only",
    )
    p.add_argument(
        "--check",
        action="store_true",
        help="start the server as configured, list its tools, disconnect",
    )
    p.add_argument("--json", action="store_true", help="one JSON object on stdout")


def resolve_server(a, default_db):
    """--target (B06: the entry names the installation and the server reads its active
    release at every start, so it survives updates), else --release, else an explicit
    --db, else data/releases/ACTIVE of this folder, else the sample."""
    from tools import pipeline

    release = a.release
    db = a.db if a.db and Path(a.db).absolute() != Path(default_db).absolute() else None
    warnings = []
    target = getattr(a, "target", None) or getattr(a, "install_target", None)
    if target:
        target = Path(target).expanduser().absolute()
        marker = target / "releases" / "ACTIVE"
        active = pipeline.active(marker)
        if active is None or not (active / "acts.sqlite").is_file():
            warnings.append(
                f"Brak aktywnego wydania w {target}: serwer wystartuje dopiero po "
                "instalacji danych (lexscope.py setup --target ...)."
            )
        release = db = None
    elif not release and not db:
        release = pipeline.active()
        if not release:
            db = default_db
    if release and not (Path(release) / "acts.sqlite").is_file():
        warnings.append(f"Brak {Path(release) / 'acts.sqlite'}: serwer nie wystartuje.")
    if db and not release and not Path(db).is_file():
        warnings.append(
            "Brak indeksu próbki. Najpierw: lexscope.py index (README.md), "
            "inaczej serwer nie wystartuje."
        )
    model = getattr(a, "model", None)
    entry = server_entry(
        None,
        release,
        db,
        model,
        getattr(a, "embeddings_mode", None) if (release or target) else None,
        target,
    )
    return entry, warnings


def main(a, default_db):
    from tools import setup_plan as sp

    try:
        check_name(a.name)
        config = a.config
        if isinstance(a.write, Path):
            if config is not None and Path(config).expanduser().absolute() != (
                a.write.expanduser().absolute()
            ):
                raise sp.ChoiceError(
                    "--write", "--write PLIK i --config wskazują różne pliki."
                )
            config = a.write
        path = (
            Path(config).expanduser().absolute() if config else default_path(a.client)
        )
        if a.write and path is None:
            raise sp.ChoiceError(
                "--config",
                f"{a.client}: brak domyślnego pliku na tym systemie, "
                "podaj --write PLIK albo --config PLIK.",
            )
        entry, warnings = resolve_server(a, default_db)
        name, others = a.name, []
        if path is not None:  # B06: never a second LexScope entry under another name
            try:
                _data, text = _read(_target(path))
                name, note, others = choose_name(
                    a.client, text, a.name, explicit=a.name != NAME
                )
                if note:
                    warnings.append(note)
            except ConfigRefused:
                pass  # preview and write report it
        if others:
            warnings.append(
                "W pliku są też inne wpisy LexScope: " + ", ".join(others) + ". "
                "Klient pokaże narzędzia kilka razy; usuń zbędne (lexscope.py uninstall "
                "--dry-run pokaże, które wskazują tę instalację)."
            )
        body = {"mcp": preview(a.client, entry, path, name), "warnings": warnings}
        body["mcp"]["other_lexscope_entries"] = others
        exit_name = "ok"
        if a.write:
            try:
                choose_name(a.client, _read(_target(path))[1], name, explicit=True)
                body["write"] = write(a.client, entry, path, name)
                body["mcp"]["writes_config"] = True
            except ConfigRefused as e:
                body["write"] = {
                    "status": "refused",
                    "code": e.code,
                    "message": str(e),
                    "config_path": str(path),
                }
                exit_name = "blocked"
        body["client_app"] = client_app_note(a.client, body.get("write"))
        if a.check:
            body["check"] = check_server(entry)
            if not body["check"]["ok"] and exit_name == "ok":
                exit_name = "error"
        result = sp.envelope("mcp-config", exit_name, **body)
    except ValueError as e:
        err = {"code": "usage", "parameter": "--name", "message": str(e)}
        result = sp.envelope("mcp-config", "usage", error=err)
    except sp.ChoiceError as e:
        err = {"code": "usage", "parameter": e.parameter, "message": str(e)}
        result = sp.envelope("mcp-config", "usage", error=err)
    except OSError as e:
        result = sp.envelope(
            "mcp-config", "error", error={"code": "error", "message": str(e)}
        )
    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        out = sys.stdout if result["exit_code"] in (0, 3) else sys.stderr
        print(render(result), file=out)
    return result["exit_code"]


def render(r):
    if "error" in r:
        return "Błąd: " + r["error"]["message"]
    m = r["mcp"]
    lines = [f"Klient MCP {m['client']}, plik: {m['config_location']}"]
    w = r.get("write")
    if w is None:
        lines.append(
            "Podgląd, nic nie zapisano"
            + {
                "missing_file": " (plik nie istnieje, --write go utworzy)",
                "unchanged": " (wpis już jest taki sam)",
                "would_change": " (--write doda albo zaktualizuje wpis)",
                "refused": " (--write odmówi: "
                + m.get("refused", {}).get("message", "")
                + ")",
                "no_path": " (wskaż plik przez --config)",
            }.get(m.get("state"), "")
            + ":"
        )
    elif w["status"] == "refused":
        lines.append(f"Nie zapisano: {w['message']}")
    else:
        lines.append(
            {"written": "Zapisano", "unchanged": "Bez zmian, wpis już był"}[w["status"]]
            + f": {w['written_path']}"
            + (f" (kopia: {w['backup']})" if w.get("backup") else "")
        )
    lines += ["    " + x for x in m["snippet"].splitlines()]
    lines += ["Uwaga: " + x for x in r.get("warnings", [])]
    if r.get("client_app"):
        lines.append(r["client_app"]["note"])
    if "check" in r:
        c = r["check"]
        lines.append(
            f"Serwer działa (sprawdzone z terminala), liczba narzędzi: {c['count']}."
            if c["ok"]
            else f"Serwer: {c}"
        )
    return "\n".join(lines)
