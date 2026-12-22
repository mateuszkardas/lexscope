"""Release manifest and installation from a release folder or GitHub Releases (S10).

python lexscope.py package release-manifest --packages DIR --version 0.1.0-beta.1 \
    --sign-key KEY.pem --out DIR
python lexscope.py package release-verify DIR [--dev --dev-trust-key HEX]
python lexscope.py setup --target T --profile basic --package-dir DIR            # local
python lexscope.py setup --target T --profile basic --release-tag v0.1.0-beta.1 \
    [--release-download]                                                         # GitHub

A data release is a folder (or the assets of one GitHub release) with:

lexscope-release.json   manifest lexscope-release-1, signed byte for byte
lexscope-release.sig    {schema: lexscope-release-sig-1, algorithm: ed25519, key_id, signature}
<package files>         the signed packages it lists (tools/packages.py)

The signature covers b"lexscope-release-1\\n" + the manifest bytes (another context than
packages, so neither signature verifies as the other). The manifest names, for every
component, the package file, its size and SHA-256, the SHA-256 of the package's own
manifest and the key id. "signing" is "dev" until a production key is published in
tools/package_keys.json; setup prints a warning for such test artefacts.

Verification order (each step before anything relies on it):
1. manifest and signature fetched with size caps (GitHub: only from the URL derived from
   tools/project.json, redirects only to GitHub's own hosts);
2. Ed25519 signature of the exact manifest bytes, before parsing (packages.Trust: the
   configured keys, dev keys only with --dev --dev-trust-key);
3. schema, the tag asked for, the repository of tools/project.json, the signing label
   against the key (a dev key never passes as "production"), the code version needed;
4. each package file: exact size (download stops at it), then SHA-256 of the whole file
   before it is used (a mismatch deletes the download and refuses);
5. before the first package is installed, setup checks the signature of every package
   and its manifest against the release entry (check_packages, packages.check_expected),
   so a refused package activates nothing; packages.install repeats that check before
   staging, then the usual package checks, and only then activates.

No network without --release-tag, never with --offline. Base URLs are built only from
repository_url in tools/project.json; tests replace the origin through TEST_ORIGIN.

Source (B06). GitHub builds "Source code (zip)" on request; its bytes are not part of the
release and cannot be hashed in advance. The release therefore carries its own ZIP of the
same tree, lexscope-<version>-source.zip (deterministic: sorted names, fixed times, one
top folder lexscope-<version>/), and the signed manifest names it under "source": file,
size, SHA-256 and a tree digest (SHA-256 over "<sha256>  <path>" lines of every file,
sorted, without .git, .venv, data/ and __pycache__). The ZIP's SHA-256 can be compared
with the manifest before anything is unpacked; after the bootstrap

    python lexscope.py package source-verify --release-dir DIR [--zip FILE] \
        [--dev --dev-trust-key HEX]

checks the manifest signature, the ZIP (SHA-256, or the tree digest for GitHub's own
ZIP) and the unpacked code folder against the tree digest.

    python lexscope.py package source-zip SRC --version V --out FILE
"""

import hashlib
import http.client
import json
import os
import re
import shutil
import stat
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

from tools import packages as pk
from tools import pipeline, project, winfs

SCHEMA = "lexscope-release-1"
FORMAT = 1
MANIFEST = "lexscope-release.json"
SIGNATURE = "lexscope-release.sig"
SIG_SCHEMA = "lexscope-release-sig-1"
SIGN_CONTEXT = b"lexscope-release-1\n"
MAX_MANIFEST = 1024 * 1024
MAX_SIG = 64 * 1024
MAX_PACKAGE = 64 * 1024**3
SIGNING = ("dev", "production")
# Components a data release may carry. The model is never redistributed (S08: producer
# download) and code travels as git or ZIP.
RELEASE_COMPONENTS = ("acts", "lookup", "findings", "history", "vectors")
ARCHIVES = (".tar", ".tar.gz", ".tgz", ".tar.xz")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
REPO = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]{1,100})/([A-Za-z0-9_.-]{1,100})"
)
GITHUB = "https://github.com"
# github.com answers a release asset with a redirect to its object storage. Only these
# hosts (https) are followed: github.com, the older objects.githubusercontent.com and
# release-assets.githubusercontent.com used for release assets since 2025.
GITHUB_HOSTS = (
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)
MAX_REDIRECTS = 5
TIMEOUT = 60
CHUNK = 1 << 20
DOWNLOADS = Path("downloads") / "releases"
TEST_ORIGIN = None  # tests only: "http://127.0.0.1:PORT" instead of https://github.com
# Release candidates before publication (U10/U11): a local mirror with the same paths as
# github.com, e.g. http://10.0.2.2:8765 from a QEMU guest. The dev key pin still applies.
ORIGIN_ENV = "LEXSCOPE_RELEASE_ORIGIN"


def override():
    """TEST_ORIGIN or the LEXSCOPE_RELEASE_ORIGIN mirror, None for GitHub."""
    import os

    value = TEST_ORIGIN or os.environ.get(ORIGIN_ENV, "").strip()
    return value.rstrip("/") or None


class ReleaseError(pk.PackageError):
    """The release could not be read now. code names the case, exit the setup exit."""

    def __init__(self, message, code="release_error", exit_name="error"):
        super().__init__(message)
        self.code, self.exit_name = code, exit_name


class ReleaseRefused(pk.Refused):
    """The release or one of its files failed verification; nothing is activated."""

    code, exit_name = "release_refused", "integrity"


# Versions --------------------------------------------------------------------------------


def _numeric(version):
    """(major, minor, patch) of a version string, enough to compare code versions."""
    m = re.match(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(version or ""))
    return tuple(int(x or 0) for x in m.groups()) if m else None


def code_version():
    return pk._version()


# Manifest --------------------------------------------------------------------------------


def repository():
    """(owner, repo, url) from tools/project.json; the only source of the address."""
    url = project.load()["repository_url"].rstrip("/")
    m = REPO.fullmatch(url)
    if not m:
        raise ReleaseError(
            f"repository_url in tools/project.json is not a GitHub repository: {url}",
            "repository_url",
        )
    return m[1], m[2], url


def url_template():
    """Generic asset URL of the project's releases (shown by the setup catalogue)."""
    return repository()[2] + "/releases/download/{tag}/{file}"


def validate(m):
    """Schema checks of a manifest whose signature has already been verified."""
    if not isinstance(m, dict) or m.get("schema") != SCHEMA:
        raise ReleaseRefused(f"not a {SCHEMA} manifest")
    if not isinstance(m.get("format"), int) or m["format"] > FORMAT:
        raise ReleaseRefused(
            f"release format {m.get('format')!r} is newer than {FORMAT}: update LexScope"
        )
    for key, rx in (("version", pk.VERSION), ("tag", TAG)):
        if not isinstance(m.get(key), str) or not rx.fullmatch(m[key]):
            raise ReleaseRefused(f"invalid {key} {m.get(key)!r}")
    if m.get("signing") not in SIGNING:
        raise ReleaseRefused(f"invalid signing label {m.get('signing')!r}")
    if not isinstance(m.get("key_id"), str):
        raise ReleaseRefused("manifest names no key_id")
    comps = m.get("components")
    if not isinstance(comps, dict) or not comps:
        raise ReleaseRefused("release lists no components")
    seen = set()
    for cid, c in comps.items():
        if cid not in RELEASE_COMPONENTS:
            raise ReleaseRefused(f"component {cid!r} cannot be part of a data release")
        if not isinstance(c, dict):
            raise ReleaseRefused(f"invalid entry of {cid}")
        name = c.get("file")
        if (
            not isinstance(name, str)
            or not FILE.fullmatch(name)
            or not name.endswith(ARCHIVES)
            or name in (MANIFEST, SIGNATURE)
            or name.casefold() in seen
        ):
            raise ReleaseRefused(f"invalid or duplicate file name {name!r}")
        seen.add(name.casefold())
        if not isinstance(c.get("size"), int) or not 0 < c["size"] <= MAX_PACKAGE:
            raise ReleaseRefused(f"invalid size of {name}")
        for key in ("sha256", "manifest_sha256"):
            if not isinstance(c.get(key), str) or not pk.SHA.fullmatch(c[key]):
                raise ReleaseRefused(f"invalid {key} of {name}")
        if c.get("key_id") != m["key_id"]:
            raise ReleaseRefused(f"{name} names another key than the release")
        for key in ("unpacked_bytes", "shipped_bytes"):
            if not isinstance(c.get(key), int) or c[key] < 0:
                raise ReleaseRefused(f"invalid {key} of {name}")
    sets = m.get("semantic", {})
    if not isinstance(sets, dict):
        raise ReleaseRefused("invalid semantic section")
    from tools import semantic

    for set_name, entry in sets.items():  # B04: optional Qwen sets, parts <= 1 GiB
        try:
            semantic.validate_set(set_name, entry)
        except semantic.SemanticRefused as e:
            raise ReleaseRefused(str(e)) from e
        for _, _, part in semantic.parts_of(entry):
            if part["file"].casefold() in seen or part["file"] in (MANIFEST, SIGNATURE):
                raise ReleaseRefused(f"duplicate file name {part['file']!r}")
            seen.add(part["file"].casefold())
    return m


def accept(manifest_bytes, sig_bytes, trust, tag=None):
    """Steps 2-3: signature before parsing, schema, tag, repository, signing, code.

    Returns {manifest, manifest_sha256, signature, warnings}."""
    signature = trust.verify(
        manifest_bytes,
        sig_bytes,
        SIG_SCHEMA,
        SIGN_CONTEXT,
        what="release manifest",
        sig_name=SIGNATURE,
    )
    try:
        m = json.loads(manifest_bytes)
    except ValueError as e:
        raise ReleaseRefused(f"release manifest is not JSON: {e}") from e
    validate(m)
    if signature.get("key_id") not in (None, m["key_id"]):
        raise ReleaseRefused(
            "the release manifest names another key than its signature"
        )
    if tag is not None and m["tag"] != tag:
        raise ReleaseRefused(
            f"the manifest is for tag {m['tag']}, asked for {tag}: swapped manifest"
        )
    repo = repository()[2]
    if (m.get("project") or {}).get("repository_url", "").rstrip("/") != repo:
        raise ReleaseRefused(
            "the release belongs to another repository than tools/project.json"
        )
    if m["signing"] == "production" and signature["status"] != "verified":
        raise ReleaseRefused(
            "the manifest says production, but it is signed by a dev key or unsigned"
        )
    need, have = (
        _numeric((m.get("code") or {}).get("min_version")),
        _numeric(code_version()),
    )
    if need and have and need > have:
        raise ReleaseRefused(
            f"the release needs LexScope {m['code']['min_version']} or newer, this is "
            f"{code_version()}: update the code first"
        )
    warnings = []
    if m["signing"] == "dev" or signature["status"] != "verified":
        warnings.append(
            {
                "code": "release_dev_signed",
                "message": f"Wydanie {m['version']} jest TESTOWE: podpisane kluczem "
                "deweloperskim, nie kluczem produkcyjnym LexScope "
                f"(signing: {m['signing']}, podpis: {signature['status']}).",
                "hint": "Używaj go tylko do testów. Wydanie produkcyjne ma signing: production i podpis kluczem z tools/package_keys.json (PACKAGES.md).",
            }
        )
    return {
        "manifest": m,
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "signature": signature,
        "warnings": warnings,
    }


def _read_capped(path, cap):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        return None
    if path.stat().st_size > cap:
        raise ReleaseRefused(f"{path.name} is larger than {cap} bytes")
    return path.read_bytes()


def is_release_dir(folder):
    return (Path(folder) / MANIFEST).is_file()


def open_local(folder, trust):
    """A release folder: verified manifest, the folder and the origin."""
    folder = Path(folder).absolute()
    data = _read_capped(folder / MANIFEST, MAX_MANIFEST)
    if data is None:
        raise ReleaseError(f"no {MANIFEST} in {folder}", "release_not_found")
    rel = accept(data, _read_capped(folder / SIGNATURE, MAX_SIG), trust)
    rel.update(dir=str(folder), origin="local_dir", tag=rel["manifest"]["tag"])
    return rel


def entries(rel, components=None):
    comps = rel["manifest"]["components"]
    return {c: comps[c] for c in comps if components is None or c in components}


def path_of(rel, cid):
    return Path(rel["dir"]) / rel["manifest"]["components"][cid]["file"]


def expect_of(rel, cid):
    c = rel["manifest"]["components"][cid]
    return {
        "component": cid,
        "manifest_sha256": c["manifest_sha256"],
        "key_id": c["key_id"],
    }


def check_packages(rel, components, trust):
    """Step 5 for every listed package before the first is installed: its signature
    (trust) and its manifest and key against the release entry. Each package switches
    ACTIVE on its own, so without this a release whose second package is refused would
    leave the first one active (S10 rehearsal)."""
    for cid in entries(rel, components):
        pkg = pk.inspect(path_of(rel, cid), trust)
        try:
            pk.check_expected(pkg, expect_of(rel, cid))
        finally:
            pkg.close()


def check_files(rel, components=None, hashes=True):
    """Step 4 for files on disk: exact size, then SHA-256 of the whole file."""
    out = {}
    for cid, c in entries(rel, components).items():
        path = path_of(rel, cid)
        if path.is_symlink() or not path.is_file():
            raise ReleaseError(
                f"{c['file']} listed by the release is missing in {rel['dir']}",
                "release_file_missing",
                "blocked",
            )
        if path.stat().st_size != c["size"]:
            raise ReleaseRefused(
                f"{c['file']} has {path.stat().st_size} bytes, the release says {c['size']}"
            )
        if hashes and pk.sha_file(path) != c["sha256"]:
            raise ReleaseRefused(
                f"{c['file']}: SHA-256 differs from the release manifest"
            )
        out[cid] = str(path)
    return out


# GitHub Releases -------------------------------------------------------------------------


def origin():
    return (override() or GITHUB).rstrip("/")


def asset_url(tag, name):
    owner, repo, _ = repository()
    return (
        f"{origin()}/{quote(owner)}/{quote(repo)}/releases/download/"
        f"{quote(tag)}/{quote(name)}"
    )


def allowed_hosts():
    o = override()
    return (urlsplit(o).hostname,) if o else GITHUB_HOSTS


def _allowed(url):
    u = urlsplit(url)
    o = override()
    if o:
        t = urlsplit(o)
        return (u.scheme, u.hostname, u.port) == (t.scheme, t.hostname, t.port)
    return u.scheme == "https" and (u.hostname or "").lower() in GITHUB_HOSTS


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed(newurl):
            raise ReleaseRefused(
                f"redirect outside GitHub refused: {urlsplit(newurl).hostname}"
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def opener():
    return urllib.request.build_opener(_Redirects())


def _network_error(tag, name, e):
    if isinstance(e, ReleaseRefused):
        return e
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 404:
            return ReleaseError(
                f"Wydanie {tag} nie istnieje w {repository()[2]} albo nie ma pliku "
                f"{name} (HTTP 404). Sprawdź tag na stronie Releases.",
                "release_not_found",
                "blocked",
            )
        return ReleaseError(
            f"{name}: HTTP {e.code} z GitHub Releases. Spróbuj później.",
            "release_http_error",
        )
    return ReleaseError(
        f"Brak połączenia z GitHub ({type(e).__name__}: {e}). Sprawdź sieć; "
        "pobrane części zostają, to samo polecenie wznowi transfer.",
        "network_unavailable",
    )


def _network():
    return pipeline.network_policy(allowed_hosts())


def fetch_small(tag, name, cap, open_=None):
    """A small release asset (manifest, signature) with a size cap, or None on 404 of
    the signature (reported by the signature check)."""
    url = asset_url(tag, name)
    req = urllib.request.Request(
        url, headers={"User-Agent": "lexscope-setup", "Accept-Encoding": "identity"}
    )
    try:
        with _network(), (open_ or opener().open)(req, timeout=TIMEOUT) as r:
            data = r.read(cap + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404 and name == SIGNATURE:
            return None
        raise _network_error(tag, name, e) from e
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        raise _network_error(tag, name, e) from e
    except pipeline.NetworkBlocked as e:
        raise ReleaseError(str(e), "network_blocked") from e
    if len(data) > cap:
        raise ReleaseRefused(f"{name} is larger than {cap} bytes")
    return data


def open_remote(tag, trust, target):
    """Steps 1-3 for a GitHub release: manifest and signature only (a few KB)."""
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        raise ReleaseError(f"invalid release tag {tag!r}", "usage", "usage")
    data = fetch_small(tag, MANIFEST, MAX_MANIFEST)
    sig = fetch_small(tag, SIGNATURE, MAX_SIG)
    rel = accept(data, sig, trust, tag)
    rel.update(
        dir=str(Path(target).absolute() / DOWNLOADS / tag),
        origin="github_release",
        tag=tag,
        base_url=asset_url(tag, "").rstrip("/") + "/",
        manifest_bytes=data,
        sig_bytes=sig,
    )
    return rel


def download_file(url, final, size, sha, log=print):
    """One asset into final via final.<sha12>.part with HTTP Range resume.

    Returns downloaded|resumed|present. The part is named after the expected hash, so a
    changed release never continues another file's bytes."""
    final = Path(final)
    if final.is_file() and final.stat().st_size == size and pk.sha_file(final) == sha:
        return "present"
    part = final.with_name(f"{final.name}.{sha[:12]}.part")
    have = part.stat().st_size if part.is_file() else 0
    if have > size:
        part.unlink()
        have = 0
    how = "resumed" if have else "downloaded"
    if have < size:
        headers = {"User-Agent": "lexscope-setup", "Accept-Encoding": "identity"}
        if have:
            headers["Range"] = f"bytes={have}-"
        req = urllib.request.Request(url, headers=headers)
        try:
            with _network(), opener().open(req, timeout=TIMEOUT) as r:
                mode = "ab"
                if r.status == 206:
                    rng = r.headers.get("Content-Range", "")
                    if not rng.startswith(f"bytes {have}-"):
                        raise ReleaseError(
                            f"{final.name}: unexpected Content-Range {rng!r}",
                            "download_interrupted",
                            "interrupted",
                        )
                else:  # 200: the server ignored Range, start over
                    have, mode, how = 0, "wb", "downloaded"
                from tools.progress import Meter

                meter = Meter(final.name, size, have, log)  # B06: MB on stderr
                with part.open(mode) as f:
                    while chunk := r.read(CHUNK):
                        if have + len(chunk) > size:
                            f.close()
                            part.unlink()
                            raise ReleaseRefused(
                                f"{final.name}: the server sent more than the "
                                f"{size} bytes of the release manifest; deleted"
                            )
                        f.write(chunk)
                        have += len(chunk)
                        meter.add(len(chunk))
                meter.done()
        except pipeline.NetworkBlocked as e:
            raise ReleaseError(str(e), "network_blocked") from e
        except urllib.error.HTTPError as e:
            raise _network_error(final.parent.name, final.name, e) from e
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            raise ReleaseError(
                f"{final.name}: transfer przerwany po {have} z {size} B "
                f"({type(e).__name__}). To samo polecenie wznowi pobieranie.",
                "download_interrupted",
                "interrupted",
            ) from e
        if have < size:
            raise ReleaseError(
                f"{final.name}: transfer zakończył się po {have} z {size} B. "
                "To samo polecenie wznowi pobieranie.",
                "download_interrupted",
                "interrupted",
            )
    if pk.sha_file(part) != sha:
        part.unlink()
        raise ReleaseRefused(
            f"{final.name}: SHA-256 differs from the release manifest; the download "
            "was deleted and nothing is installed"
        )
    winfs.replace(part, final)
    log(f"  {final.name}: {size} B, SHA-256 zgodne z manifestem wydania")
    return how


def download(rel, components, log=print):
    """Step 4 for a GitHub release: the listed packages into the download folder."""
    folder = Path(rel["dir"])
    folder.mkdir(parents=True, exist_ok=True)
    todo = entries(rel, components)
    need = sum(
        c["size"]
        for cid, c in todo.items()
        if not (
            path_of(rel, cid).is_file()
            and path_of(rel, cid).stat().st_size == c["size"]
        )
    )
    free = shutil.disk_usage(folder).free
    if need > free:
        raise ReleaseError(
            f"not enough space for the download: {need} bytes needed, {free} free",
            "disk_insufficient",
            "blocked",
        )
    out = []
    for cid, c in todo.items():
        url = asset_url(rel["tag"], c["file"])
        log(f"Pobieranie {cid}: {c['file']} ({c['size']} B) z {url}")
        how = download_file(url, folder / c["file"], c["size"], c["sha256"], log)
        out.append(
            {"component": cid, "file": c["file"], "bytes": c["size"], "status": how}
        )
    # The verified manifest and signature stay beside the packages: the folder is a
    # complete local release (setup --package-dir, setup --repair).
    for name, data in (
        (MANIFEST, rel["manifest_bytes"]),
        (SIGNATURE, rel["sig_bytes"]),
    ):
        if data is not None:
            pipeline.write_atomic(folder / name, data)
    return out


# Builder ---------------------------------------------------------------------------------


def _counts(by_comp):
    out = {"acts": None, "units": None, "findings": None}
    acts = by_comp.get("acts")
    if acts:
        c = acts["manifest"].get("counts") or {}
        out["acts"] = (c.get("acts.sqlite") or {}).get("acts")
        out["units"] = (c.get("units.sqlite") or {}).get("units")
    found = by_comp.get("findings")
    if found:
        pub = (found["manifest"].get("compat") or {}).get("public_findings") or {}
        out["findings"] = pub.get(
            "records",
            ((found["manifest"].get("counts") or {}).get("findings.sqlite") or {}).get(
                "findings"
            ),
        )
    return out


# Source ZIP (B06) --------------------------------------------------------------------------

SOURCE_SKIP_TOP = {".git", ".venv", "data"}
SOURCE_SKIP_ANY = {"__pycache__", ".pytest_cache", ".ruff_cache"}
ZIP_TIME = (2026, 1, 1, 0, 0, 0)


def _skip(rel):
    parts = PurePosixPath(rel).parts
    return (
        not parts
        or parts[0] in SOURCE_SKIP_TOP
        or any(x in SOURCE_SKIP_ANY for x in parts)
        or rel.endswith(".pyc")
    )


def tree_digest(pairs):
    """{files, sha256} of (posix path, sha256) pairs, independent of archive bytes."""
    lines = sorted(f"{sha}  {rel}\n" for rel, sha in pairs)
    return {
        "files": len(lines),
        "sha256": hashlib.sha256("".join(lines).encode("utf-8")).hexdigest(),
    }


def _tree_files(root):
    root = Path(root)
    out = []
    for folder, dirs, files in os.walk(root):
        rel_dir = Path(folder).relative_to(root).as_posix()
        dirs[:] = sorted(
            d for d in dirs if not _skip(d if rel_dir == "." else f"{rel_dir}/{d}")
        )
        for f in sorted(files):
            rel = f if rel_dir == "." else f"{rel_dir}/{f}"
            p = Path(folder) / f
            if not _skip(rel) and p.is_file() and not p.is_symlink():
                out.append((rel, p))
    return out


def code_tree(root):
    """Tree digest of an unpacked code folder (its .venv and data/ left out)."""
    return tree_digest((rel, pk.sha_file(p)) for rel, p in _tree_files(root))


def zip_tree(path):
    """(top folder, tree digest) of a source ZIP with exactly one top folder."""
    try:
        return _zip_tree(path)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError) as e:
        raise ReleaseRefused(f"{Path(path).name}: damaged ZIP ({e})") from e


def _zip_tree(path):
    pairs, tops = [], set()
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            name = info.filename
            parts = PurePosixPath(name).parts
            if not parts or ".." in parts or name.startswith("/") or "\\" in name:
                raise ReleaseRefused(f"{Path(path).name}: unsafe member {name!r}")
            tops.add(parts[0])
            rel = "/".join(parts[1:])
            if info.is_dir() or not rel:
                continue
            if _skip(rel):
                raise ReleaseRefused(
                    f"{Path(path).name}: member outside the source tree {name!r}"
                )
            h = hashlib.sha256()
            with z.open(info) as f:
                while chunk := f.read(1 << 20):
                    h.update(chunk)
            pairs.append((rel, h.hexdigest()))
    if len(tops) != 1:
        raise ReleaseRefused(f"{Path(path).name}: expected one top folder, got {tops}")
    return tops.pop(), tree_digest(pairs)


def build_source_zip(src, version, out):
    """Deterministic lexscope-<version>-source.zip of a clean code tree (the public
    export). Returns the manifest entry."""
    if not pk.VERSION.fullmatch(version or ""):
        raise pk.PackageError(f"invalid version {version!r}")
    src, out = Path(src).absolute(), Path(out).absolute()
    for p in (out, out.with_name(out.name + ".sha256")):
        if p.exists():
            raise pk.PackageError(f"{p} exists: never overwritten")
    if (src / ".git").exists() or not (src / "lexscope.py").is_file():
        raise pk.PackageError(
            f"{src} is not a clean code tree (release export, without .git)"
        )
    top = f"lexscope-{version}"
    files = _tree_files(src)
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel, p in files:
            info = zipfile.ZipInfo(f"{top}/{rel}", ZIP_TIME)
            mode = 0o755 if p.stat().st_mode & stat.S_IXUSR else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, p.read_bytes())
    winfs.replace(tmp, out)
    entry = source_entry(out)
    # sidecar for a check before any code runs: `sha256sum -c`, Get-FileHash
    side = out.with_name(out.name + ".sha256")
    side.write_text(f"{entry['sha256']}  {out.name}\n", encoding="ascii", newline="\n")
    entry["sha256_file"] = side.name
    return entry


def source_entry(path):
    top, tree = zip_tree(path)
    return {
        "file": Path(path).name,
        "size": Path(path).stat().st_size,
        "sha256": pk.sha_file(path),
        "root": top,
        "tree": tree,
    }


def source_verify(rel, zip_path=None, code_root=None):
    """B06: the source entry of a verified release against a ZIP and a code folder."""
    src = rel["manifest"].get("source")
    if not src:
        raise ReleaseError(
            "the release manifest has no source entry (releases before beta.2)",
            "source_not_listed",
            "blocked",
        )
    out = {"source": src, "zip": None, "code": None}
    if zip_path:
        zip_path = Path(zip_path)
        sha = pk.sha_file(zip_path)
        top, tree = zip_tree(zip_path)
        same_bytes = sha == src["sha256"] and zip_path.stat().st_size == src["size"]
        out["zip"] = {
            "path": str(zip_path),
            "sha256": sha,
            "root": top,
            "tree": tree,
            "same_bytes": same_bytes,
            "same_tree": tree == src["tree"],
            "ok": tree == src["tree"],
        }
    if code_root:
        tree = code_tree(code_root)
        out["code"] = {
            "path": str(code_root),
            "tree": tree,
            "ok": tree == src["tree"],
        }
    checks = [x["ok"] for x in (out["zip"], out["code"]) if x]
    out["ok"] = bool(checks) and all(checks)
    return out


def build_manifest(
    folder, version, sign_key, out, tag=None, min_code=None, created=None,
    source_zip=None,
):  # fmt: skip
    """Signed lexscope-release.json for the packages in folder. Reads only.

    Every package must verify (signature by the same key, every file's SHA-256)."""
    folder, out = Path(folder).absolute(), Path(out).absolute()
    if not pk.VERSION.fullmatch(version or ""):
        raise pk.PackageError(f"invalid version {version!r}")
    tag = tag or f"v{version}"
    if not TAG.fullmatch(tag):
        raise pk.PackageError(f"invalid tag {tag!r}")
    for name in (MANIFEST, SIGNATURE):
        if (out / name).exists():
            raise pk.PackageError(f"{out / name} exists: never overwritten")
    private = pk.load_private_key(sign_key)
    raw = pk.public_bytes(private)
    kid = pk.key_id(raw)
    production = kid in pk.configured_keys()
    trust = pk.Trust({kid: {"key": raw, "name": "release key", "dev": not production}})
    by_comp = {}
    names = sorted(
        p
        for p in folder.iterdir()
        if p.is_file() and not p.is_symlink() and p.name.endswith(ARCHIVES)
    )
    if not names:
        raise pk.PackageError(
            f"no package archives ({', '.join(ARCHIVES)}) in {folder}"
        )
    for path in names:
        if not FILE.fullmatch(path.name):
            raise pk.Refused(f"file name not allowed in a release: {path.name}")
        pkg = pk.inspect(path, trust)
        try:
            pk.verify_payload(pkg)
            cid = pkg.component
            if cid not in RELEASE_COMPONENTS:
                raise pk.Refused(
                    f"{path.name}: component {cid} is not part of a data release "
                    "(the model is never redistributed, code travels as git or ZIP)"
                )
            if cid in by_comp:
                raise pk.Refused(
                    f"two {cid} packages: {by_comp[cid]['file']}, {path.name}"
                )
            m = pkg.manifest
            by_comp[cid] = {
                "file": path.name,
                "manifest": m,
                "entry": {
                    "file": path.name,
                    "size": path.stat().st_size,
                    "sha256": pk.sha_file(path),
                    "manifest_sha256": pkg.manifest_sha,
                    "key_id": kid,
                    "version": m["version"],
                    "created": m["created"],
                    "format": m["format"],
                    "unpacked_bytes": m["totals"]["bytes"],
                    "shipped_bytes": m["totals"].get(
                        "shipped_bytes", m["totals"]["bytes"]
                    ),
                    "licence_status": m.get("licence_status"),
                    "licence_id": m.get("licence_id"),
                },
            }
        finally:
            pkg.close()
    from tools import semantic

    try:  # B04: optional Qwen sets (<set>.parts.json and their parts), every part hashed
        sets = semantic.read_descriptors(folder)
    except semantic.SemanticError as e:
        raise pk.Refused(str(e)) from e
    cfg = project.load()
    comps = {c: by_comp[c]["entry"] for c in RELEASE_COMPONENTS if c in by_comp}
    code = code_version()
    manifest = {
        "schema": SCHEMA,
        "format": FORMAT,
        "version": version,
        "tag": tag,
        "created": created or pk.now(),
        "signing": "production" if production else "dev",
        "key_id": kid,
        "project": {"name": cfg["name"], "repository_url": repository()[2]},
        "code": {"min_version": min_code or code, "built_with": code},
        "components": comps,
        "counts": _counts(by_comp),
        "licence": {
            "code": cfg["code_licence"]["id"],
            "data": cfg["data_licence"]["id"],
            "data_url": cfg["data_licence"]["url"],
            "data_scope": cfg["data_licence"]["scope"],
            "components": {c: e["licence_status"] for c, e in comps.items()},
            "notices": "LICENSES/ w każdej paczce, SOURCES.md",
        },
        "totals": {
            "components": len(comps),
            "transfer_bytes": sum(e["size"] for e in comps.values()),
            "unpacked_bytes": sum(e["unpacked_bytes"] for e in comps.values()),
        },
        "builder": {"tool": "lexscope package release-manifest", "version": code},
    }
    if sets:
        manifest["semantic"] = sets
        manifest["totals"]["semantic"] = {n: e["totals"] for n, e in sets.items()}
    if source_zip:  # B06: the code ZIP of this release, checkable before unpacking
        entry = source_entry(source_zip)
        if not FILE.fullmatch(entry["file"]) or entry["root"] != f"lexscope-{version}":
            raise pk.Refused(
                f"source ZIP {entry['file']}: expected top folder lexscope-{version}"
            )
        if Path(source_zip).absolute().parent != folder:
            raise pk.Refused("the source ZIP must lie in the release folder")
        manifest["source"] = entry
    data = json.dumps(manifest, ensure_ascii=False, indent=1).encode() + b"\n"
    out.mkdir(parents=True, exist_ok=True)
    pipeline.write_atomic(out / MANIFEST, data)
    pipeline.write_atomic(
        out / SIGNATURE, pk.sign(data, private, SIG_SCHEMA, SIGN_CONTEXT)
    )
    return {
        "manifest": str(out / MANIFEST),
        "signature": str(out / SIGNATURE),
        "manifest_sha256": hashlib.sha256(data).hexdigest(),
        "signing": manifest["signing"],
        "key_id": kid,
        "components": {c: e["file"] for c, e in comps.items()},
        "semantic": {n: e["totals"] for n, e in sets.items()},
        "source": manifest.get("source"),
        "counts": manifest["counts"],
        "totals": manifest["totals"],
        "note": None
        if production
        else "TEST artefacts: the key is not the production key of "
        "tools/package_keys.json, so the manifest says signing: dev.",
    }


def verify_folder(folder, trust):
    """Everything a user's setup checks, plus every payload file of every package."""
    rel = open_local(folder, trust)
    paths = check_files(rel, hashes=True)
    checked = {}
    for cid, path in paths.items():
        pkg = pk.inspect(path, trust)
        try:
            pk.check_expected(pkg, expect_of(rel, cid))
            checked[cid] = {
                "file": Path(path).name,
                "version": pkg.version,
                "signature": pkg.signature["status"],
                "verified_files": pk.verify_payload(pkg),
            }
        finally:
            pkg.close()
    listed = {c["file"] for c in rel["manifest"]["components"].values()}
    from tools import semantic

    sets = {}
    for set_name, entry in rel["manifest"].get("semantic", {}).items():
        present = 0
        for _, _, part in semantic.parts_of(entry):
            path = Path(folder) / part["file"]
            listed.add(part["file"])
            if not path.is_file():
                continue
            if (
                path.stat().st_size != part["size"]
                or pk.sha_file(path) != part["sha256"]
            ):
                raise ReleaseRefused(f"{part['file']}: size or SHA-256 differs")
            present += 1
        listed.add(set_name + semantic.DESCRIPTOR)
        sets[set_name] = {"parts": len(semantic.parts_of(entry)), "present": present}
    source = rel["manifest"].get("source")
    if source:
        listed.add(source["file"])
        zpath = Path(folder) / source["file"]
        if zpath.is_file():
            if (
                zpath.stat().st_size != source["size"]
                or pk.sha_file(zpath) != source["sha256"]
            ):
                raise ReleaseRefused(f"{zpath.name}: size or SHA-256 differs")
            source = {**source, **source_verify(rel, zpath)["zip"]}
    extra = sorted(
        p.name
        for p in Path(folder).iterdir()
        if p.name not in listed and p.name not in (MANIFEST, SIGNATURE)
    )
    m = rel["manifest"]
    return {
        "version": m["version"],
        "tag": m["tag"],
        "signing": m["signing"],
        "signature": rel["signature"],
        "manifest_sha256": rel["manifest_sha256"],
        "components": checked,
        "semantic": sets,
        "source": source,
        "counts": m["counts"],
        "not_in_release": extra,
        "warnings": rel["warnings"],
    }


def cli(a):
    if a.package_cmd == "release-manifest":
        return build_manifest(
            a.packages,
            a.release_version,
            a.sign_key,
            a.out,
            a.tag,
            a.min_code_version,
            source_zip=getattr(a, "source_zip", None),
        )
    if a.package_cmd == "source-zip":
        return build_source_zip(a.source, a.release_version, a.out)
    if a.package_cmd == "source-verify":
        trust = pk.Trust.from_config(a.dev, a.dev_trust_key)
        if a.release_tag:
            import tempfile

            with tempfile.TemporaryDirectory() as tmp:
                rel = open_remote(a.release_tag, trust, tmp)
        else:
            rel = open_local(a.release_dir, trust)
        code = None if a.no_code else Path(__file__).resolve().parent.parent
        out = source_verify(rel, a.zip, code)
        out.update(
            tag=rel["manifest"]["tag"],
            signing=rel["manifest"]["signing"],
            signature=rel["signature"],
            warnings=rel["warnings"],
        )
        if not out["ok"]:
            raise ReleaseRefused(
                "source differs from the signed release manifest: "
                + json.dumps({k: out[k] and out[k].get("ok") for k in ("zip", "code")})
            )
        return out
    return verify_folder(a.folder, pk.Trust.from_config(a.dev, a.dev_trust_key))
