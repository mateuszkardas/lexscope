"""Release manifest and installation from a release folder or GitHub Releases (S10,
tools/release_dist.py, PACKAGES.md).

Everything runs on synthetic releases in temporary directories. Keys are TEST keys
generated for this run only. "GitHub" is a local HTTP server on 127.0.0.1 with the URL
layout of GitHub Releases (/<owner>/<repo>/releases/download/<tag>/<file>, answered with
a redirect to an object path, like github.com). Its origin replaces https://github.com
only through release_dist.TEST_ORIGIN. No real network request is made.
"""

import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import ed25519

from test_interfaces import ACTS2, make_release
from test_packages import pem
from test_setup_plan import run
from tools import packages as pk
from tools import pipeline
from tools import release_dist as rd
from tools import setup_plan as sp

ROOT = Path(__file__).resolve().parent
FIX = {}
V1, V2 = "0.1.0-beta.1", "0.1.0-beta.2"
T1, T2 = f"v{V1}", f"v{V2}"


def _key(folder, name):
    key = ed25519.Ed25519PrivateKey.generate()  # TEST key, lives only in this temp dir
    path = folder / f"TEST-ONLY-{name}.pem"
    path.write_bytes(pem(key))
    return key, path


def _release(folder, source, version, key_path, created=None, history=True):
    folder.mkdir(parents=True)
    for comp in ("acts", "history") if history else ("acts",):
        pk.build(
            source,
            comp,
            folder / f"lexscope-{comp}-{version}.tar",
            version,
            sign_key=key_path,
            created=created,
        )
    return rd.build_manifest(folder, version, key_path, folder)


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    FIX.update(tmp=tmp, base=base)
    r1, r2 = base / "src" / "r1", base / "src" / "r2"
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(r1)
        make_release(r2, ACTS2, previous=r1)
    keys = base / "keys"
    keys.mkdir()
    key, key_path = _key(keys, "release")
    other, other_path = _key(keys, "other")
    FIX.update(
        r1=r1,
        r2=r2,
        key=key,
        key_path=key_path,
        hex=pk.public_bytes(key).hex(),
        other=other,
        other_path=other_path,
        other_hex=pk.public_bytes(other).hex(),
    )
    FIX["built1"] = _release(base / "rel1", r1, V1, key_path)
    FIX["built2"] = _release(
        base / "rel2", r2, V2, key_path, created="2099-01-01T00:00:00Z"
    )
    FIX.update(rel1=base / "rel1", rel2=base / "rel2")
    # The same acts signed by another key: never part of a correct release.
    foreign = base / "foreign"
    foreign.mkdir()
    pk.build(r1, "acts", foreign / "acts.tar", V1, sign_key=other_path)
    FIX["foreign"] = foreign / "acts.tar"


def tearDownModule():
    FIX["tmp"].cleanup()


# A local stand-in for GitHub Releases ------------------------------------------------------


class Server:
    """Assets per tag; github.com-like redirect to /objects/...; Range; faults."""

    def __init__(self):
        owner, repo, _ = rd.repository()
        self.prefix = f"/{owner}/{repo}/releases/download/"
        self.assets = {}  # (tag, name) -> bytes
        self.requests = []  # (path, Range header)
        self.cut = {}  # name -> bytes sent before the connection drops (once)
        self.redirect_to = None  # absolute URL instead of the object redirect
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                server.requests.append((self.path, self.headers.get("Range")))
                if self.path.startswith(server.prefix):
                    tag, _, name = self.path[len(server.prefix) :].partition("/")
                    if (tag, name) not in server.assets:
                        return self.send_error(404)
                    self.send_response(302)
                    self.send_header(
                        "Location", server.redirect_to or f"/objects/{tag}/{name}"
                    )
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                if self.path.startswith("/objects/"):
                    tag, _, name = self.path[len("/objects/") :].partition("/")
                    data = server.assets.get((tag, name))
                    if data is None:
                        return self.send_error(404)
                    start = 0
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes=") and rng.endswith("-"):
                        start = int(rng[6:-1])
                        self.send_response(206)
                        self.send_header(
                            "Content-Range",
                            f"bytes {start}-{len(data) - 1}/{len(data)}",
                        )
                    else:
                        self.send_response(200)
                    body = data[start:]
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    cut = server.cut.pop(name, None)
                    self.wfile.write(body if cut is None else body[:cut])
                    self.wfile.flush()
                    if cut is not None:
                        self.close_connection = True
                    return None
                return self.send_error(404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def publish(self, tag, folder, **replace):
        for p in Path(folder).iterdir():
            self.assets[(tag, p.name)] = replace.get(p.name, p.read_bytes())

    def fetched(self):
        return [p for p, _ in self.requests if p.startswith("/objects/")]

    def downloads(self):
        """Package files only (the manifest and its signature are a few KB)."""
        meta = (rd.MANIFEST, rd.SIGNATURE)
        return [p for p in self.fetched() if not p.endswith(meta)]

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.tmp / "dane użytkownika"
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        self.server = self.enterContext(Server())
        self.enterContext(patch.object(rd, "TEST_ORIGIN", self.server.origin))
        self.dev = ["--dev", "--dev-trust-key", FIX["hex"]]

    def setup(self, *flags, dev=True, profile=("--profile", "manual")):
        comps = ["--component", "acts", "--component", "history"]
        argv = ["setup", "--target", str(self.target), *profile, *comps]
        argv += [*flags, *(self.dev if dev else []), "--non-interactive", "--json"]
        code, out, err = run(argv)
        return code, json.loads(out), err

    def active(self):
        return pipeline.active(self.target / "releases" / "ACTIVE")

    def composition(self):
        return {k: v["version"] for k, v in pk.composition(self.active()).items()}


# Manifest ----------------------------------------------------------------------------------


class TestManifest(unittest.TestCase):
    def test_manifest_lists_every_package_with_sizes_hashes_and_key(self):
        folder = FIX["rel1"]
        data = (folder / rd.MANIFEST).read_bytes()
        m = json.loads(data)
        self.assertEqual((m["schema"], m["version"], m["tag"]), (rd.SCHEMA, V1, T1))
        self.assertEqual(m["signing"], "dev")  # no production key exists
        self.assertEqual(FIX["built1"]["signing"], "dev")
        self.assertIn("TEST", FIX["built1"]["note"])
        kid = pk.key_id(pk.public_bytes(FIX["key"]))
        self.assertEqual(m["key_id"], kid)
        self.assertEqual(sorted(m["components"]), ["acts", "history"])
        for c in m["components"].values():
            path = folder / c["file"]
            self.assertEqual(c["size"], path.stat().st_size)
            self.assertEqual(c["sha256"], pk.sha_file(path))
            self.assertEqual(c["manifest_sha256"], pk.load_base(path)[1])
            self.assertEqual(c["key_id"], kid)
        self.assertGreater(m["counts"]["acts"], 0)
        self.assertGreater(m["counts"]["units"], 0)
        self.assertIsNone(m["counts"]["findings"])  # no findings package here
        cfg = json.loads((ROOT / "tools" / "project.json").read_text(encoding="utf-8"))
        self.assertEqual(m["project"]["repository_url"], cfg["repository_url"])
        self.assertEqual(m["licence"]["code"], "MIT")
        self.assertEqual(m["code"]["min_version"], pk._version())
        self.assertEqual(
            m["totals"]["transfer_bytes"],
            sum(c["size"] for c in m["components"].values()),
        )
        trust = pk.Trust(
            {kid: {"key": pk.public_bytes(FIX["key"]), "name": "t", "dev": True}}
        )
        rel = rd.accept(data, (folder / rd.SIGNATURE).read_bytes(), trust, T1)
        self.assertEqual(rel["signature"]["status"], "verified_dev_key")
        self.assertEqual(rel["warnings"][0]["code"], "release_dev_signed")
        # a package signature never verifies as a release signature (domain separation)
        with self.assertRaises(pk.Refused):
            trust.verify(data, (folder / rd.SIGNATURE).read_bytes())

    def test_builder_reads_only_refuses_overwrite_and_foreign_keys(self):
        before = {p.name: p.stat().st_mtime_ns for p in FIX["rel1"].iterdir()}
        with self.assertRaises(pk.PackageError):
            rd.build_manifest(FIX["rel1"], V1, FIX["key_path"], FIX["rel1"])
        self.assertEqual(
            before, {p.name: p.stat().st_mtime_ns for p in FIX["rel1"].iterdir()}
        )
        out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with self.assertRaises(pk.Refused):  # signed by another key than --sign-key
            rd.build_manifest(FIX["foreign"].parent, V1, FIX["key_path"], out)
        self.assertEqual(list(out.iterdir()), [])
        res = rd.build_manifest(
            FIX["rel1"], V1, FIX["key_path"], out, min_code="99.0.0"
        )
        self.assertTrue(Path(res["manifest"]).is_file())

    def test_public_key_and_encrypted_private_key(self):
        from cryptography.hazmat.primitives import serialization

        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / "TEST-ONLY-encrypted.pem"
        path.write_bytes(
            FIX["key"].private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.BestAvailableEncryption(b"test-only"),
            )
        )
        no_tty = patch("sys.stdin.isatty", return_value=False)
        with no_tty, self.assertRaises(pk.PackageError):  # no terminal: no prompt
            pk.load_private_key(path)
        tty = patch("sys.stdin.isatty", return_value=True)
        tty_err = patch("sys.stderr.isatty", return_value=True)
        with tty, tty_err, patch("getpass.getpass", return_value="test-only"):
            key = pk.load_private_key(path)
        self.assertEqual(pk.public_bytes(key), pk.public_bytes(FIX["key"]))
        code, out, _ = run(
            ["package", "public-key", "--sign-key", str(FIX["key_path"])]
        )
        r = json.loads(out)
        self.assertEqual((code, r["public_key"]), (0, FIX["hex"]))
        self.assertFalse(r["configured"])  # a test key is never a configured key

    def test_release_verify_cli(self):
        code, out, _ = run(
            ["package", "release-verify", str(FIX["rel1"]), *self._dev(), "--json"]
        )
        r = json.loads(out)
        self.assertEqual((code, r["status"]), (0, "ok"))
        self.assertEqual(r["signing"], "dev")
        self.assertEqual(sorted(r["components"]), ["acts", "history"])
        code, out, _ = run(["package", "release-verify", str(FIX["rel1"]), "--json"])
        self.assertEqual((code, json.loads(out)["status"]), (3, "refused"))

    def _dev(self):
        return ["--dev", "--dev-trust-key", FIX["hex"]]

    def test_github_address_comes_only_from_project_json(self):
        cfg = json.loads((ROOT / "tools" / "project.json").read_text(encoding="utf-8"))
        self.assertIsNone(rd.TEST_ORIGIN)
        self.assertEqual(
            rd.asset_url(T1, "a.tar"),
            cfg["repository_url"] + f"/releases/download/{T1}/a.tar",
        )
        for url, ok in (
            ("https://github.com/x/y/releases/download/t/f", True),
            ("https://objects.githubusercontent.com/x", True),
            ("https://release-assets.githubusercontent.com/x", True),
            ("http://github.com/x", False),
            ("https://github.com.evil.example/x", False),
            ("https://evil.example/x", False),
        ):
            self.assertEqual(rd._allowed(url), ok, url)
        src = sp.load_catalogue()["components"]["acts"]["source"]
        self.assertEqual(src["status"], "github_release")
        self.assertIsNone(src["url"])
        self.assertEqual(
            src["url_template"],
            cfg["repository_url"] + "/releases/download/{tag}/{file}",
        )
        self.assertIsNone(
            sp.load_catalogue()["components"]["acts"]["sizes"]["transfer"]["bytes"]
        )


# Installation ------------------------------------------------------------------------------


class TestLocalFolder(Base):
    def test_install_from_a_release_folder(self):
        code, r, err = self.setup("--package-dir", str(FIX["rel1"]))
        self.assertEqual(code, 0, r)
        self.assertEqual(self.composition(), {"acts": V1, "history": V1})
        self.assertEqual(r["plan"]["release"]["version"], V1)
        self.assertEqual(r["plan"]["release"]["origin"], "local_dir")
        self.assertIn("UWAGA [release_dev_signed]", err)
        self.assertEqual(
            self.server.requests, []
        )  # a local folder never uses the network
        acts = next(c for c in r["plan"]["components"] if c["id"] == "acts")
        m = json.loads((FIX["rel1"] / rd.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(
            acts["sizes"]["transfer"]["bytes"], m["components"]["acts"]["size"]
        )

    def test_source_verify_refuses_a_zip_member_outside_the_source_tree(self):
        code = self.tmp / "kod"
        (code / "tools").mkdir(parents=True)
        (code / "lexscope.py").write_text("print('ok')\n", encoding="utf-8")
        (code / "tools" / "a.py").write_text("x = 1\n", encoding="utf-8")
        folder = self.tmp / "wydanie"
        folder.mkdir()
        pk.build(
            FIX["r1"], "acts", folder / f"lexscope-acts-{V1}.tar", V1,
            sign_key=FIX["key_path"],
        )  # fmt: skip
        zpath = folder / f"lexscope-{V1}-source.zip"
        rd.build_source_zip(code, V1, zpath)
        rd.build_manifest(folder, V1, FIX["key_path"], folder, source_zip=zpath)
        rel = rd.open_local(folder, pk.Trust.from_config(True, [FIX["hex"]]))
        extra = self.tmp / "extra.zip"
        shutil.copy(zpath, extra)
        with zipfile.ZipFile(extra, "a") as z:
            z.writestr(f"lexscope-{V1}/.venv/Scripts/python.exe", b"x")
        with self.assertRaises(pk.Refused):
            rd.source_verify(rel, extra)

    def test_text_plan_shows_the_release_and_the_test_label(self):
        code, out, _ = run(
            ["setup", "--dry-run", "--target", str(self.target), "--profile", "manual"]
            + ["--component", "acts", "--package-dir", str(FIX["rel1"]), *self.dev]
        )
        self.assertEqual(code, 0, out)
        self.assertIn(f"Wydanie danych {V1} (tag {T1}", out)
        self.assertIn("signing dev", out)
        self.assertIn("[release_dev_signed]", out)
        self.assertIn("lokalny indeks wyszukiwania FTS5", out)  # installed > unpacked
        self.assertFalse(self.target.exists())

    def test_tampered_file_in_a_release_folder_is_refused(self):
        folder = self.tmp / "rel"
        folder.mkdir()
        for p in FIX["rel1"].iterdir():
            (folder / p.name).write_bytes(p.read_bytes())
        name = json.loads((folder / rd.MANIFEST).read_text())["components"]["acts"][
            "file"
        ]
        data = bytearray((folder / name).read_bytes())
        data[-700] ^= 1  # same size, other bytes
        (folder / name).write_bytes(bytes(data))
        code, r, _ = self.setup("--package-dir", str(folder))
        self.assertEqual(code, 5, r)
        self.assertIn("SHA-256", r["error"]["message"])
        self.assertIsNone(self.active())

    def test_refused_second_package_activates_nothing(self):
        """S10 rehearsal: the release manifest (signed by the release key) lists a
        history package signed by another key. Every package signature is checked
        before the first activation, so acts is not left active alone."""
        folder = self.tmp / "rel"
        folder.mkdir()
        for p in FIX["rel1"].iterdir():
            (folder / p.name).write_bytes(p.read_bytes())
        m = json.loads((folder / rd.MANIFEST).read_text(encoding="utf-8"))
        name = m["components"]["history"]["file"]
        (folder / name).unlink()
        pk.build(FIX["r1"], "history", folder / name, V1, sign_key=FIX["other_path"])
        m["components"]["history"].update(
            size=(folder / name).stat().st_size,
            sha256=pk.sha_file(folder / name),
            manifest_sha256=pk.load_base(folder / name)[1],
        )
        data = json.dumps(m, indent=1).encode()
        (folder / rd.MANIFEST).write_bytes(data)
        (folder / rd.SIGNATURE).write_bytes(
            pk.sign(data, FIX["key"], rd.SIG_SCHEMA, rd.SIGN_CONTEXT)
        )
        for extra, expected in (
            ([], "untrusted key"),
            (FIX["other_hex"], "signed by key"),
        ):
            with self.subTest(expected):
                self.dev = ["--dev", "--dev-trust-key", FIX["hex"]]
                if extra:
                    self.dev += ["--dev-trust-key", extra]
                code, r, _ = self.setup("--package-dir", str(folder))
                self.assertEqual(code, 5, r)
                self.assertIsNone(self.active())  # acts was not activated alone
                self.assertIn(expected, r["error"]["message"])

    def test_untrusted_release_needs_dev_key(self):
        code, r, _ = self.setup("--package-dir", str(FIX["rel1"]), dev=False)
        self.assertEqual(code, 5, r)
        self.assertIn("untrusted key", r["error"]["message"])
        self.assertFalse(self.target.exists())


class TestGitHub(Base):
    def test_plan_consent_download_install_and_rollback(self):
        self.server.publish(T1, FIX["rel1"])
        code, r = sp_json(
            [
                "setup",
                "--dry-run",
                "--target",
                str(self.target),
                "--profile",
                "manual",
                "--component",
                "acts",
                "--component",
                "history",
                "--release-tag",
                T1,
                *self.dev,
                "--json",
            ]
        )
        self.assertEqual(code, 0, r)
        m = json.loads((FIX["rel1"] / rd.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(r["plan"]["download"]["bytes"], m["totals"]["transfer_bytes"])
        self.assertEqual(r["plan"]["release"]["signing"], "dev")
        self.assertIn("release_dev_signed", [w["code"] for w in r["plan"]["warnings"]])
        self.assertEqual(self.server.downloads(), [])  # manifest and signature only
        self.assertFalse(self.target.exists())
        code, r, _ = self.setup("--release-tag", T1)  # no consent: nothing downloaded
        self.assertEqual(code, 3, r)
        self.assertEqual(r["error"]["parameter"], "--release-download")
        self.assertEqual(self.server.downloads(), [])
        self.assertFalse(self.target.exists())
        code, r, err = self.setup("--release-tag", T1, "--release-download")
        self.assertEqual(code, 0, r)
        self.assertIn("UWAGA [release_dev_signed]", err)
        self.assertEqual(self.composition(), {"acts": V1, "history": V1})
        self.assertEqual({x["status"] for x in r["download"]}, {"downloaded"})
        folder = self.target / rd.DOWNLOADS / T1
        self.assertTrue((folder / rd.MANIFEST).is_file())
        self.assertEqual(r["plan"]["steps"][0]["network"], True)
        first = self.active()
        # the update from release 2, then rollback to release 1
        self.server.publish(T2, FIX["rel2"])
        code, r, _ = self.setup("--release-tag", T2, "--release-download")
        self.assertEqual(code, 0, r)
        self.assertEqual(self.composition(), {"acts": V2, "history": V2})
        self.assertNotEqual(self.active(), first)
        # Each package switches ACTIVE once, so a release update has intermediate
        # compositions; --to names the release that was active before the update.
        code, out, _ = run(
            ["package", "rollback", "--target", str(self.target)]
            + ["--to", first.name, "--json"]
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(self.active(), first)
        self.assertEqual(self.composition(), {"acts": V1, "history": V1})
        # the downloaded folder is a complete local release, also without network
        code, r, _ = self.setup("--package-dir", str(folder), "--offline")
        self.assertEqual(code, 0, r)
        # a partial folder in a fresh target: the absent component is unavailable
        part = self.tmp / "part"
        part.mkdir()
        for p in folder.iterdir():
            if "history" not in p.name:
                (part / p.name).write_bytes(p.read_bytes())
        self.target = self.tmp / "inny katalog"
        code, r, _ = self.setup("--package-dir", str(part), "--offline")
        self.assertEqual(code, 4, r)  # partial: history has no package here
        self.assertEqual(
            r["plan"]["release"]["missing_files"], [f"lexscope-history-{V1}.tar"]
        )
        self.assertEqual(r["plan"]["unavailable"], ["history"])
        self.assertEqual(self.composition(), {"acts": V1})

    def test_missing_tag_is_reported(self):
        code, r, _ = self.setup("--release-tag", "v9.9.9", "--release-download")
        self.assertEqual(code, 3, r)
        self.assertEqual(r["error"]["code"], "release_not_found")
        self.assertIn("v9.9.9", r["error"]["message"])
        self.assertFalse(self.target.exists())

    def test_network_down(self):
        with patch.object(rd, "TEST_ORIGIN", "http://127.0.0.1:9"):  # nothing listens
            code, r, _ = self.setup("--release-tag", T1, "--release-download")
        self.assertEqual(code, 1, r)
        self.assertEqual(r["error"]["code"], "network_unavailable")

    def test_offline_refuses_before_any_request(self):
        self.server.publish(T1, FIX["rel1"])
        code, r, _ = self.setup("--release-tag", T1, "--release-download", "--offline")
        self.assertEqual(code, 2, r)
        self.assertEqual(r["error"]["parameter"], "--offline")
        self.assertEqual(self.server.requests, [])

    def test_interrupted_download_resumes_with_range(self):
        self.server.publish(T1, FIX["rel1"])
        m = json.loads((FIX["rel1"] / rd.MANIFEST).read_text(encoding="utf-8"))
        acts = m["components"]["acts"]
        self.server.cut[acts["file"]] = 4096
        code, r, _ = self.setup("--release-tag", T1, "--release-download")
        self.assertEqual(code, 6, r)
        self.assertEqual(r["error"]["code"], "download_interrupted")
        part = (
            self.target
            / rd.DOWNLOADS
            / T1
            / f"{acts['file']}.{acts['sha256'][:12]}.part"
        )
        self.assertEqual(part.stat().st_size, 4096)
        self.assertIsNone(self.active())
        code, r, _ = self.setup("--release-tag", T1, "--release-download")
        self.assertEqual(code, 0, r)
        self.assertIn(
            (f"/objects/{T1}/{acts['file']}", "bytes=4096-"), self.server.requests
        )
        self.assertEqual(
            {x["component"]: x["status"] for x in r["download"]}["acts"], "resumed"
        )
        self.assertFalse(part.exists())
        self.assertEqual(self.composition(), {"acts": V1, "history": V1})

    def test_tampered_package_is_refused_and_deleted(self):
        m = json.loads((FIX["rel1"] / rd.MANIFEST).read_text(encoding="utf-8"))
        name = m["components"]["acts"]["file"]
        data = bytearray((FIX["rel1"] / name).read_bytes())
        data[-700] ^= 1
        self.server.publish(T1, FIX["rel1"], **{name: bytes(data)})
        code, r, _ = self.setup("--release-tag", T1, "--release-download")
        self.assertEqual(code, 5, r)
        self.assertIn("SHA-256", r["error"]["message"])
        folder = self.target / rd.DOWNLOADS / T1
        self.assertEqual(sorted(p.name for p in folder.glob(f"{name}*")), [])
        self.assertIsNone(self.active())

    def _resigned(self, folder, edit, key=None):
        """A release manifest edited and signed again (by the release key by default)."""
        m = json.loads((folder / rd.MANIFEST).read_text(encoding="utf-8"))
        edit(m)
        data = json.dumps(m, indent=1).encode()
        sig = pk.sign(data, key or FIX["key"], rd.SIG_SCHEMA, rd.SIGN_CONTEXT)
        return {rd.MANIFEST: data, rd.SIGNATURE: sig}

    def test_package_signed_by_another_key_is_refused(self):
        foreign = FIX["foreign"]
        name = json.loads((FIX["rel1"] / rd.MANIFEST).read_text())["components"][
            "acts"
        ]["file"]

        def swap(m):
            m["components"]["acts"].update(
                size=foreign.stat().st_size,
                sha256=pk.sha_file(foreign),
                manifest_sha256=pk.load_base(foreign)[1],
            )

        self.server.publish(
            T1,
            FIX["rel1"],
            **self._resigned(FIX["rel1"], swap),
            **{name: foreign.read_bytes()},
        )
        code, r, _ = self.setup("--release-tag", T1, "--release-download")
        self.assertEqual(code, 5, r)
        self.assertIn("untrusted key", json.dumps(r))
        self.assertIsNone(self.active())
        # also when that other key is trusted: the release names its own key
        self.dev += ["--dev-trust-key", FIX["other_hex"]]
        code, r, _ = self.setup("--release-tag", T1, "--release-download")
        self.assertEqual(code, 5, r)
        self.assertIn("signed by key", json.dumps(r))
        self.assertIsNone(self.active())

    def test_swapped_or_tampered_manifest_is_refused(self):
        rel1, rel2 = FIX["rel1"], FIX["rel2"]
        manifest = (rel1 / rd.MANIFEST).read_bytes()
        cases = {
            # release 1 served as release 2 (valid signature, other tag)
            "swapped manifest": {
                rd.MANIFEST: manifest,
                rd.SIGNATURE: (rel1 / rd.SIGNATURE).read_bytes(),
            },
            # manifest changed after signing
            "invalid signature": {
                rd.MANIFEST: manifest.replace(b'"dev"', b'"dev" ', 1)
            },
            # signature of another release
            "invalid signature ": {rd.SIGNATURE: (rel1 / rd.SIGNATURE).read_bytes()},
            # a valid signature by a key nobody trusts
            "untrusted key": self._resigned(rel2, lambda m: None, FIX["other"]),
            # a dev key claiming production
            "says production": self._resigned(
                rel2, lambda m: m.update(signing="production")
            ),
            # code too old for the release
            "update the code": self._resigned(
                rel2, lambda m: m["code"].update(min_version="99.0.0")
            ),
        }
        for expected, replace in cases.items():
            with self.subTest(expected):
                self.server.assets.clear()
                self.server.publish(T2, rel2, **replace)
                code, r, _ = self.setup("--release-tag", T2, "--release-download")
                self.assertEqual(code, 5, r)
                self.assertIn(expected.strip(), r["error"]["message"])
                self.assertEqual(
                    self.server.fetched()[-2:],
                    [f"/objects/{T2}/{rd.MANIFEST}", f"/objects/{T2}/{rd.SIGNATURE}"],
                )
                self.assertEqual(self.server.downloads(), [])  # no package fetched
                self.assertFalse(self.target.exists())
        self.server.assets.clear()
        self.server.publish(T2, rel2)
        del self.server.assets[(T2, rd.SIGNATURE)]
        code, r, _ = self.setup("--release-tag", T2, "--release-download")
        self.assertEqual(code, 5, r)
        self.assertIn("unsigned release manifest", r["error"]["message"])

    def test_redirect_outside_github_is_refused(self):
        self.server.publish(T1, FIX["rel1"])
        self.server.redirect_to = "http://evil.invalid/asset"
        code, r, _ = self.setup("--release-tag", T1, "--release-download")
        self.assertEqual(code, 5, r)
        self.assertIn("redirect outside GitHub", r["error"]["message"])


def sp_json(argv):
    code, out, _ = run(argv)
    return code, json.loads(out)


if __name__ == "__main__":
    unittest.main()
