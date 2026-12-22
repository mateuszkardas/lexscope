"""Signed packages, verified installation, rollback and embedding modes (N06, PACKAGES.md).

Synthetic releases built with the project's own tools in temporary directories. The
signing key is a TEST key generated here for this run only; no production key exists.
No network, no GPU, no real model: a word-level tokenizer and a stub ONNX session stand
in for MMLW.
"""

import hashlib
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from test_interfaces import ACTS, ACTS2, make_release
from tools import embeddings
from tools import packages as pk

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
SEMANTIC = all(
    importlib.util.find_spec(m)
    for m in ("numpy", "onnxruntime", "tokenizers", "morfeusz2")
)
FIX = {}


def pem(private):
    return private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def trust_for(private):
    raw = pk.public_bytes(private)
    return pk.Trust(
        {pk.key_id(raw): {"key": raw, "name": "test", "dev": True}}, dev=True
    )


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    FIX["tmp"] = tmp
    FIX["base"] = base
    FIX["r1"] = base / "src" / "r1"
    FIX["r2"] = base / "src" / "r2"
    make_release(FIX["r1"])
    make_release(FIX["r2"], ACTS2, previous=FIX["r1"])
    key = ed25519.Ed25519PrivateKey.generate()  # TEST key, lives only in this temp dir
    FIX["key"] = key
    FIX["key_pem"] = base / "keys" / "TEST-ONLY-ed25519.pem"
    FIX["key_pem"].parent.mkdir()
    FIX["key_pem"].write_bytes(pem(key))
    FIX["trust"] = trust_for(key)
    out = base / "pkgs"
    out.mkdir()
    FIX["acts1"] = build(
        "r1", "acts", "1", out / "acts-1.tar", created="2026-12-01T00:00:00Z"
    )
    FIX["acts2"] = build(
        "r2", "acts", "2", out / "acts-2.tar", created="2026-12-02T00:00:00Z"
    )
    FIX["hist1"] = build("r1", "history", "1", out / "history-1.tar")


def tearDownModule():
    FIX["tmp"].cleanup()


def build(release, component, version, out, **kw):
    kw.setdefault("sign_key", FIX["key_pem"])
    src = FIX[release] if isinstance(release, str) else release
    pk.build(src, component, out, version, **kw)
    return out


def tree(folder):
    out = {}
    for p in sorted(Path(folder).rglob("*")):
        st = p.lstat()
        out[str(p.relative_to(folder))] = (
            st.st_size,
            st.st_mtime_ns,
            p.read_bytes() if p.is_file() else None,
        )
    return out


def manifest_of(path):
    with tarfile.open(path) as tar:
        return json.loads(tar.extractfile(pk.MANIFEST).read())


def find(release, query, mode="hybrid", model=None):
    from tools.explorer import Explorer

    return Explorer(release, model).find(query, 10, mode)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.tmp / "dane użytkownika"
        self.trust = FIX["trust"]

    def install(self, path, **kw):
        return pk.install(path, self.target, kw.pop("trust", self.trust), **kw)

    def active(self):
        from tools import pipeline

        return pipeline.active(self.target / "releases" / "ACTIVE")

    def assert_untouched(self, before=None):
        """Nothing activated and no staging left behind."""
        self.assertIsNone(self.active())
        store = self.target / "packages"
        if store.is_dir():
            self.assertEqual(list(store.glob(".staging-*")), [])
            self.assertEqual([p.name for p in store.iterdir() if p.name != ".lock"], [])


class TestEd25519(unittest.TestCase):
    """RFC 8032 section 7.1 test vectors through the library used for verification."""

    VECTORS = (
        (
            "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
            "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
            "",
            (
                "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
                "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
            ),
        ),
        (
            "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
            "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
            "72",
            (
                "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
                "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
            ),
        ),
        (
            "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
            "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
            "af82",
            (
                "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
                "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"
            ),
        ),
    )

    def test_rfc8032_vectors(self):
        from cryptography.exceptions import InvalidSignature

        for secret, public, message, signature in self.VECTORS:
            priv = ed25519.Ed25519PrivateKey.from_private_bytes(bytes.fromhex(secret))
            self.assertEqual(pk.public_bytes(priv).hex(), public)
            self.assertEqual(priv.sign(bytes.fromhex(message)).hex(), signature)
            pub = ed25519.Ed25519PublicKey.from_public_bytes(bytes.fromhex(public))
            pub.verify(bytes.fromhex(signature), bytes.fromhex(message))
            with self.assertRaises(InvalidSignature):
                pub.verify(bytes.fromhex(signature), bytes.fromhex(message) + b"x")


class TestTrust(Base):
    def test_production_slot_is_empty_and_everything_is_refused(self):
        config = json.loads(pk.KEYS.read_text())
        self.assertEqual(config["keys"][0]["status"], "not_yet_published")
        self.assertIsNone(config["keys"][0]["public_key"])
        self.assertEqual(pk.configured_keys(), {})
        production = pk.Trust.from_config()
        with self.assertRaisesRegex(pk.Refused, "untrusted key"):
            self.install(FIX["acts1"], trust=production)
        self.assert_untouched()

    def test_dev_keys_need_the_dev_flag(self):
        raw = pk.public_bytes(FIX["key"]).hex()
        with self.assertRaisesRegex(pk.PackageError, "need --dev"):
            pk.Trust.from_config(dev_keys=[raw])
        with self.assertRaisesRegex(pk.PackageError, "need --dev"):
            pk.Trust.from_config(allow_unsigned=True)
        self.assertTrue(pk.Trust.from_config(dev=True, dev_keys=[raw]).keys)

    def test_unsigned_package_refused_without_dev(self):
        unsigned = build("r1", "acts", "1", self.tmp / "u.tar", sign_key=None)
        with self.assertRaisesRegex(pk.Refused, "unsigned"):
            self.install(unsigned)
        self.assert_untouched()
        dev = pk.Trust(allow_unsigned=True, dev=True)
        self.assertEqual(
            self.install(unsigned, trust=dev)["signature"]["status"], "unsigned_dev"
        )


class TestBuild(Base):
    def test_manifest_and_read_only_source(self):
        before = tree(FIX["r1"])
        out = build("r1", "acts", "v-1", self.tmp / "acts.tar")
        self.assertEqual(tree(FIX["r1"]), before)
        with tarfile.open(out) as tar:
            names = tar.getnames()
            manifest = json.loads(tar.extractfile(pk.MANIFEST).read())
        self.assertIn(pk.SIGNATURE, names)
        self.assertEqual(manifest["schema"], pk.SCHEMA)
        self.assertEqual((manifest["component"], manifest["version"]), ("acts", "v-1"))
        self.assertEqual(manifest["scope"]["as_of"], "2026-12-15")
        self.assertEqual(manifest["counts"]["acts.sqlite"]["acts"], len(ACTS))
        self.assertGreater(manifest["counts"]["units.sqlite"]["units"], 10)
        files = {f["path"]: f for f in manifest["files"]}
        self.assertEqual(
            files["units.sqlite"]["sha256"],
            hashlib.sha256((FIX["r1"] / "units.sqlite").read_bytes()).hexdigest(),
        )
        self.assertEqual(
            manifest["totals"]["bytes"], sum(f["size"] for f in files.values())
        )
        self.assertEqual(manifest["compat"]["component_schema"], "acts-1")
        self.assertIn("units", manifest["compat"]["sqlite"]["units.sqlite"]["tables"])
        hist = manifest_of(FIX["hist1"])
        self.assertEqual(
            hist["compat"]["requires"]["acts"]["units.sqlite"],
            files["units.sqlite"]["sha256"],
        )

    def test_dry_run_measures_without_writing(self):
        before = tree(FIX["r1"])
        m = pk.measure(FIX["r1"], "acts")
        self.assertEqual(tree(FIX["r1"]), before)
        self.assertEqual(
            m["totals"]["bytes"],
            sum((FIX["r1"] / f["path"]).stat().st_size for f in m["files"]),
        )

    def test_never_overwrites_and_never_writes_into_the_release(self):
        with self.assertRaisesRegex(pk.PackageError, "never overwritten"):
            build("r1", "acts", "1", FIX["acts1"])
        with self.assertRaisesRegex(pk.PackageError, "outside the source release"):
            build("r1", "acts", "1", FIX["r1"] / "x.tar")


class TestInstall(Base):
    def test_install_without_model_text_search_works(self):
        report = self.install(FIX["acts1"])
        self.assertTrue(report["activated"])
        self.assertEqual(report["signature"]["status"], "verified_dev_key")
        release = self.active()
        self.assertEqual(release.parent, self.target / "releases")
        result = find(release, "rozwiązać umowę bez wypowiedzenia")
        self.assertEqual(result["mode"], "text")  # hybrid without vectors falls back
        self.assertTrue(result["results"])
        info = embeddings.resolve("auto", release)
        self.assertEqual(info["resolved"], "off")
        self.assertIn("FTS5", info["reasons"][-1])
        # The composed release is hard links into the store, not copies.
        stored = Path(report["dir"]) / pk.PAYLOAD / "units.sqlite"
        self.assertTrue(os.path.samefile(stored, release / "units.sqlite"))

    def test_second_install_does_no_work(self):
        self.install(FIX["acts1"])
        log = (self.target / "releases" / "ACTIVE.log").read_text()
        before = tree(self.target)
        with patch.object(pk, "stream_copy", side_effect=AssertionError("unpacked")):
            report = self.install(FIX["acts1"])
        self.assertEqual(report["stored"], "already")
        self.assertFalse(report["changed"])
        self.assertEqual((self.target / "releases" / "ACTIVE.log").read_text(), log)
        after = tree(self.target)
        for lock in ("packages/.lock", "releases/.ACTIVE.lock"):
            after.pop(lock, None), before.pop(lock, None)
        self.assertEqual(after, before)

    def test_update_and_rollback(self):
        self.install(FIX["acts1"])
        first = self.active()
        self.assertFalse(find(first, "trener kadry licencję", "text")["results"])
        report = self.install(FIX["acts2"])
        self.assertTrue(report["changed"])
        second = self.active()
        self.assertNotEqual(first, second)
        hit = find(second, "trener kadry licencję", "text")["results"][0]
        self.assertEqual(hit["label"], "Art. 38b")
        self.assertTrue(first.is_dir())  # previous version kept
        back = pk.rollback(self.target)
        self.assertTrue(back["changed"])
        self.assertEqual(self.active(), first)
        self.assertFalse(find(first, "trener kadry licencję", "text")["results"])
        # --to accepts the bare release name as written in releases/ACTIVE (N12).
        self.assertEqual(pk.rollback(self.target, second.name)["active"], str(second))
        self.assertEqual(pk.rollback(self.target, first.name)["active"], str(first))
        # The update is still stored; installing it again re-activates without unpacking.
        with patch.object(pk, "stream_copy", side_effect=AssertionError("unpacked")):
            again = self.install(FIX["acts2"])
        self.assertEqual(self.active(), second)
        self.assertEqual(again["stored"], "already")

    def test_downgrade_needs_a_flag(self):
        self.install(FIX["acts2"])
        with self.assertRaisesRegex(pk.Refused, "older"):
            self.install(FIX["acts1"])
        self.assertTrue(self.install(FIX["acts1"], allow_downgrade=True)["changed"])

    def test_delta_update_ships_changed_files_only(self):
        delta = build("r2", "acts", "2d", self.tmp / "acts-2d.tar", base=FIX["acts1"])
        m = manifest_of(delta)
        carried = [f["path"] for f in m["files"] if f.get("from_base")]
        self.assertTrue(carried)
        self.assertLess(m["totals"]["shipped_bytes"], m["totals"]["bytes"])
        with self.assertRaisesRegex(pk.Refused, "base version"):
            self.install(delta)  # fresh target: the unchanged files are not installed
        self.assert_untouched()
        self.install(FIX["acts1"])
        report = self.install(delta)
        self.assertGreaterEqual(report["linked_files"], len(carried))
        self.assertTrue(find(self.active(), "trener kadry licencję", "text")["results"])

    def test_history_follows_its_acts(self):
        with self.assertRaisesRegex(pk.Refused, "acts package before"):
            self.install(FIX["hist1"])
        self.install(FIX["acts1"])
        self.assertNotIn("history", pk.composition(self.active()))
        report = self.install(FIX["hist1"])
        self.assertTrue(report["changed"])
        self.assertTrue((self.active() / "notices.sqlite").is_file())
        # New acts: history of the old units cannot stay (Explorer would refuse it).
        report = self.install(FIX["acts2"])
        self.assertEqual(report["dropped"], ["history"])
        self.assertFalse((self.active() / "notices.sqlite").exists())
        # identity.sqlite travels with the acts it describes (lite-1).
        self.assertTrue((self.active() / "identity.sqlite").is_file())
        find(self.active(), "sport", "text")

    def test_cli_install_status_and_rollback(self):
        key = pk.public_bytes(FIX["key"]).hex()
        base = [sys.executable, CLI, "package"]
        common = ["--target", str(self.target), "--json"]
        p = subprocess.run(
            [*base, "install", str(FIX["acts1"]), *common],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        self.assertEqual(p.returncode, 3, p.stderr)  # production trust: refused
        self.assertIn("untrusted key", json.loads(p.stdout)["error"])
        for pkg in (FIX["acts1"], FIX["acts2"]):
            p = subprocess.run(
                [*base, "install", str(pkg), "--dev", "--dev-trust-key", key, *common],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                check=False,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
        p = subprocess.run(
            [
                *base,
                "verify",
                str(FIX["acts2"]),
                "--dev",
                "--dev-trust-key",
                key,
                "--json",
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["verified_files"], 6 + 3)  # + LICENSES/
        status = json.loads(
            subprocess.run(
                [*base, "status", *common], capture_output=True, text=True, check=True
            ).stdout
        )
        self.assertEqual(len(status["store"]["acts"]), 2)
        self.assertEqual(status["active_packages"]["acts"]["version"], "2")
        p = subprocess.run(
            [*base, "rollback", *common], capture_output=True, text=True, check=False
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(pk.composition(self.active())["acts"]["version"], "1")


class TestRefusals(Base):
    def test_truncated_archive(self):
        bad = self.tmp / "truncated.tar"
        data = FIX["acts1"].read_bytes()
        bad.write_bytes(data[: len(data) // 2])
        with self.assertRaises(pk.Refused):
            self.install(bad)
        self.assert_untouched()

    def test_flipped_payload_byte(self):
        bad = self.tmp / "flipped.tar"
        shutil.copy(FIX["acts1"], bad)
        with tarfile.open(bad) as tar:
            m = tar.getmember("payload/units.sqlite")
        with bad.open("r+b") as f:
            f.seek(m.offset_data + m.size // 2)
            byte = f.read(1)
            f.seek(-1, 1)
            f.write(bytes([byte[0] ^ 0xFF]))
        with self.assertRaisesRegex(pk.Refused, "SHA-256 mismatch: units.sqlite"):
            self.install(bad)
        self.assert_untouched()
        pkg = pk.inspect(bad, self.trust)
        try:
            with self.assertRaisesRegex(pk.Refused, "SHA-256 mismatch"):
                pk.verify_payload(pkg)
        finally:
            pkg.close()

    def test_corrupt_sqlite_is_caught_before_activation(self):
        src = self.tmp / "broken-release"
        shutil.copytree(FIX["r1"], src)
        path = src / "relations.sqlite"
        with sqlite3.connect(path) as db:
            page = db.execute("PRAGMA page_size").fetchone()[0]
        data = bytearray(path.read_bytes())
        for i in range(page * 2, len(data)):  # every page after the second one
            data[i] = (i * 7) & 0xFF
        path.write_bytes(bytes(data))
        signed = build(src, "acts", "bad", self.tmp / "bad.tar")  # valid signature
        with self.assertRaisesRegex(
            pk.Refused, "integrity check failed: relations.sqlite"
        ):
            self.install(signed)
        self.assert_untouched()

    def test_member_larger_than_manifest(self):
        folder = self.tmp / "dir-pkg"
        build("r1", "acts", "1", folder, fmt="dir")
        with (folder / "payload" / "sync.json").open("ab") as f:
            f.write(b" ")
        with self.assertRaisesRegex(pk.Refused, "the manifest says"):
            self.install(folder)
        self.assert_untouched()

    def evil_tar(self, name, member, data=b"x", sign=True):
        """A signed manifest and one crafted member."""
        path = self.tmp / name
        manifest = {
            "schema": pk.SCHEMA,
            "format": 1,
            "component": "acts",
            "version": "1",
            "created": "2026-12-15T00:00:00Z",
            "files": [{"path": "acts.sqlite", "size": 1, "sha256": "0" * 64}],
            "totals": {"files": 1, "bytes": 1},
        }
        raw = json.dumps(manifest).encode()
        with tarfile.open(path, "w") as tar:
            for meta, body in (
                (pk.MANIFEST, raw),
                (pk.SIGNATURE, pk.sign(raw, FIX["key"])),
            ):
                info = tarfile.TarInfo(meta)
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
            member.size = len(data) if member.isreg() else 0
            tar.addfile(member, io.BytesIO(data) if member.isreg() else None)
        return path

    def test_path_traversal_and_links(self):
        outside = self.tmp / "evil"
        cases = {
            "dotdot": tarfile.TarInfo("payload/../../evil"),
            "absolute": tarfile.TarInfo(str(outside)),
            "backslash": tarfile.TarInfo("payload\\..\\..\\evil"),
        }
        link = tarfile.TarInfo("payload/acts.sqlite")
        link.type, link.linkname = tarfile.SYMTYPE, str(outside)
        cases["symlink"] = link
        hard = tarfile.TarInfo("payload/acts.sqlite")
        hard.type, hard.linkname = tarfile.LNKTYPE, "../../evil"
        cases["hardlink"] = hard
        dev = tarfile.TarInfo("payload/acts.sqlite")
        dev.type = tarfile.CHRTYPE
        cases["device"] = dev
        for name, member in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(pk.Refused, "unsafe path|link|device"):
                    self.install(self.evil_tar(name + ".tar", member))
                self.assertFalse(outside.exists())
                self.assertFalse((self.target.parent / "evil").exists())
                self.assert_untouched()

    def test_duplicate_member_names(self):
        path = self.evil_tar("dup.tar", tarfile.TarInfo("payload/acts.sqlite"))
        with tarfile.open(path, "a") as tar:
            info = tarfile.TarInfo("payload/acts.sqlite")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"y"))
        with self.assertRaisesRegex(pk.Refused, "duplicate"):
            self.install(path)
        folded = self.evil_tar("case.tar", tarfile.TarInfo("payload/acts.sqlite"))
        with tarfile.open(folded, "a") as tar:
            info = tarfile.TarInfo("payload/ACTS.sqlite")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"y"))
        with self.assertRaisesRegex(pk.Refused, "duplicate"):
            self.install(folded)
        self.assert_untouched()

    def test_check_name_refuses_windows_unsafe_names(self):
        import tools.packages as pk

        bad = [
            "notes.txt:stream",
            "payload/notes.txt:stream",
            "same.txt.",
            "same.txt ",
            "CON",
            "con.txt",
            "NUL",
            "COM1",
            "com9.log",
            "PRN",
            "AUX",
            "LPT1",
            "a/b:c",
            "dir/CON",
            "trailing./x",
        ]
        for name in bad:
            with self.subTest(name=name), self.assertRaises(pk.Refused):
                pk.check_name(name)
        good = [
            "notes.txt",
            "payload/foo.txt",
            "a/b",
            "com10.txt",
            "context.txt",
            "CONSOLE.txt",
        ]
        for name in good:
            with self.subTest(name=name):
                self.assertEqual(pk.check_name(name), name)

    def test_symlink_in_directory_package(self):
        folder = self.tmp / "dir-pkg"
        build("r1", "acts", "1", folder, fmt="dir")
        (folder / "payload" / "sync.json").unlink()
        (folder / "payload" / "sync.json").symlink_to(FIX["r1"] / "sync.json")
        with self.assertRaisesRegex(pk.Refused, "link"):
            self.install(folder)
        self.assert_untouched()

    def test_invalid_signature(self):
        folder = self.tmp / "dir-pkg"
        build("r1", "acts", "1", folder, fmt="dir")
        manifest = folder / pk.MANIFEST
        original = manifest.read_bytes()
        manifest.write_bytes(original.replace(b'"version": "1"', b'"version": "9"'))
        with self.assertRaisesRegex(pk.Refused, "invalid signature"):
            self.install(folder)
        manifest.write_bytes(original)
        other = ed25519.Ed25519PrivateKey.generate()
        (folder / pk.SIGNATURE).write_bytes(pk.sign(original, other))
        with self.assertRaisesRegex(pk.Refused, "untrusted key"):
            self.install(folder)
        (folder / pk.SIGNATURE).write_bytes(b"{not json")
        with self.assertRaisesRegex(pk.Refused, "invalid signature file"):
            self.install(folder)
        self.assert_untouched()
        # The same files with the right signature install fine.
        (folder / pk.SIGNATURE).write_bytes(pk.sign(original, FIX["key"]))
        self.assertTrue(self.install(folder)["activated"])

    def test_newer_format_is_refused(self):
        folder = self.tmp / "dir-pkg"
        build("r1", "acts", "1", folder, fmt="dir")
        m = json.loads((folder / pk.MANIFEST).read_text())
        m["format"] = pk.FORMAT + 1
        raw = json.dumps(m).encode()
        (folder / pk.MANIFEST).write_bytes(raw)
        (folder / pk.SIGNATURE).write_bytes(pk.sign(raw, FIX["key"]))
        with self.assertRaisesRegex(pk.Refused, "update Lexscope"):
            self.install(folder)


@unittest.skipUnless(
    SEMANTIC, "needs the semantic extra (numpy, onnxruntime, tokenizers)"
)
class TestEmbeddings(Base):
    """Hybrid search on the composed release with a tiny word-level model."""

    def setUp(self):
        super().setUp()
        from test_vecstore import FakeEmbedder

        self.embedder = FakeEmbedder
        self.release = self.tmp / "with-vectors"
        shutil.copytree(FIX["r1"], self.release)
        self.model_a = self.make_model("a", b"weights-a")
        from tools import vecstore, verify_model

        vecstore.build(
            self.release,
            verify_model.manifest_for(self.model_a),
            self.model_a / "tokenizer.json",
            FakeEmbedder(),
            log=lambda *a, **k: None,
        )

    def make_model(self, name, weights, dim=8, model_name="test/mini-a"):
        """A model folder with lexscope-model.json, a real word-level tokenizer and a
        placeholder encoder.onnx (the ONNX session is replaced in the tests)."""
        from tokenizers import Tokenizer, models, pre_tokenizers

        from tools import units

        folder = self.tmp / "models" / name / "model"
        folder.mkdir(parents=True)
        vocab = {"<s>": 0, "<pad>": 1, "</s>": 2, "[UNK]": 3}
        with closing(units.ro(self.release / "units.sqlite")) as db:
            words = {
                w for (b,) in db.execute("SELECT body FROM units") for w in b.split()
            }
        with closing(units.ro(self.release / "acts.sqlite")) as db:
            words |= {
                w for (t,) in db.execute("SELECT title FROM acts") for w in t.split()
            }
        for w in ["passage:", "query:", *sorted(words)]:
            vocab.setdefault(w, len(vocab))
        tok = Tokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
        tok.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
        tok.save(str(folder / "tokenizer.json"))
        (folder / "encoder.onnx").write_bytes(
            b"placeholder, replaced by a stub session"
        )
        tok_sha = pk.sha_file(folder / "tokenizer.json")
        manifest = {
            "model": model_name,
            "revision": "f" * 40,
            "licence": "test fixture",
            "embedding": {
                "dim": dim,
                "pooling": "cls",
                "normalize": True,
                "query_prefix": "query: ",
                "passage_prefix": "passage: ",
                "max_length": 512,
                "vectors_format": "cls-v1-416-32",
                "special_ids": {"cls": 0, "pad": 1, "sep": 2},
            },
            "files": {
                "encoder.onnx": {
                    "sha256": pk.sha_file(folder / "encoder.onnx"),
                    "size": (folder / "encoder.onnx").stat().st_size,
                    "origin": "export",
                    "profile": "runtime",
                },
                "tokenizer.json": {
                    "sha256": tok_sha,
                    "size": (folder / "tokenizer.json").stat().st_size,
                    "origin": "upstream",
                    "profile": "runtime",
                },
                "model.safetensors": {
                    "sha256": hashlib.sha256(weights).hexdigest(),
                    "size": len(weights),
                    "origin": "upstream",
                    "profile": "build",
                },
            },
        }
        (folder / "lexscope-model.json").write_text(json.dumps(manifest))
        return folder

    def target_unit(self):
        from tools import units

        with closing(units.ro(self.release / "units.sqlite")) as db:
            return db.execute(
                "SELECT rowid,id FROM units WHERE eli='DU/2023/920' AND label='§ 1'"
            ).fetchone()

    def stub_session(self, release, model):
        """InferenceSession stand-in: every query embeds to the stored vector of one unit."""
        import numpy as np

        from tools import vecstore, verify_model

        rowid, _ = self.target_unit()
        index = vecstore.open_index(release, verify_model.manifest_for(model))
        for file, *_ in index.blocks:
            with np.load(file) as z:
                hit = np.flatnonzero(z["row"] == rowid)
                if len(hit):
                    vector = z["v"][hit[0]].astype(np.float32)
        dim = len(vector)

        class Output:
            shape = (None, dim)

        class Session:
            def __init__(self, *a, **k):
                pass

            def get_outputs(self):
                return [Output()]

            def run(self, _names, feeds):
                return [vector[None, :]]

        return Session

    def install_all(self, model):
        out = self.tmp / "pkgs"
        out.mkdir(exist_ok=True)
        n = len(list(out.iterdir()))
        acts = build(self.release, "acts", "1", out / f"acts{n}.tar")
        vectors = build(
            self.release, "vectors", "1", out / f"vec{n}.tar", model=self.model_a
        )
        mpkg = build(self.release, "model", "1", out / f"model{n}.tar", model=model)
        report = self.install(mpkg)
        self.assertFalse(report["activated"])  # a model alone is stored, not composed
        self.install(acts)
        self.assertEqual(self.install(mpkg)["stored"], "already")  # now it composes
        self.install(vectors)
        return self.active()

    def test_hybrid_on_small_sample(self):
        release = self.install_all(self.model_a)
        self.assertTrue((release / "model" / "tokenizer.json").is_file())
        info = embeddings.resolve("auto", release)
        self.assertEqual(info["resolved"], "hybrid", info)
        self.assertEqual(Path(info["model"]), release / "model")
        _rowid, uid = self.target_unit()
        session = self.stub_session(release, release / "model")
        with patch("onnxruntime.InferenceSession", session):
            explorer, info = embeddings.open_explorer(release, None, "auto")
            result = explorer.find("rekompensata za zgubione walizki", 5, "hybrid")
        self.assertEqual(info["resolved"], "hybrid")
        self.assertEqual(result["mode"], "hybrid")
        top = result["results"][0]
        self.assertEqual(top["id"], uid)
        self.assertIn("semantic", top["matches"])
        # off keeps FTS5 even with a matching model installed
        self.assertEqual(embeddings.resolve("off", release)["resolved"], "off")

    def test_model_mismatch_falls_back_to_text(self):
        other = self.make_model("b", b"weights-b")  # same name space, other weights
        release = self.install_all(other)
        info = embeddings.resolve("auto", release)
        self.assertEqual(info["resolved"], "off")
        text = " ".join(info["reasons"])
        self.assertIn("different model space", text)
        self.assertIn("FTS5", text)
        explorer, info = embeddings.open_explorer(release, None, "on")
        result = explorer.find("rozwiązać umowę bez wypowiedzenia", 5, "hybrid")
        self.assertEqual(result["mode"], "text")
        self.assertTrue(result["results"])
        # The vector search itself refuses the mixed space, too.
        from tools.retrieval import Finder

        with self.assertRaisesRegex(ValueError, "different model space|does not match"):
            Finder(release, release / "model")

    def test_dimension_and_tokenizer_mismatch(self):
        wide = self.make_model("c", b"weights-a", dim=16)
        self.assertTrue(
            any(
                "dim" in p or "model space" in p
                for p in embeddings.compatibility(self.release, wide)
            )
        )
        changed = self.make_model("d", b"weights-a")
        tok = changed / "tokenizer.json"
        data = json.loads(tok.read_text())
        vocab = data["model"]["vocab"]
        vocab["passage:"], vocab["query:"] = vocab["query:"], vocab["passage:"]
        tok.write_text(json.dumps(data))
        m = json.loads((changed / "lexscope-model.json").read_text())
        m["files"]["tokenizer.json"]["size"] = tok.stat().st_size
        (changed / "lexscope-model.json").write_text(json.dumps(m))
        problems = embeddings.compatibility(self.release, changed)
        self.assertTrue(any("tokenizer" in p for p in problems), problems)

    def test_cli_auto_with_unloadable_model_explains_fallback(self):
        release = self.install_all(self.model_a)
        p = subprocess.run(
            [
                sys.executable,
                CLI,
                "--release",
                str(release),
                "--embeddings",
                "auto",
                "find",
                "rozwiązać umowę bez wypowiedzenia",
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            check=False,
            env={**os.environ, "HF_HUB_OFFLINE": "1"},
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["mode"], "text")
        self.assertEqual(data["embeddings"]["resolved"], "off")
        self.assertIn("model failed to load", " ".join(data["embeddings"]["reasons"]))
        self.assertIn("embeddings:", p.stderr)


class TestSetupSizes(Base):
    def test_setup_dry_run_takes_sizes_from_the_package_manifest(self):
        from test_setup_plan import run_json

        code, s = run_json(
            [
                "--db",
                str(self.tmp / "law.sqlite"),
                "setup",
                "--dry-run",
                "--target",
                str(self.target),
                "--package",
                str(FIX["acts1"]),
            ]
        )
        self.assertIn(code, (0, 3), s)
        acts = {c["id"]: c for c in s["plan"]["components"]}["acts"]
        manifest = manifest_of(FIX["acts1"])
        self.assertEqual(
            acts["sizes"]["unpacked"]["bytes"], manifest["totals"]["bytes"]
        )
        self.assertEqual(
            acts["sizes"]["transfer"]["bytes"], FIX["acts1"].stat().st_size
        )
        self.assertEqual(acts["source"]["status"], "local_package")
        self.assertIn("untrusted key", acts["source"]["signature"])
        step = {x["id"]: x for x in s["plan"]["steps"]}["install_acts"]
        self.assertIn("package install", step["command"])
        self.assertNotIn("acts", s["plan"]["unavailable"])
        self.assertFalse(self.target.exists())  # dry run created nothing


if __name__ == "__main__":
    unittest.main()
