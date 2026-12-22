"""Signed, verified and independently installable packages (N06, PACKAGES.md).

python lexscope.py package build RELEASE --component acts --version V --out FILE.tar --sign-key KEY.pem
python lexscope.py package verify FILE.tar [--json]
python lexscope.py package install FILE.tar [--target DIR] [--json]
python lexscope.py package status [--target DIR] [--json]
python lexscope.py package rollback [--target DIR] [--to RELEASE_DIR]
python lexscope.py package sources [--json]
python lexscope.py package release-manifest --packages DIR --version V --sign-key KEY.pem --out DIR
python lexscope.py package release-verify DIR [--json]
python lexscope.py package public-key --sign-key KEY.pem

A package is a directory or a tar archive (optionally gzip/xz) with four parts:
lexscope-package.json (the manifest: component, version, date, scope, counts, sizes,
SHA-256 of every file, schema compatibility, licence and provenance), lexscope-package.sig
(Ed25519 signature of the manifest bytes), payload/ (the files) and LICENSES/ (licence and
provenance notices, P05: listed with size and SHA-256 under `notices`, so they stay next to
the manifest after unpacking anywhere and are covered by the signature).

Verification order, every step before the next one trusts anything:
1. archive headers only: member names (no absolute paths, no "..", no backslashes),
   member types (regular files and directories only: links and devices are refused),
   no duplicate names (also after case folding);
2. the signature of the exact manifest bytes, before the manifest is even parsed;
3. the manifest schema, then every payload member against it (names, exact sizes, total);
4. extraction into a staging directory with streaming SHA-256 and a per-file size cap;
5. SQLite files opened read-only: PRAGMA quick_check (or integrity_check) and tables;
6. component checks (vector index consistency, model files against the model manifest)
   and compatibility with the installed acts (vectors and history are bound to them);
7. the staged version is renamed into the store, a new release directory is composed of
   hard links in staging, opened with the same Explorer as the CLI, and only then the
   releases/ACTIVE marker is switched atomically (tools.pipeline.write_marker).

Every installed version stays in the store and every composed release stays on disk, so
`package rollback` (tools.pipeline.rollback) returns to the previous active release.

Trusted keys live in tools/package_keys.json. The production key is not published yet,
so outside tests every package is refused unless --dev with an explicit --dev-trust-key
(or --dev-allow-unsigned) is given. No key is ever generated here.
"""

import base64
import contextlib
import hashlib
import json
import lzma
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import zlib
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from tools import project, winfs

ROOT = Path(__file__).resolve().parent.parent
KEYS = Path(__file__).with_name("package_keys.json")
CATALOGUE = Path(__file__).with_name("setup_catalogue.json")
SCHEMA = "lexscope-package-1"
SIG_SCHEMA = "lexscope-package-sig-1"
FORMAT = 1  # newest package format this code installs
MANIFEST = "lexscope-package.json"
SIGNATURE = "lexscope-package.sig"
PAYLOAD = "payload"
NOTICES = "LICENSES"
MAX_NOTICE = 1024 * 1024
INSTALLED = "installed.json"
COMPOSED = "packages.json"
SIGN_CONTEXT = b"lexscope-package-1\n"  # domain separation of signed bytes
MAX_META = 16 * 1024 * 1024
MAX_MEMBERS = 1_000_000
CHUNK = 1024 * 1024
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
SHA = re.compile(r"[0-9a-f]{64}")
SQLITE_MAGIC = b"SQLite format 3\x00"
EXIT = {"ok": 0, "error": 1, "usage": 2, "refused": 3}

# Component -> files of a release (relative paths, the same inside the composed release).
# Payload paths are the paths inside a composed release (the model lives in model/);
# mount None: stored only, never composed (code).
COMPONENTS = {
    "code": {"mount": None, "requires": ()},
    # lite-1 (tools/lite.py, PACKAGES.md): one copy of the text; lookup.sqlite (FTS5) is
    # never shipped but built on the user's computer (local_lookup).
    "acts": {
        "mount": "",
        "files": ("acts.sqlite", "units.sqlite"),
        "optional": (
            "identity.sqlite",
            "versions.sqlite",
            "relations.sqlite",
            "sync.json",
            "lite.json",
        ),
        "requires": (),
    },
    "findings": {"mount": "", "files": ("findings.sqlite",), "requires": ("acts",)},
    # B03: lookup.sqlite (FTS5) built once by tools.retrieval on the acts files of the
    # same release. Optional: without it (or when it does not fit the acts) setup builds
    # the index locally (local_lookup).
    "lookup": {"mount": "", "files": ("lookup.sqlite",), "requires": ("acts",)},
    "history": {
        "mount": "",
        "optional": ("notices.sqlite", "references.sqlite"),
        "requires": ("acts",),
    },
    "vectors": {"mount": "", "requires": ("acts",)},
    "model": {"mount": "", "requires": ()},
}
# Licence and provenance notices of each package (P05, SOURCES.md): repository files copied
# into LICENSES/ unchanged, plus licenses/<component>.md headed with this package's facts.
NOTICE_FILES = {
    "code": ("LICENSE", "NOTICE", "SOURCES.md"),
    "acts": ("NOTICE", "SOURCES.md"),
    "findings": ("NOTICE", "SOURCES.md"),
    "lookup": ("NOTICE", "SOURCES.md"),
    "history": ("NOTICE", "SOURCES.md"),
    "vectors": ("NOTICE", "SOURCES.md"),
    "model": ("NOTICE", "SOURCES.md", "licenses/Apache-2.0.txt"),
}
# Bound to the exact acts files: a mismatch would make Explorer or the vector search refuse
# to start, so such a package is refused (or dropped from the set when acts change).
STRICT = ("vectors", "history", "lookup")
# How each package is rebuilt from sources with the existing commands (no second pipeline).
REBUILD = {
    "code": ["git clone / ZIP of the repository, then uv sync --locked (INSTALL, N07)"],
    "acts": [
        (
            "lexscope.py release build --out NEW --previous OLD "
            "(steps refresh prepare snapshot units relations references lookup, SYNC.md)"
        )
    ],
    "findings": [
        (
            "python -m tools.public_findings build RECORDS.jsonl --approvals A.json "
            "--release NEW --out PUBLIC.sqlite (approved public records only, FINDINGS.md); "
            "a working findings.sqlite from tools.findings import is never packaged"
        )
    ],
    "lookup": [
        "python -m tools.retrieval RELEASE (lookup.sqlite from acts.sqlite and units.sqlite)",
        "lexscope.py package build RELEASE --component lookup --version V --out L.tar.xz",
    ],
    "history": [
        (
            "lexscope.py release build --out NEW --previous OLD "
            "(steps notices notice_index versions identity, SYNC.md, VERSIONS.md)"
        )
    ],
    "vectors": [
        "python -m tools.vecstore plan NEW --reuse OLD (what must be embedded)",
        (
            "lexscope.py release build --out NEW --previous OLD --with-vectors "
            "[--embed-python data/embed-env/bin/python] (only changed chunks, VECTORS.md)"
        ),
    ],
    "model": [
        (
            "Hugging Face download of the pinned revision and python -m tools.convert_model "
            "(MODEL.md; needs network, torch and the user's consent)"
        ),
        "python -m tools.verify_model MODEL_DIR --release NEW",
    ],
}


class PackageError(Exception):
    """Could not complete (I/O, missing input)."""


class Refused(PackageError):
    """The package failed verification or does not fit the installation."""


NEEDS_PUBLIC = (
    "findings packages take only a public findings file built and verified by "
    "tools/public_findings.py: give --public-findings PUBLIC.sqlite and --approvals A.json. "
    "The release's own findings.sqlite is working material (history, court material, paths) "
    "and is never packaged (FINDINGS.md)"
)


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def _fsync_dir(path):
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


# Keys and signatures (Ed25519 via the locked cryptography package) --------------------


def _ed25519():
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError as e:  # declared in pyproject.toml; also required by mcp
        raise PackageError(
            "Signature checks need the cryptography package: uv sync --locked"
        ) from e
    return ed25519, InvalidSignature


def key_id(public):
    """Short identifier of a raw 32-byte Ed25519 public key."""
    return hashlib.sha256(bytes(public)).hexdigest()[:16]


def public_bytes(private):
    from cryptography.hazmat.primitives import serialization

    return private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def load_private_key(path):
    """Ed25519 private key from a PEM (PKCS#8) file. Never generated by Lexscope."""
    from cryptography.hazmat.primitives import serialization

    ed25519, _ = _ed25519()
    data = Path(path).read_bytes()
    try:
        key = serialization.load_pem_private_key(data, password=None)
    except TypeError:  # encrypted PKCS#8 (PACKAGES.md): ask on the terminal
        if not (sys.stdin.isatty() and sys.stderr.isatty()):
            raise PackageError(
                f"{path} is encrypted: run the command in a terminal to type the "
                "passphrase (it is never read from arguments or the environment)"
            ) from None
        import getpass

        secret = getpass.getpass(f"Hasło klucza {Path(path).name}: ").encode()
        try:
            key = serialization.load_pem_private_key(data, password=secret)
        except ValueError as e:
            raise PackageError(f"{path}: wrong passphrase or damaged key") from e
    if not isinstance(key, ed25519.Ed25519PrivateKey):
        raise PackageError(f"{path} is not an Ed25519 private key")
    return key


def sign(manifest_bytes, private, schema=SIG_SCHEMA, context=SIGN_CONTEXT):
    """Detached signature file. schema and context separate packages from release
    manifests (S10, tools/release_dist.py): one signature never verifies as the other."""
    return json.dumps(
        {
            "schema": schema,
            "algorithm": "ed25519",
            "key_id": key_id(public_bytes(private)),
            "signature": base64.b64encode(
                private.sign(context + manifest_bytes)
            ).decode(),
        },
        indent=1,
    ).encode()


def parse_public_key(text):
    """Raw Ed25519 public key from 64 hex characters or base64."""
    text = text.strip()
    try:
        raw = bytes.fromhex(text) if len(text) == 64 else base64.b64decode(text, True)
    except ValueError as e:
        raise PackageError(f"Not an Ed25519 public key: {text[:20]}...") from e
    if len(raw) != 32:
        raise PackageError("An Ed25519 public key has 32 bytes")
    return raw


def configured_keys(path=KEYS):
    """Published public keys from tools/package_keys.json (none yet)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {}
    for entry in data["keys"]:
        if entry.get("public_key"):
            raw = parse_public_key(entry["public_key"])
            out[key_id(raw)] = {"key": raw, "name": entry["name"], "dev": False}
    return out


class Trust:
    """Which signatures are accepted.

    Production: only keys from tools/package_keys.json (the production slot is empty
    until a key is published, so everything is refused). dev=True adds explicit keys
    and may accept unsigned packages; meant for tests and local experiments."""

    def __init__(self, keys=None, allow_unsigned=False, dev=False):
        self.keys = dict(keys or {})
        self.allow_unsigned = allow_unsigned
        self.dev = dev

    @classmethod
    def from_config(cls, dev=False, dev_keys=(), allow_unsigned=False, path=KEYS):
        if (dev_keys or allow_unsigned) and not dev:
            raise PackageError("--dev-trust-key and --dev-allow-unsigned need --dev")
        keys = configured_keys(path)
        for text in dev_keys:
            raw = parse_public_key(
                Path(text).read_text(encoding="utf-8") if Path(text).is_file() else text
            )
            keys[key_id(raw)] = {"key": raw, "name": "dev key", "dev": True}
        return cls(keys, allow_unsigned, dev)

    def verify(
        self,
        manifest_bytes,
        sig_bytes,
        schema=SIG_SCHEMA,
        context=SIGN_CONTEXT,
        what="package",
        sig_name=SIGNATURE,
    ):
        """Signature status of the manifest bytes, or Refused. Runs before parsing."""
        if sig_bytes is None:
            if self.allow_unsigned and self.dev:
                return {"status": "unsigned_dev", "key_id": None}
            raise Refused(
                f"unsigned {what}: no {sig_name} "
                "(only --dev --dev-allow-unsigned accepts it)"
            )
        ed25519, invalid = _ed25519()
        try:
            sig = json.loads(sig_bytes)
            if sig.get("schema") != schema or sig.get("algorithm") != "ed25519":
                raise ValueError("unknown signature schema or algorithm")
            raw = base64.b64decode(sig["signature"], validate=True)
            kid = str(sig["key_id"])
        except (ValueError, KeyError, TypeError) as e:
            raise Refused(f"invalid signature file: {e}") from e
        known = self.keys.get(kid)
        if known is None:
            raise Refused(
                f"signature by untrusted key {kid[:16]}: the production key is not "
                "published yet (tools/package_keys.json); a dev key needs --dev"
            )
        try:
            ed25519.Ed25519PublicKey.from_public_bytes(known["key"]).verify(
                raw, context + manifest_bytes
            )
        except invalid:
            raise Refused(
                f"invalid signature of the {what}: the manifest was changed or signed "
                "by another key"
            ) from None
        return {
            "status": "verified_dev_key" if known["dev"] else "verified",
            "key_id": kid,
            "key_name": known["name"],
        }


# Reading packages: names and member types before anything else ------------------------


_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def check_name(name):
    """Refuse a member name that could leave the target or collide (Refused)."""
    if not isinstance(name, str) or not name or len(name) > 4096:
        raise Refused(f"unsafe path in package: {name!r}")
    bad = (
        "\x00" in name
        or "\\" in name
        or name.startswith("/")
        or re.match(r"^[A-Za-z]:", name)
    )
    parts = name.rstrip("/").split("/")
    for part in parts:
        if ":" in part or part.endswith((".", " ")):
            bad = True
            break
        stem = part.split(".", 1)[0] if "." in part else part
        if stem.upper() in _WINDOWS_RESERVED_NAMES:
            bad = True
            break
    if bad or any(p in ("", ".", "..") or len(p) > 255 for p in parts):
        raise Refused(f"unsafe path in package: {name!r}")
    return "/".join(parts)


class DirSource:
    """A package unpacked as a directory. Symlinks and special files are refused."""

    def __init__(self, path):
        self.path = Path(path)
        self.kind = "directory"

    def layout(self):
        files = {}
        for base, dirs, names in os.walk(self.path, followlinks=False):
            for name in dirs + names:
                full = Path(base, name)
                rel = full.relative_to(self.path).as_posix()
                check_name(rel)
                st = full.lstat()
                if name in dirs:
                    if not os.path.isdir(full) or full.is_symlink():
                        raise Refused(f"link or special entry in package: {rel}")
                    continue
                if full.is_symlink() or not full.is_file():
                    raise Refused(f"link or special file in package: {rel}")
                files[rel] = st.st_size
                if len(files) > MAX_MEMBERS:
                    raise Refused("too many files in package")
        _no_duplicates(files)
        return files

    def read(self, name, cap):
        path = self.path / name
        if not path.is_file():
            return None
        if path.stat().st_size > cap:
            raise Refused(f"{name} is larger than {cap} bytes")
        return path.read_bytes()

    @contextlib.contextmanager
    def open(self, name):
        # O_NOFOLLOW: a file swapped for a symlink after layout() is not followed
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(self.path / name, flags)
        except OSError as e:
            raise Refused(f"cannot open {name} in package: {e}") from e
        with os.fdopen(fd, "rb") as f:
            yield f

    def order(self, names):
        return sorted(names)

    def transfer_bytes(self):
        return None

    def close(self):
        pass


class TarSource:
    """A tar archive (plain, gzip or xz). Only headers are read before verification."""

    def __init__(self, path):
        self.path = Path(path)
        self.kind = "tar"
        try:
            self.tar = tarfile.open(self.path, "r:*")  # noqa: SIM115 (closed by close)
        except (tarfile.TarError, OSError, EOFError, zlib.error, lzma.LZMAError) as e:
            raise Refused(f"corrupt or unreadable archive: {e}") from e
        self.members = {}

    def layout(self):
        files, seen = {}, set()
        try:
            for i, m in enumerate(self.tar):
                if i >= MAX_MEMBERS:
                    raise Refused("too many members in archive")
                name = check_name(m.name)
                if name in seen:
                    raise Refused(f"duplicate member in archive: {name}")
                seen.add(name)
                if m.isdir():
                    continue
                if not m.isreg():
                    what = (
                        "symlink"
                        if m.issym()
                        else "hard link"
                        if m.islnk()
                        else "device or special file"
                    )
                    raise Refused(f"{what} in archive: {name}")
                files[name] = m.size
                self.members[name] = m
        except (tarfile.TarError, EOFError, zlib.error, lzma.LZMAError) as e:
            raise Refused(f"corrupt archive: {e}") from e
        _no_duplicates(files)
        return files

    def read(self, name, cap):
        m = self.members.get(name)
        if m is None:
            return None
        if m.size > cap:
            raise Refused(f"{name} is larger than {cap} bytes")
        with self.open(name) as f:
            return f.read(cap + 1)

    @contextlib.contextmanager
    def open(self, name):
        try:
            f = self.tar.extractfile(self.members[name])
        except (tarfile.TarError, EOFError, zlib.error, lzma.LZMAError) as e:
            raise Refused(f"corrupt archive: {e}") from e
        try:
            yield f
        finally:
            f.close()

    def order(self, names):
        pos = {n: m.offset_data for n, m in self.members.items()}
        return sorted(names, key=lambda n: pos.get(n, 0))

    def transfer_bytes(self):
        return self.path.stat().st_size

    def close(self):
        self.tar.close()


def _no_duplicates(files):
    folded = {}
    for name in files:
        key = name.casefold()
        if key in folded:
            raise Refused(f"duplicate names in package: {folded[key]} and {name}")
        folded[key] = name


def open_source(path):
    path = Path(path)
    if path.is_dir() and not path.is_symlink():
        return DirSource(path)
    if path.is_file():
        return TarSource(path)
    raise PackageError(f"No package at {path}")


# Manifest ----------------------------------------------------------------------------


def validate_manifest(m):
    """Schema checks of a manifest whose signature has already been verified."""
    if not isinstance(m, dict) or m.get("schema") != SCHEMA:
        raise Refused(f"not a {SCHEMA} manifest")
    if not isinstance(m.get("format"), int) or m["format"] > FORMAT:
        raise Refused(
            f"package format {m.get('format')!r} is newer than {FORMAT}: update Lexscope"
        )
    if m.get("component") not in COMPONENTS:
        raise Refused(f"unknown component {m.get('component')!r}")
    if not isinstance(m.get("version"), str) or not VERSION.fullmatch(m["version"]):
        raise Refused(f"invalid version {m.get('version')!r}")
    files, seen, total = m.get("files"), set(), 0
    if not isinstance(files, list) or not files:
        raise Refused("manifest lists no files")
    for f in files:
        if not isinstance(f, dict):
            raise Refused("invalid file entry")
        path = check_name(f.get("path"))
        if path != f["path"] or path.casefold() in seen:
            raise Refused(f"invalid or duplicate file path {f.get('path')!r}")
        seen.add(path.casefold())
        if not isinstance(f.get("size"), int) or f["size"] < 0:
            raise Refused(f"invalid size of {path}")
        if not isinstance(f.get("sha256"), str) or not SHA.fullmatch(f["sha256"]):
            raise Refused(f"invalid SHA-256 of {path}")
        total += f["size"]
    totals = m.get("totals") or {}
    if totals.get("bytes") != total or totals.get("files") != len(files):
        raise Refused("manifest totals differ from its file list")
    notices, seen = m.get("notices"), set()
    if not isinstance(notices, list) or not notices:
        raise Refused(f"manifest lists no licence notices ({NOTICES}/)")
    for n in notices:
        path = check_name(n.get("path") if isinstance(n, dict) else None)
        parts = path.split("/")
        if path != n["path"] or len(parts) != 2 or parts[0] != NOTICES:
            raise Refused(f"invalid notice path {n['path']!r}")
        if path.casefold() in seen:
            raise Refused(f"duplicate notice {path}")
        seen.add(path.casefold())
        if not isinstance(n.get("size"), int) or not 0 <= n["size"] <= MAX_NOTICE:
            raise Refused(f"invalid size of {path}")
        if not isinstance(n.get("sha256"), str) or not SHA.fullmatch(n["sha256"]):
            raise Refused(f"invalid SHA-256 of {path}")
    return m


class Package:
    def __init__(self, source, manifest, manifest_bytes, signature, layout):
        self.source, self.manifest, self.signature = source, manifest, signature
        self.manifest_bytes = manifest_bytes
        self.manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        self.layout = layout
        self.component = manifest["component"]
        self.version = manifest["version"]
        self.key = f"{self.version}-{self.manifest_sha[:12]}"
        self.carried = [f for f in manifest["files"] if f.get("from_base")]
        self.shipped = [f for f in manifest["files"] if not f.get("from_base")]
        self.notices = manifest["notices"]  # always shipped, also in a delta

    def close(self):
        self.source.close()


def inspect(path, trust):
    """Steps 1-3: layout, signature, manifest against the layout. Nothing is written."""
    source = open_source(path)
    try:
        layout = source.layout()
        manifest_bytes = source.read(MANIFEST, MAX_META)
        if manifest_bytes is None:
            raise Refused(f"no {MANIFEST} in package")
        sig_bytes = source.read(SIGNATURE, 64 * 1024)
        signature = trust.verify(manifest_bytes, sig_bytes)
        try:
            manifest = json.loads(manifest_bytes)
        except ValueError as e:
            raise Refused(f"manifest is not JSON: {e}") from e
        validate_manifest(manifest)
        pkg = Package(source, manifest, manifest_bytes, signature, layout)
        want = {f"{PAYLOAD}/{f['path']}": f["size"] for f in pkg.shipped}
        want.update({n["path"]: n["size"] for n in pkg.notices})
        meta = {MANIFEST, SIGNATURE}
        extra = sorted(set(layout) - set(want) - meta)
        if extra:
            raise Refused(f"files not listed in the manifest: {extra[:5]}")
        missing = sorted(set(want) - set(layout))
        if missing:
            raise Refused(f"files missing from the package: {missing[:5]}")
        for name, size in want.items():
            if layout[name] != size:
                raise Refused(
                    f"{name} has {layout[name]} bytes, the manifest says {size}"
                )
        return pkg
    except BaseException:
        source.close()
        raise


def stream_copy(src, dest, size, sha, name):
    """Copy at most size bytes, hashing; Refused on a different length or hash."""
    h = hashlib.sha256()
    done = 0
    with dest.open("xb") if dest else contextlib.nullcontext() as out:
        while True:
            try:
                block = src.read(min(CHUNK, size - done + 1))
            except (tarfile.TarError, EOFError, zlib.error, lzma.LZMAError) as e:
                raise Refused(f"corrupt archive at {name}: {e}") from e
            if not block:
                break
            done += len(block)
            if done > size:
                raise Refused(f"{name} is longer than the manifest says")
            h.update(block)
            if out:
                out.write(block)
        if out:
            out.flush()
            os.fsync(out.fileno())
    if done != size:
        raise Refused(f"{name} is shorter than the manifest says")
    if h.hexdigest() != sha:
        raise Refused(f"SHA-256 mismatch: {name} (corrupted or altered)")


def verify_payload(pkg):
    """Hash every shipped file in a stream, writing nothing (package verify)."""
    files = {f"{PAYLOAD}/{f['path']}": f for f in pkg.shipped}
    files.update({n["path"]: n for n in pkg.notices})
    for name in pkg.source.order(files):
        f = files[name]
        with pkg.source.open(name) as src:
            stream_copy(src, None, f["size"], f["sha256"], f["path"])
    return len(files)


# SQLite and component checks (staging, before activation) -----------------------------


def catalogue_tables():
    cat = json.loads(CATALOGUE.read_text(encoding="utf-8"))
    return {
        spec["path"]: spec.get("tables", [])
        for spec in cat["indexes"].values()
        if spec["kind"] == "sqlite"
    }


def check_sqlite(path, tables=(), full=False):
    """Problems of one SQLite file, opened read-only (quick_check or integrity_check)."""
    path = Path(path)
    with path.open("rb") as f:
        head = f.read(100)
    if not head.startswith(SQLITE_MAGIC):
        return [f"{path.name}: not an SQLite file"]
    try:
        with closing(ro(path)) as db:
            pragma = "integrity_check" if full else "quick_check"
            rows = [r[0] for r in db.execute(f"PRAGMA {pragma}")]
            names = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
    except sqlite3.Error as e:
        return [f"{path.name}: SQLite refuses to read it: {e}"]
    problems = [f"{path.name}: {r}" for r in rows if r != "ok"][:10]
    problems += [f"{path.name}: table {t} missing" for t in tables if t not in names]
    return problems


def check_staged(root, manifest, full=False):
    """SQLite integrity and component consistency of a staged payload directory."""
    tables = catalogue_tables()
    problems = []
    for f in manifest["files"]:
        if f["path"].endswith(".sqlite"):
            name = Path(f["path"]).name
            problems += check_sqlite(root / f["path"], tables.get(name, ()), full)
    comp = manifest["component"]
    if comp == "lookup":
        problems += check_lookup(root / "lookup.sqlite", manifest)
    if comp == "findings":
        from tools import public_findings

        problems += public_findings.staged_problems(root, manifest)
    if comp == "vectors":
        from tools import vecstore

        spaces = [p.parent for p in (root / "vectors").glob("*/manifest.json")]
        if not spaces:
            problems.append("vectors package has no space index")
        for d in spaces:
            try:
                vecstore.read_space(d)
            except (ValueError, KeyError, OSError) as e:
                problems.append(f"vector index {d.name}: {e}")
    if comp == "model":
        problems += check_model_files(root / "model", manifest)
    return problems


def lookup_problems(path, units_sha, acts_sha):
    """lookup.sqlite (B03) against the acts it claims: the bound SHA-256 of both files,
    the FTS5 schema of this code, SQLite integrity (with FTS5 since SQLite 3.44) and a
    Polish query with and without diacritics. Read-only."""
    from tools import retrieval

    problems = []
    try:
        with closing(ro(path)) as db:
            meta = db.execute("SELECT units, titles FROM metadata").fetchone()
            sql = dict(db.execute("SELECT name, sql FROM sqlite_master"))
            if meta != (units_sha, acts_sha):
                problems.append(
                    "lookup.sqlite: built for other units.sqlite/acts.sqlite"
                )
            for table in ("words", "words_current"):
                text = sql.get(table)
                if table == "words" and not text:
                    problems.append("lookup.sqlite: no FTS5 table words")
                elif text and (
                    "fts5" not in text
                    or retrieval.LOOKUP_TOKENIZER not in text
                    or "content=''" not in text
                ):
                    problems.append(f"lookup.sqlite: {table} has another FTS5 schema")
            if problems:
                return problems
            free = db.execute("PRAGMA freelist_count").fetchone()[0]
            if free:
                problems.append(
                    f"lookup.sqlite: {free} free pages (build with python -m tools.retrieval --compact)"
                )
            if db.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                problems.append("lookup.sqlite: WAL mode")
            rows = [r[0] for r in db.execute("PRAGMA integrity_check")]
            problems += [f"lookup.sqlite: {r}" for r in rows if r != "ok"][:10]
            q = "SELECT rowid FROM words WHERE words MATCH ? ORDER BY rowid LIMIT 50"
            plain = db.execute(q, ('"ustawa"',)).fetchall()
            marked = db.execute(q, ('"ustawą"',)).fetchall()
            if plain != marked:
                problems.append("lookup.sqlite: diacritics are not folded (ustawą)")
    except sqlite3.Error as e:
        problems.append(f"lookup.sqlite: SQLite refuses to read it: {e}")
    return problems


def check_lookup(path, manifest):
    acts = (manifest.get("compat") or {}).get("requires", {}).get("acts", {})
    fmt = (manifest.get("compat") or {}).get("lookup", {}).get("format")
    from tools import retrieval

    if fmt != retrieval.LOOKUP_FORMAT:
        return [f"lookup format {fmt!r}, this code reads {retrieval.LOOKUP_FORMAT}"]
    return lookup_problems(path, acts.get("units.sqlite"), acts.get("acts.sqlite"))


def check_model_files(model, manifest):
    """Model files against the model's own manifest (sizes and, cheaply, the SHA-256
    already verified against the package manifest)."""
    from tools import verify_model

    model_manifest = verify_model.manifest_for(model)
    shipped = {f["path"].removeprefix("model/"): f["sha256"] for f in manifest["files"]}
    problems = verify_model.check_files(model, model_manifest, hashes=False)
    for name, want in model_manifest["files"].items():
        if want["profile"] != "runtime" or want.get("origin") == "export":
            continue  # a local ONNX export may differ byte for byte (MODEL.md)
        if name in shipped and shipped[name] != want["sha256"]:
            problems.append(f"model file {name} differs from the model manifest")
    return problems


# Building packages (read-only on the release) -----------------------------------------


def release_files(release, component, model=None, findings=None):
    """(path in package, source file) pairs of one component of a release.

    findings: the public findings file (tools.public_findings); the release's own
    findings.sqlite is never a package file."""
    release = Path(release).resolve()
    spec = COMPONENTS[component]
    if component == "findings":
        if findings is None:
            raise Refused(NEEDS_PUBLIC)
        return [("findings.sqlite", Path(findings))]
    if component == "code":
        try:
            out = subprocess.run(
                ["git", "-C", str(release), "ls-files", "-z"],
                capture_output=True,
                check=True,
                stdin=subprocess.DEVNULL,
            ).stdout.decode()
        except (OSError, subprocess.CalledProcessError) as e:
            raise PackageError(f"code package needs a git checkout: {e}") from e
        names = [n for n in out.split("\0") if n]
        return [(n, release / n) for n in sorted(names) if (release / n).is_file()]
    if component == "vectors":
        from tools import vecstore, verify_model

        manifest = (
            verify_model.manifest_for(model) if model else verify_model.load_manifest()
        )
        space = vecstore.Space(manifest)
        index = vecstore.read_space(vecstore.space_dir(release, space), space)
        if index is None:
            raise PackageError(
                f"{release} has no keyed vector index {space.name}: run "
                "python -m tools.vecstore adopt (VECTORS.md)"
            )
        files = [index.dir / "manifest.json", index.keys] + [b[0] for b in index.blocks]
        return [(f.relative_to(release.resolve()).as_posix(), f) for f in files]
    if component == "model":
        from tools import verify_model

        if model is None:
            raise PackageError("model package needs --model-dir")
        model = Path(model)
        manifest = verify_model.manifest_for(model)
        names = [n for n, f in manifest["files"].items() if f["profile"] == "runtime"]
        if (model / "lexscope-model.json").is_file():
            names.append("lexscope-model.json")
        missing = [n for n in names if not (model / n).is_file()]
        if missing:
            raise PackageError(f"model files missing: {missing}")
        return [(f"model/{n}", model / n) for n in sorted(names)]
    out = []
    for name in spec.get("files", ()):
        if not (release / name).is_file():
            raise PackageError(f"{component} package needs {release / name}")
        out.append((name, release / name))
    out += [
        (n, release / n) for n in spec.get("optional", ()) if (release / n).is_file()
    ]
    if not out:
        raise PackageError(f"{release} has no files of component {component}")
    return out


def _counts(files, component):
    tables = catalogue_tables()
    counts = {}
    for rel, src in files:
        if rel.endswith(".sqlite"):
            row = {}
            with closing(ro(src)) as db:
                for t in tables.get(Path(rel).name, ()):
                    with contextlib.suppress(sqlite3.Error):
                        row[t] = db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
            counts[rel] = row
    if component == "vectors":
        tag = json.loads(
            next(s for r, s in files if r.endswith("manifest.json")).read_text(
                encoding="utf-8"
            )
        )
        counts["chunks"] = tag["chunks"]
        counts["blocks"] = len(tag["blocks"])
    return counts


def _sqlite_compat(files):
    out = {}
    for rel, src in files:
        if rel.endswith(".sqlite"):
            with closing(ro(src)) as db:
                out[rel] = {
                    "user_version": db.execute("PRAGMA user_version").fetchone()[0],
                    "tables": sorted(
                        r[0]
                        for r in db.execute(
                            "SELECT name FROM sqlite_master WHERE type='table' "
                            "AND name NOT LIKE 'sqlite_%'"
                        )
                    ),
                }
    return out


def _acts_digests(release):
    return {
        "units.sqlite": sha_file(Path(release) / "units.sqlite"),
        "acts.sqlite": sha_file(Path(release) / "acts.sqlite"),
    }


def compat_for(release, component, files, model=None, public=None):
    """Schema compatibility: component schema, SQLite schemas, acts the data is bound to,
    and the model space of vectors and models."""
    from tools import vecstore

    compat = {
        "component_schema": f"{component}-1",
        "sqlite": _sqlite_compat(files),
    }
    if component == "findings":
        compat["public_findings"] = public
    if component in ("findings", "history", "vectors", "lookup"):
        acts = _acts_digests(release)
        compat["requires"] = {"acts": acts}
        if component == "lookup":
            from tools import retrieval

            path = next(s for r, s in files if r == "lookup.sqlite")
            problems = lookup_problems(path, acts["units.sqlite"], acts["acts.sqlite"])
            if problems:
                raise PackageError("; ".join(problems))
            compat["lookup"] = {
                "format": retrieval.LOOKUP_FORMAT,
                "tokenizer": retrieval.LOOKUP_TOKENIZER,
                "builder": "python -m tools.retrieval",
            }
        if component == "vectors":
            tag = json.loads(
                next(s for r, s in files if r.endswith("/manifest.json")).read_text(
                    encoding="utf-8"
                )
            )
            if (tag["units"], tag["titles"]) != (
                acts["units.sqlite"],
                acts["acts.sqlite"],
            ):
                raise PackageError(
                    "the vector index was built for other units.sqlite/acts.sqlite: rebuild it"
                )
            compat["model_space"] = {
                k: tag[k]
                for k in ("model", "revision", "format", "dim", "weights", "tokenizer")
            } | {"space": tag["space"], "space_name": tag["space_name"]}
        if component == "history" and (Path(release) / "identity.sqlite").is_file():
            from tools import identity

            bound = identity.meta(Path(release) / "identity.sqlite").get("units_sha256")
            if bound != acts["units.sqlite"]:
                raise PackageError("identity.sqlite belongs to another units.sqlite")
    if component == "model":
        from tools import verify_model

        manifest = verify_model.manifest_for(model)
        space = vecstore.Space(manifest)
        compat["model_space"] = {
            "model": manifest["model"],
            "revision": manifest["revision"],
            "format": manifest["embedding"]["vectors_format"],
            "dim": manifest["embedding"]["dim"],
            "weights": vecstore.weights_digest(manifest),
            "tokenizer": manifest["files"]["tokenizer.json"]["sha256"],
            "space": space.hash,
            "space_name": space.name,
        }
    return compat


def _scope(release, component):
    sync = Path(release) / "sync.json"
    scope = {"source": Path(release).name}
    if component != "code" and sync.is_file():
        data = json.loads(sync.read_text(encoding="utf-8"))
        scope.update({k: data.get(k) for k in ("as_of", "selected", "by_kind")})
    return scope


def _licence(component):
    """licence, licence_status and provenance of a component (SOURCES.md)."""
    cat = json.loads(CATALOGUE.read_text(encoding="utf-8"))["components"]
    if component == "code":
        return {
            "licence": "MIT (LICENSE, pyproject.toml)",
            "licence_status": "verified",
            "provenance": "LexScope repository; sample from Lexifina (sample/README.md)",
        }
    comp = cat[component]
    licence = comp.get("licence")
    if comp.get("licence_from") == "model_manifest":
        from tools import verify_model

        licence = verify_model.load_manifest().get("licence")
    out = {
        "licence": licence,
        "licence_status": comp["licence_status"],
        "provenance": comp.get("provenance"),
    }
    cfg = project.load(ROOT)  # attribution has one source: tools/project.json (P05)
    if comp["licence_status"] == cfg["data_licence"]["status"]:
        out.update(project.data_licence(cfg))
    return out


def notice_files(component, version, created, scope, licence_status):
    """(path in package, bytes) of the LICENSES/ notices of one package.

    Generated blocks are rendered from tools/project.json at build time (P05)."""
    cfg = project.load(ROOT)
    facts = [
        f"# LICENSES · {component} {version}",
        "",
        f"- składnik (component): {component}",
        f"- wersja (version): {version}",
        f"- zbudowano (built): {created}",
        f"- wydanie źródłowe (source release): {scope.get('source') or 'unknown'}",
        f"- stan na dzień (as of): {scope.get('as_of') or 'unknown'}",
        f"- licence_status: {licence_status}",
        *(
            [f"- oznaczenie (attribution): {project.attribution(cfg)}"]
            if licence_status == cfg["data_licence"]["status"]
            else []
        ),
        "- pełna macierz składników (full matrix): SOURCES.md",
        "",
        "",
    ]
    try:
        out = [
            (
                f"{NOTICES}/{component}.md",
                "\n".join(facts).encode()
                + _rendered(ROOT / "licenses" / f"{component}.md", cfg),
            )
        ]
        out += [
            (f"{NOTICES}/{Path(rel).name}", _rendered(ROOT / rel, cfg))
            for rel in NOTICE_FILES[component]
        ]
    except OSError as e:
        raise PackageError(f"licence notice missing: {e}") from e
    return out


def _rendered(path, cfg):
    """Bytes of a notice file with its generated blocks rendered from cfg."""
    if path.suffix == ".txt" or path.name == "LICENSE":
        return path.read_bytes()  # licence texts stay verbatim
    return project.render(path.read_text(encoding="utf-8"), cfg).encode()


def measure(release, component, model=None, findings=None):
    """Sizes of the files a package would contain (stat only: no hashing or copying)."""
    files = release_files(release, component, model, findings)
    rows = [{"path": rel, "size": src.stat().st_size} for rel, src in files]
    return {
        "component": component,
        "source": str(release),
        "files": rows,
        "totals": {"files": len(rows), "bytes": sum(r["size"] for r in rows)},
        "note": "Measured by stat on the source release; no file was hashed or copied. "
        "An archive adds tar headers (512 B per file) and may compress.",
    }


def load_base(path):
    """Manifest of the previous package for a delta build (any readable package)."""
    source = open_source(path)
    try:
        source.layout()
        data = source.read(MANIFEST, MAX_META)
    finally:
        source.close()
    if data is None:
        raise PackageError(f"no {MANIFEST} in {path}")
    return json.loads(data), hashlib.sha256(data).hexdigest()


def build(
    release,
    component,
    out,
    version,
    sign_key=None,
    fmt="tar",
    model=None,
    base=None,
    created=None,
    findings=None,
    approvals=None,
):
    """Write one package from a release directory, which is only read.

    fmt: dir, tar, tar.gz or tar.xz. base: a previous package of the same component;
    files with the same SHA-256 are listed with from_base and not shipped (delta).
    findings, approvals: for the findings component only, a public findings file and its
    approval list; the file is copied aside and verified (closed schema, every row
    approved for its exact content and for these acts) before anything is written."""
    if component not in COMPONENTS:
        raise PackageError(f"unknown component {component}")
    if not VERSION.fullmatch(version):
        raise PackageError(f"invalid version {version!r}")
    release, out = Path(release).resolve(), Path(out)
    if out.exists():
        raise PackageError(f"{out} exists; packages are never overwritten")
    if component != "code" and out.resolve().is_relative_to(release):
        raise PackageError("write the package outside the source release")
    with contextlib.ExitStack() as stack:
        public = None
        if component == "findings":
            findings, public = _verified_findings(release, findings, approvals, stack)
        return _build(
            release, component, out, version, sign_key, fmt, model, base, created,
            findings, public,
        )  # fmt: skip


def _verified_findings(release, findings, approvals, stack):
    """A private copy of the public findings file, verified byte for byte as shipped."""
    import tempfile

    from tools import public_findings as pf

    if findings is None or approvals is None:
        raise Refused(NEEDS_PUBLIC)
    try:
        approved = pf.load_approvals(approvals)
        if Path(findings).is_symlink() or not Path(findings).is_file():
            raise pf.PublicFindingsError(f"{findings} is not a regular file")
        pf.no_sidecars(findings)
        work = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        copy = work / Path(findings).name  # named as given, in messages
        shutil.copyfile(findings, copy)
        info = pf.verify_db(copy, approved, _acts_digests(release), release)
    except pf.PublicFindingsError as e:
        raise Refused(f"findings: {e}") from e
    return copy, pf.package_compat(info)


def _build(
    release, component, out, version, sign_key, fmt, model, base, created, findings,
    public,
):  # fmt: skip
    files = release_files(release, component, model, findings)
    entries = []
    for rel, src in files:
        check_name(rel)
        entries.append(
            {"path": rel, "size": src.stat().st_size, "sha256": sha_file(src)}
        )
    base_info = None
    if base is not None:
        base_manifest, base_sha = load_base(base)
        if base_manifest.get("component") != component:
            raise PackageError("the base package is another component")
        known = {(f["sha256"], f["size"]) for f in base_manifest["files"]}
        for e in entries:
            if (e["sha256"], e["size"]) in known:
                e["from_base"] = True
        base_info = {"version": base_manifest["version"], "manifest_sha256": base_sha}
    created = created or now()
    scope = _scope(release, component)
    rights = _licence(component)
    notices = notice_files(component, version, created, scope, rights["licence_status"])
    manifest = {
        "schema": SCHEMA,
        "format": FORMAT,
        "component": component,
        "version": version,
        "created": created,
        "scope": scope,
        "counts": _counts(files, component),
        "files": entries,
        "totals": {
            "files": len(entries),
            "bytes": sum(e["size"] for e in entries),
            "shipped_bytes": sum(e["size"] for e in entries if not e.get("from_base")),
        },
        "compat": compat_for(release, component, files, model, public),
        "base": base_info,
        **rights,
        "notices": [
            {"path": p, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()}
            for p, b in notices
        ],
        "builder": {"tool": "tools/packages.py", "lexscope": _version()},
    }
    data = (json.dumps(manifest, indent=1, ensure_ascii=False) + "\n").encode()
    sig = sign(data, load_private_key(sign_key)) if sign_key else None
    shipped = [(e, src) for e, (_, src) in zip(entries, files, strict=True)]
    shipped = [(e, s) for e, s in shipped if not e.get("from_base")]
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    if fmt == "dir":
        tmp.mkdir()
        (tmp / MANIFEST).write_bytes(data)
        if sig:
            (tmp / SIGNATURE).write_bytes(sig)
        (tmp / NOTICES).mkdir()
        for p, b in notices:
            (tmp / p).write_bytes(b)
        for e, src in shipped:
            dest = tmp / PAYLOAD / e["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
    else:
        mode = {"tar": "w", "tar.gz": "w:gz", "tar.xz": "w:xz"}.get(fmt)
        if mode is None:
            raise PackageError(f"unknown format {fmt}")
        with tarfile.open(tmp, mode, format=tarfile.PAX_FORMAT) as tar:
            _add_bytes(tar, MANIFEST, data)
            if sig:
                _add_bytes(tar, SIGNATURE, sig)
            for p, b in notices:
                _add_bytes(tar, p, b)
            for e, src in shipped:
                info = _info(f"{PAYLOAD}/{e['path']}", e["size"])
                with src.open("rb") as f:
                    tar.addfile(info, f)
    winfs.replace(tmp, out)
    return {
        "package": str(out),
        "component": component,
        "version": version,
        "manifest_sha256": hashlib.sha256(data).hexdigest(),
        "signed": sig is not None,
        "files": len(entries),
        "shipped_files": len(shipped),
        "bytes": manifest["totals"]["bytes"],
        "shipped_bytes": manifest["totals"]["shipped_bytes"],
        "transfer_bytes": _tree_size(out),
    }


def _info(name, size):
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime, info.type = size, 0o644, 0, tarfile.REGTYPE
    return info


def _add_bytes(tar, name, data):
    import io

    tar.addfile(_info(name, len(data)), io.BytesIO(data))


def _tree_size(path):
    path = Path(path)
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _version():
    import tomllib

    with contextlib.suppress(OSError, KeyError, ValueError):
        return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
            "project"
        ]["version"]
    return None


# Store, staging, activation -----------------------------------------------------------


def store_dir(target):
    return Path(target) / "packages"


def installed_versions(target, component):
    """Installed versions of a component: {key: record}, oldest first."""
    folder = store_dir(target) / component
    out = {}
    if not folder.is_dir():
        return out
    for d in sorted(folder.iterdir()):
        rec = d / INSTALLED
        if d.is_dir() and rec.is_file():
            with contextlib.suppress(ValueError, OSError):
                out[d.name] = {
                    **json.loads(rec.read_text(encoding="utf-8")),
                    "dir": str(d),
                }
    return out


def reusable_files(target, component):
    """(sha256, size) -> path of files of installed versions (verified when installed)."""
    out = {}
    for rec in installed_versions(target, component).values():
        for f in rec["manifest"]["files"]:
            path = Path(rec["dir"]) / PAYLOAD / f["path"]
            if path.is_file() and path.stat().st_size == f["size"]:
                out.setdefault((f["sha256"], f["size"]), path)
    return out


def _clean_staging(store):
    """Leftovers of interrupted installs; called under the store lock only."""
    removed = []
    if store.is_dir():
        for d in store.iterdir():
            if d.name.startswith(".staging-") and d.is_dir() and not d.is_symlink():
                shutil.rmtree(d)
                removed.append(d.name)
    return removed


def _link(src, dest):
    from tools import pipeline

    return pipeline.link(src, dest)


def stage(pkg, staging, reuse, full=False, log=None):
    """Steps 4-6 into a fresh staging directory. Returns counters."""
    staging.mkdir(parents=True)
    payload = staging / PAYLOAD
    written = linked = 0
    order = {f"{PAYLOAD}/{f['path']}": f for f in pkg.shipped}
    for f in pkg.carried:  # delta: unchanged files come from an installed version
        src = reuse.get((f["sha256"], f["size"]))
        if src is None:
            raise Refused(
                f"delta package needs the base version {pkg.manifest['base']}: "
                f"{f['path']} is not installed"
            )
        dest = payload / f["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        _link(src, dest)
        linked += 1
    for name in pkg.source.order(order):
        f = order[name]
        dest = payload / f["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = reuse.get((f["sha256"], f["size"]))
        if src is not None:  # same bytes already installed: link, do not unpack
            _link(src, dest)
            linked += 1
            continue
        with pkg.source.open(name) as stream:
            stream_copy(stream, dest, f["size"], f["sha256"], f["path"])
        written += 1
        if log:
            log(f"unpacked {f['path']}")
    problems = check_staged(payload, pkg.manifest, full)
    if problems:
        raise Refused("integrity check failed: " + "; ".join(problems[:10]))
    (staging / NOTICES).mkdir()
    for n in pkg.notices:  # licence notices stay with the stored version (P05)
        with pkg.source.open(n["path"]) as stream:
            stream_copy(stream, staging / n["path"], n["size"], n["sha256"], n["path"])
    (staging / MANIFEST).write_bytes(pkg.manifest_bytes)
    record = {
        "schema": "lexscope-installed-1",
        "installed": now(),
        "manifest_sha256": pkg.manifest_sha,
        "signature": pkg.signature,
        "manifest": pkg.manifest,
    }
    (staging / INSTALLED).write_text(
        json.dumps(record, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    return {"written_files": written, "linked_files": linked}


def composition(release):
    """The package set of a composed release ({} for a release built by the pipeline)."""
    path = Path(release) / COMPOSED if release else None
    if path is None or not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))["components"]


def _requirements(target, chosen):
    """Drop strict dependants that no longer fit the acts; warn about loose ones."""
    warnings, dropped = [], []
    acts = chosen.get("acts")
    if acts is None:
        need = [c for c in chosen if c not in ("model",)]
        if need:
            raise Refused(f"install the acts package before {', '.join(need)}")
        return warnings, dropped
    acts_rec = json.loads(
        (Path(target) / acts["dir"] / INSTALLED).read_text(encoding="utf-8")
    )["manifest"]
    have = {f["path"]: f["sha256"] for f in acts_rec["files"]}
    for cid in list(chosen):
        if cid in ("acts", "model"):
            continue
        rec = json.loads(
            (Path(target) / chosen[cid]["dir"] / INSTALLED).read_text(encoding="utf-8")
        )
        want = rec["manifest"]["compat"].get("requires", {}).get("acts", {})
        bad = [k for k, v in want.items() if have.get(k) != v]
        if not bad:
            continue
        msg = (
            f"{cid} {chosen[cid]['version']} was built for other acts ({', '.join(bad)} "
            f"differ from acts {acts['version']})"
        )
        if cid in STRICT:
            dropped.append(cid)
            del chosen[cid]
            warnings.append(msg + f"; {cid} left out of the active set")
        else:
            warnings.append(msg)
    return warnings, dropped


def compose(target, chosen, name=None):
    """A release directory of hard links to the chosen package versions (staged, then
    renamed). Returns its path; an identical composition is reused. name: an explicit
    directory name (setup --repair composes afresh beside the damaged one)."""
    target = Path(target)
    name = name or "pkg-" + hashlib.sha256(canonical(chosen).encode()).hexdigest()[:16]
    final = target / "releases" / name
    if (final / COMPOSED).is_file() and composition(final) == chosen:
        return final, False
    if "findings" in chosen and not _public_entry(target, chosen["findings"]):
        raise Refused("findings in this set are not a verified public findings file")
    staging = store_dir(target) / f".staging-compose-{name}-{os.getpid()}"
    staging.mkdir(parents=True)
    claimed = {}
    for cid, entry in chosen.items():
        rec = json.loads(
            (target / entry["dir"] / INSTALLED).read_text(encoding="utf-8")
        )
        for f in rec["manifest"]["files"]:
            rel = f["path"]
            if rel in claimed:
                raise Refused(f"{rel} is in both {claimed[rel]} and {cid}")
            claimed[rel] = cid
            _link(target / entry["dir"] / PAYLOAD / f["path"], staging / rel)
        for n in rec["manifest"]["notices"]:  # LICENSES/<component>/<name>
            dest = staging / NOTICES / cid / Path(n["path"]).name
            dest.parent.mkdir(parents=True, exist_ok=True)
            _link(target / entry["dir"] / n["path"], dest)
    if "acts" in chosen and "lookup.sqlite" not in claimed:
        _link(local_lookup(target, chosen["acts"]), staging / "lookup.sqlite")
    (staging / COMPOSED).write_text(
        json.dumps(
            {"schema": "lexscope-composed-1", "created": now(), "components": chosen},
            indent=1,
        ),
        encoding="utf-8",
    )
    final.parent.mkdir(parents=True, exist_ok=True)
    if final.exists():  # an older, different composition under the same name
        raise PackageError(f"{final} exists and differs; remove it by hand")
    winfs.replace(staging, final)
    _fsync_dir(final.parent)
    return final, True


LOCAL = "local"  # files derived on this computer, beside an installed package version


def local_lookup(target, entry):
    """lookup.sqlite (FTS5) of an installed acts version, built here once and shared by
    every composition. Built in a fresh directory beside it and renamed into place, so an
    interrupted build leaves no partial index; the next run starts it again."""
    from tools import retrieval

    base = Path(target) / entry["dir"]
    done = base / LOCAL / "lookup.sqlite"
    if done.is_file():
        return done
    done.parent.mkdir(exist_ok=True)
    for old in done.parent.glob(".build-*"):  # leftovers of an interrupted build
        shutil.rmtree(old, ignore_errors=True)
    work = done.parent / f".build-{os.getpid()}"
    work.mkdir()
    from tools.progress import heartbeat, stderr

    stderr(
        "Przygotowuję wyszukiwanie tekstowe (jednorazowy spis słów FTS5, zwykle "
        "0,5–2 min)"
    )
    try:
        for name in ("units.sqlite", "acts.sqlite"):
            _link(base / PAYLOAD / name, work / name)
        with heartbeat("spis słów"):
            retrieval.index(work)
        winfs.replace(work / "lookup.sqlite", done)
        _fsync_dir(done.parent)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return done


def _record(target, entry):
    return json.loads(
        (Path(target) / entry["dir"] / INSTALLED).read_text(encoding="utf-8")
    )["manifest"]


def lookup_fits(lookup_manifest, acts_manifest):
    """Whether a lookup package belongs to these acts and to this code's format."""
    from tools import retrieval

    have = {f["path"]: f["sha256"] for f in acts_manifest["files"]}
    compat = lookup_manifest.get("compat") or {}
    want = compat.get("requires", {}).get("acts", {})
    return (
        compat.get("lookup", {}).get("format") == retrieval.LOOKUP_FORMAT
        and bool(want)
        and all(have.get(k) == v for k, v in want.items())
    )


def pick_lookup(target, chosen):
    """B03: the prebuilt lookup for the chosen acts: the chosen one when it fits, else the
    newest stored version that fits, else none (compose builds it locally)."""
    if "acts" not in chosen:
        return None
    acts = _record(target, chosen["acts"])
    if "lookup" in chosen:
        try:
            if lookup_fits(_record(target, chosen["lookup"]), acts):
                return chosen["lookup"]
        except (OSError, ValueError, KeyError):
            pass
        del chosen["lookup"]
    stored = installed_versions(target, "lookup")
    for key in sorted(stored, key=lambda k: stored[k]["manifest"]["created"])[::-1]:
        rec = stored[key]
        if lookup_fits(rec["manifest"], acts):
            chosen["lookup"] = {
                "version": rec["manifest"]["version"],
                "manifest_sha256": rec["manifest_sha256"],
                "created": rec["manifest"]["created"],
                "dir": Path(rec["dir"]).relative_to(Path(target)).as_posix(),
            }
            return chosen["lookup"]
    return None


def _public_entry(target, entry):
    """Whether an installed findings version was built from a public findings file."""
    from tools import public_findings

    try:
        rec = json.loads(
            (Path(target) / entry["dir"] / INSTALLED).read_text(encoding="utf-8")
        )
        want = rec["manifest"]["compat"].get("public_findings") or {}
    except (OSError, ValueError, KeyError, AttributeError):
        return False
    return want.get("schema") == public_findings.SCHEMA


def _open_check(release):
    """The same Explorer as CLI, web and MCP must open the release (no model)."""
    from tools.explorer import Explorer

    try:
        Explorer(release)
    except (ValueError, OSError, sqlite3.Error) as e:
        raise Refused(f"the composed release does not open: {e}") from e


def check_expected(pkg, expect):
    """S10: the package must be the one a verified release manifest lists (its exact
    manifest bytes and signing key). Checked right after the signature, before staging."""
    if not expect:
        return
    if pkg.component != expect.get("component", pkg.component):
        raise Refused(
            f"the release lists {expect['component']}, the package is {pkg.component}"
        )
    if pkg.manifest_sha != expect["manifest_sha256"]:
        raise Refused(
            f"{pkg.component}: package manifest {pkg.manifest_sha[:12]} differs from "
            f"the release manifest ({expect['manifest_sha256'][:12]}): package swapped"
        )
    kid = (pkg.signature or {}).get("key_id")
    if expect.get("key_id") and kid != expect["key_id"]:
        raise Refused(
            f"{pkg.component}: signed by key {kid}, the release names {expect['key_id']}"
        )


def install(
    path, target, trust, full=False, allow_downgrade=False, log=None, expect=None
):
    """Verify, stage, store, compose and activate one package. Idempotent.

    expect: {component, manifest_sha256, key_id} from a verified release manifest."""
    from tools import pipeline

    target = Path(target).absolute()
    store = store_dir(target)
    store.mkdir(parents=True, exist_ok=True)
    marker = target / "releases" / "ACTIVE"
    report = {"target": str(target)}
    with pipeline.Lock(store / ".lock", f"Package store {store}"):
        report["removed_staging"] = _clean_staging(store)
        pkg = inspect(path, trust)
        try:
            check_expected(pkg, expect)
            cid = pkg.component
            report.update(
                component=cid,
                version=pkg.version,
                manifest_sha256=pkg.manifest_sha,
                signature=pkg.signature,
            )
            final = store / cid / pkg.key
            rec = final / INSTALLED
            if rec.is_file() and json.loads(rec.read_text(encoding="utf-8"))[
                "manifest_sha256"
            ] == (pkg.manifest_sha):
                report.update(stored="already", written_files=0, linked_files=0)
            else:
                reuse = reusable_files(target, cid)
                need = sum(
                    f["size"]
                    for f in pkg.shipped
                    if (f["sha256"], f["size"]) not in reuse
                )
                free = shutil.disk_usage(store).free
                if need * 1.02 + 16 * 1024 * 1024 > free:
                    raise Refused(f"not enough space: {need} bytes needed, {free} free")
                staging = store / f".staging-{cid}-{pkg.key}-{os.getpid()}"
                try:
                    counts = stage(pkg, staging, reuse, full, log)
                    final.parent.mkdir(parents=True, exist_ok=True)
                    winfs.replace(staging, final)
                    _fsync_dir(final.parent)
                except BaseException:
                    shutil.rmtree(staging, ignore_errors=True)
                    raise
                report.update(stored="new", **counts)
        finally:
            pkg.close()
        report["dir"] = str(final)
        if COMPONENTS[cid]["mount"] is None:
            report.update(
                activated=False,
                note="Stored only: running Lexscope from a code package is planned (N07).",
            )
            return report
        with pipeline.Lock(
            marker.parent / f".{marker.name}.lock", f"Active marker {marker}"
        ):
            current = pipeline.active(marker)
            chosen = dict(composition(current))
            old = chosen.get(cid)
            entry = {
                "version": pkg.version,
                "manifest_sha256": pkg.manifest_sha,
                "created": pkg.manifest["created"],
                "dir": final.relative_to(target).as_posix(),
            }
            if "acts" not in chosen and cid == "model":
                report.update(
                    activated=False,
                    note="Model stored; it becomes active with an acts package.",
                )
                return report
            if cid == "lookup" and (
                "acts" not in chosen
                or not lookup_fits(pkg.manifest, _record(target, chosen["acts"]))
            ):
                report.update(
                    activated=False,
                    note="Text index stored; it becomes active with the acts it was "
                    "built for (B03).",
                )
                return report
            if old and old["created"] > entry["created"] and not allow_downgrade:
                raise Refused(
                    f"{cid} {pkg.version} is older than the active {old['version']}: "
                    "use --allow-downgrade or package rollback"
                )
            chosen[cid] = entry
            pick_lookup(target, chosen)  # B03: prebuilt index when it fits the acts
            if cid == "findings" and not _public_entry(target, entry):
                raise Refused(
                    "findings package without a verified public findings file"
                )
            warnings, dropped = _requirements(target, chosen)
            # An older installed working findings file never stays in a new active set.
            if "findings" in chosen and not _public_entry(target, chosen["findings"]):
                del chosen["findings"]
                dropped.append("findings")
                warnings.append(
                    "the active findings were not a verified public findings file; "
                    "left out of the active set"
                )
            report.update(warnings=warnings, dropped=dropped)
            if current and chosen == composition(current):
                report.update(activated=False, active=str(current), changed=False)
                return report
            release, created = compose(target, chosen)
            if created:
                try:
                    _open_check(release)
                except Refused:
                    shutil.rmtree(release)
                    raise
            if current == release.resolve():
                report.update(activated=False, active=str(release), changed=False)
                return report
            pipeline.write_marker(marker, release, "package-install", current)
            report.update(
                activated=True,
                changed=True,
                active=str(release),
                previous=str(current) if current else None,
            )
    return report


def rollback(target, to=None):
    from tools import pipeline

    marker = Path(target).absolute() / "releases" / "ACTIVE"
    if to is not None and Path(to).name == str(to) and (marker.parent / to).is_dir():
        to = marker.parent / to  # a bare name as written in releases/ACTIVE
    try:
        return pipeline.rollback(marker, to)
    except pipeline.PipelineError as e:
        raise PackageError(str(e)) from e


def status(target):
    from tools import pipeline

    target = Path(target).absolute()
    current = pipeline.active(target / "releases" / "ACTIVE")
    store = store_dir(target)
    comps = {}
    for cid in COMPONENTS:
        versions = installed_versions(target, cid)
        if versions:
            comps[cid] = [
                {
                    "key": k,
                    "version": r["manifest"]["version"],
                    "created": r["manifest"]["created"],
                    "bytes": r["manifest"]["totals"]["bytes"],
                    "signature": r["signature"]["status"],
                }
                for k, r in versions.items()
            ]
    return {
        "target": str(target),
        "active_release": str(current) if current else None,
        "active_packages": composition(current),
        "active_is_package_composition": bool(composition(current)),
        "store": comps,
        "staging_leftovers": sorted(d.name for d in store.glob(".staging-*"))
        if store.is_dir()
        else [],
    }


def describe(path, trust=None):
    """Sizes and identity of a local package for setup --dry-run (no extraction).

    The signature is checked against the configured keys; an untrusted package is
    described with its status, never installed."""
    trust = trust or Trust.from_config()
    source = open_source(path)
    try:
        layout = source.layout()
        data = source.read(MANIFEST, MAX_META)
        if data is None:
            raise Refused(f"no {MANIFEST} in package")
        try:
            sig = trust.verify(data, source.read(SIGNATURE, 64 * 1024))["status"]
        except Refused as e:
            sig = f"refused: {e}"
        manifest = validate_manifest(json.loads(data))
        transfer = source.transfer_bytes()
        if transfer is None:
            transfer = sum(layout.values())
    finally:
        source.close()
    unpacked = manifest["totals"]["bytes"]
    return {
        "path": str(path),
        "component": manifest["component"],
        "version": manifest["version"],
        "created": manifest["created"],
        "manifest_sha256": hashlib.sha256(data).hexdigest(),
        "signature": sig,
        "transfer_bytes": transfer,
        "unpacked_bytes": unpacked,
        # the new version is unpacked beside the kept old one; composition is hard links
        "peak_update_bytes": manifest["totals"].get("shipped_bytes", unpacked),
    }


# CLI ---------------------------------------------------------------------------------


def options(p):
    sub = p.add_subparsers(dest="package_cmd", required=True)
    b = sub.add_parser("build", help="package one component of a release (read-only)")
    b.add_argument("source", type=Path, help="release directory (code: repository)")
    b.add_argument("--component", required=True, choices=tuple(COMPONENTS))
    b.add_argument("--version", dest="package_version")
    b.add_argument("--out", type=Path)
    b.add_argument(
        "--format", choices=("tar", "tar.gz", "tar.xz", "dir"), default="tar"
    )
    b.add_argument("--model-dir", type=Path, help="model folder (model, vectors)")
    b.add_argument("--sign-key", type=Path, help="Ed25519 private key, PEM")
    b.add_argument("--unsigned", action="store_true", help="write no signature")
    b.add_argument(
        "--base", type=Path, help="previous package: ship changed files only"
    )
    b.add_argument(
        "--dry-run", action="store_true", help="sizes only, nothing hashed or written"
    )
    b.add_argument(
        "--public-findings",
        type=Path,
        help="findings: public file from tools.public_findings build (never the release's findings.sqlite)",
    )
    b.add_argument(
        "--approvals", type=Path, help="findings: approval list of the public file"
    )
    for name, text in (
        ("verify", "check signature, paths and SHA-256 (writes nothing)"),
        ("install", "verify, unpack to staging, check SQLite, activate atomically"),
    ):
        q = sub.add_parser(name, help=text)
        q.add_argument("package", type=Path)
        q.add_argument(
            "--dev", action="store_true", help="allow dev keys (not production)"
        )
        q.add_argument("--dev-trust-key", action="append", default=[], metavar="KEY")
        q.add_argument("--dev-allow-unsigned", action="store_true")
        if name == "install":
            q.add_argument("--target", type=Path, help="data directory (default data/)")
            q.add_argument(
                "--integrity-check",
                action="store_true",
                help="PRAGMA integrity_check instead of quick_check",
            )
            q.add_argument("--allow-downgrade", action="store_true")
    s = sub.add_parser("status", help="installed packages and the active set")
    s.add_argument("--target", type=Path)
    r = sub.add_parser("rollback", help="back to the previous active release")
    r.add_argument("--target", type=Path)
    r.add_argument("--to", type=Path)
    sub.add_parser("sources", help="how each package is rebuilt from sources")
    m = sub.add_parser(
        "release-manifest",
        help="signed lexscope-release.json for a folder of packages (reads only, S10)",
    )
    m.add_argument("--packages", type=Path, required=True, help="folder of packages")
    m.add_argument("--version", dest="release_version", required=True)
    m.add_argument("--tag", help="GitHub release tag (default v<version>)")
    m.add_argument("--sign-key", type=Path, required=True, help="Ed25519 key, PEM")
    m.add_argument("--out", type=Path, required=True, help="folder for the manifest")
    m.add_argument(
        "--min-code-version", help="oldest LexScope code that installs this release"
    )
    m.add_argument(
        "--source-zip",
        type=Path,
        help="lexscope-<version>-source.zip in the packages folder: listed with its "
        "SHA-256 and tree digest (B06)",
    )
    z = sub.add_parser(
        "source-zip", help="deterministic source ZIP of a clean code tree (B06)"
    )
    z.add_argument("source", type=Path, help="clean code tree (release export)")
    z.add_argument("--version", dest="release_version", required=True)
    z.add_argument("--out", type=Path, required=True)
    sv = sub.add_parser(
        "source-verify",
        help="this code folder and a source ZIP against the signed release (B06)",
    )
    where = sv.add_mutually_exclusive_group(required=True)
    where.add_argument("--release-dir", type=Path, help="folder with the manifest")
    where.add_argument("--release-tag", help="read the manifest from GitHub Releases")
    sv.add_argument("--zip", type=Path, help="the downloaded source ZIP")
    sv.add_argument("--no-code", action="store_true", help="skip this code folder")
    sv.add_argument(
        "--dev", action="store_true", help="allow dev keys (not production)"
    )
    sv.add_argument("--dev-trust-key", action="append", default=[], metavar="KEY")
    k = sub.add_parser(
        "public-key",
        help="key id and public half of an Ed25519 key for tools/package_keys.json",
    )
    k.add_argument("--sign-key", type=Path, required=True, help="Ed25519 key, PEM")
    v = sub.add_parser(
        "release-verify",
        help="check a release folder: manifest signature, every package file (S10)",
    )
    v.add_argument("folder", type=Path)
    v.add_argument("--dev", action="store_true", help="allow dev keys (not production)")
    v.add_argument("--dev-trust-key", action="append", default=[], metavar="KEY")
    for q in sub.choices.values():
        q.add_argument("--json", action="store_true", help="one JSON object on stdout")


def main(a):
    as_json = a.json
    target = Path(getattr(a, "target", None) or ROOT / "data").absolute()
    cmd = a.package_cmd
    try:
        if cmd == "build":
            if a.dry_run:
                result = measure(a.source, a.component, a.model_dir, a.public_findings)
            else:
                if not a.package_version or not a.out:
                    return _emit(
                        cmd,
                        "usage",
                        {"error": "--version and --out are required"},
                        as_json,
                    )
                if bool(a.sign_key) == bool(a.unsigned):
                    return _emit(
                        cmd,
                        "usage",
                        {"error": "give --sign-key or --unsigned"},
                        as_json,
                    )
                result = build(
                    a.source,
                    a.component,
                    a.out,
                    a.package_version,
                    a.sign_key,
                    a.format,
                    a.model_dir,
                    a.base,
                    findings=a.public_findings,
                    approvals=a.approvals,
                )
        elif cmd in ("verify", "install"):
            trust = Trust.from_config(a.dev, a.dev_trust_key, a.dev_allow_unsigned)
            if cmd == "verify":
                pkg = inspect(a.package, trust)
                try:
                    n = verify_payload(pkg)
                    result = {
                        "component": pkg.component,
                        "version": pkg.version,
                        "signature": pkg.signature,
                        "manifest_sha256": pkg.manifest_sha,
                        "verified_files": n,
                        "from_base_files": len(pkg.carried),
                        "note": "SQLite integrity is checked by install, in staging.",
                    }
                finally:
                    pkg.close()
            else:
                result = install(
                    a.package,
                    target,
                    trust,
                    a.integrity_check,
                    a.allow_downgrade,
                    log=lambda m: print(m, file=sys.stderr),
                )
        elif cmd == "public-key":
            raw = public_bytes(load_private_key(a.sign_key))
            result = {
                "key_id": key_id(raw),
                "public_key": raw.hex(),
                "configured": key_id(raw) in configured_keys(),
                "note": "Only this public half goes into tools/package_keys.json.",
            }
        elif cmd in (
            "release-manifest",
            "release-verify",
            "source-zip",
            "source-verify",
        ):
            from tools import release_dist

            result = release_dist.cli(a)
        elif cmd == "status":
            result = status(target)
        elif cmd == "rollback":
            result = rollback(target, a.to)
        else:
            result = {"rebuild": REBUILD}
    except Refused as e:
        return _emit(cmd, "refused", {"error": str(e)}, as_json)
    except (PackageError, OSError, ValueError, sqlite3.Error) as e:
        return _emit(cmd, "error", {"error": str(e)}, as_json)
    return _emit(cmd, "ok", result, as_json)


def _emit(cmd, status_name, body, as_json):
    out = {
        "schema": "lexscope-package-cli-1",
        "command": cmd,
        "status": status_name,
        **body,
    }
    if as_json or status_name == "ok":
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"{status_name}: {body.get('error')}", file=sys.stderr)
    return EXIT[status_name]
