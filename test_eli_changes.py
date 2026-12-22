"""ELI changes feed client and classification (beta.3 U03, tools/eli_changes.py).

Offline and deterministic: recorded ELI records (test_sync_items.json, trimmed from the
real /changes/acts answer of 21.12.2026) served by a fake transport, and a tiny base
release built here with the project's own units and identity builders. The helpers are
shared with test_overlay.py.
"""

import hashlib
import json
import sqlite3
import ssl
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, unquote, urlsplit

from tools import eli_changes as ec
from tools.pdftext import PdfText

ROOT = Path(__file__).resolve().parent
RECORDED = json.loads((ROOT / "test_sync_items.json").read_text(encoding="utf-8"))
ITEMS = {i["ELI"]: i for i in RECORDED["items"]}
HEAD, TAIL = b"%PDF-1.4\n", b"\n%%EOF\n"

TEXT_724 = (
    "USTAWA\nz dnia 21 sierpnia 1997 r.\no ochronie zwierząt\f"
    "Art. 1. 1. Zwierzę, jako istota żyjąca, zdolna do odczuwania cierpienia, nie jest "
    "rzeczą. Człowiek jest mu winien poszanowanie, ochronę i opiekę.\n"
    "Art. 2. Ustawa reguluje postępowanie ze zwierzętami kręgowymi, w tym kręgowymi "
    "laboratoryjnymi.\f"
    "Art. 3. Przepisy ustawy stosuje się odpowiednio do zwierząt bezdomnych.\f"
)
TEXT_724_NEW = TEXT_724.replace(
    "Art. 3. Przepisy",
    "Art. 2a. Zakazuje się trzymania psów na uwięzi dłużej niż dwanaście godzin na dobę "
    "oraz na uwięzi krótszej niż sześć metrów.\nArt. 3. Przepisy",
)
TEXT_679 = (
    "USTAWA\nz dnia 21 sierpnia 1997 r.\no ograniczeniu prowadzenia działalności "
    "gospodarczej przez osoby pełniące funkcje publiczne\f"
    "Art. 1. Ustawa określa ograniczenia prowadzenia działalności gospodarczej przez "
    "osoby pełniące funkcje publiczne.\fArt. 2. Przepisy stosuje się do posłów.\f"
)
TEXT_880 = (
    "USTAWA\nz dnia 16 kwietnia 2004 r.\no ochronie przyrody\f"
    "Art. 1. Ustawa określa cele, zasady i formy ochrony przyrody żywej i nieożywionej "
    "oraz krajobrazu.\fArt. 2. Ochrona przyrody polega na zachowaniu dziko występujących "
    "roślin.\f"
)
TEXT_1496 = (
    "ROZPORZĄDZENIE\nPREZESA RADY MINISTRÓW\nz dnia 7 listopada 2006 r.\f"
    "§ 1. Czas służby funkcjonariusza nie może przekraczać przeciętnie 40 godzin "
    "tygodniowo.\f§ 2. Rozporządzenie wchodzi w życie po upływie 14 dni.\f"
)
TEXT_1990 = "USTAWA\nz dnia 1 stycznia 1990 r.\fArt. 1. Uchylona ustawa testowa.\f"
TEXT_1686 = (
    "USTAWA\nz dnia 19 listopada 2026 r.\no zmianie ustawy o ochronie przyrody oraz "
    "niektórych innych ustaw\fArt. 1. W ustawie z dnia 16 kwietnia 2004 r. o ochronie "
    "przyrody wprowadza się zmiany dotyczące parków krajobrazowych.\n"
    "Art. 2. Ustawa wchodzi w życie z dniem 1 stycznia 2028 r.\f"
)
TEXT_1695 = (
    "ROZPORZĄDZENIE\nMINISTRA FINANSÓW I GOSPODARKI\nz dnia 10 grudnia 2026 r.\nw "
    "sprawie zwolnień\f§ 1. Zwalnia się z obowiązku prowadzenia ewidencji przy użyciu "
    "kas rejestrujących podatników sprzedających bilety komunikacji miejskiej.\f"
    "§ 2. Rozporządzenie wchodzi w życie z dniem 1 stycznia 2027 r.\f"
)
SCAN = "SKAN bez warstwy tekstowej"

# eli: (type, kind, variant, status, change_date, scope, title, text)
BASE_ACTS = {
    "DU/1997/724": (
        "Ustawa",
        "statute",
        "U",
        "akt posiada tekst jednolity",
        "2026-12-01T09:00:00",
        None,
        "Ustawa z dnia 21 sierpnia 1997 r. o ochronie zwierząt.",
        TEXT_724,
    ),
    "DU/1997/679": (
        "Ustawa",
        "statute",
        "U",
        "akt posiada tekst jednolity",
        "2026-12-02T09:00:00",
        None,
        (
            "Ustawa z dnia 21 sierpnia 1997 r. o ograniczeniu prowadzenia działalności "
            "gospodarczej przez osoby pełniące funkcje publiczne."
        ),
        TEXT_679,
    ),
    "DU/2004/880": (
        "Ustawa",
        "statute",
        "O",
        "obowiązujący",
        "2026-12-03T09:00:00",
        None,
        "Ustawa z dnia 16 kwietnia 2004 r. o ochronie przyrody.",
        TEXT_880,
    ),
    "DU/2006/1496": (
        "Rozporządzenie",
        "regulation",
        "O",
        "obowiązujący",
        "2026-12-04T09:00:00",
        None,
        (
            "Rozporządzenie Prezesa Rady Ministrów z dnia 7 listopada 2006 r. w sprawie "
            "rozkładu czasu służby funkcjonariuszy Centralnego Biura Antykorupcyjnego"
        ),
        TEXT_1496,
    ),
    "DU/1990/1": (
        "Ustawa",
        "statute",
        "O",
        "uchylony",
        "2026-12-15T11:51:01",
        "history",
        "Ustawa z dnia 1 stycznia 1990 r. testowa",
        TEXT_1990,
    ),
}
# Acts the base knows from ELI lists without a text (relations.sqlite nodes).
NODES = {"DU/2018/2255": ("Rozporządzenie", "obowiązujący")}
NOTICES = {
    "DU/1997/724": ["DU/2026/1485", "DU/2023/1580", "DU/2022/572", "DU/2020/638"],
    "DU/1997/679": ["DU/2025/499", "DU/2023/1090", "DU/2022/1110"],
}


def fake_pdf(text):
    return HEAD + text.encode() + TAIL


def fake_extract(path):
    raw = Path(path).read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    text = raw[len(HEAD) : -len(TAIL)].decode()
    if text.startswith("SKAN"):
        return PdfText("", 1, "fake", digest, ["empty"], True)
    if text.startswith("ZEPSUTY"):
        raise RuntimeError("damaged PDF")
    pages = text.split("\f")
    if pages and pages[-1] == "":
        pages.pop()
    return PdfText(text, len(pages), "fake", digest, [], False)


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def make_base(target, acts=BASE_ACTS):
    """A minimal installed base: D/releases/ACTIVE -> r1 with acts, units, identity,
    relations and lookup, built like a release (units.build, identity.build)."""
    from tools import identity, retrieval, units

    rel = Path(target) / "releases" / "r1"
    (rel / "texts").mkdir(parents=True)
    manifest, audit = [], []
    with closing(sqlite3.connect(rel / "acts.sqlite")) as db:
        db.executescript(
            "CREATE TABLE acts(eli TEXT PRIMARY KEY,kind TEXT,title TEXT,entry TEXT,"
            "source TEXT,pdf_sha256 TEXT,text_sha256 TEXT,pages INTEGER,tokens INTEGER,"
            "amendments INTEGER,flags TEXT,metadata TEXT);"
            "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);"
            "INSERT INTO meta VALUES('as_of','2026-12-16'),('release','test-base'),"
            "('format','lexscope-lite-1');"
        )
        for eli, (
            typ,
            kind,
            variant,
            status,
            stamp,
            scope,
            title,
            text,
        ) in acts.items():
            name = eli.replace("/", "-")
            pdf = fake_pdf(text)
            pdf_sha = hashlib.sha256(pdf).hexdigest()
            text_sha = hashlib.sha256(text.encode()).hexdigest()
            (rel / "texts" / f"{name}.txt").write_text(
                text, encoding="utf-8", newline="\n"
            )
            src = f"{name}-{variant}.pdf"
            manifest.append(
                {
                    "eli": eli,
                    "src": src,
                    "file": f"{name}.txt",
                    "pdf_sha256": pdf_sha,
                    "sha256": text_sha,
                    "flags": [],
                    "kind": variant,
                    "type": typ,
                    "pages": text.count("\f"),
                }
            )
            audit.append({"eli": eli, "flags": [], "amending_acts": 0})
            meta = {
                "eli": eli,
                "kind": kind,
                "title": title,
                "status": status,
                "promulgation": "2000-01-01",
                "change_date": stamp,
                **({"scope": scope} if scope else {}),
                "pdf": src,
                "pdf_size": len(pdf),
            }
            db.execute(
                "INSERT INTO acts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    eli,
                    kind,
                    title,
                    "2000-01-01",
                    src,
                    pdf_sha,
                    text_sha,
                    text.count("\f"),
                    len(text.split()),
                    0,
                    "[]",
                    json.dumps(meta, ensure_ascii=False),
                ),
            )
        db.commit()
    write_jsonl(rel / "texts/manifest.jsonl", manifest)
    write_jsonl(rel / "audit/acts/acts.jsonl", audit)
    units.build(rel, rel / "units.sqlite")
    identity.build(rel, release="test-base")
    with closing(sqlite3.connect(rel / "relations.sqlite")) as db:
        db.executescript(
            "CREATE TABLE nodes(eli TEXT PRIMARY KEY,title TEXT,status TEXT,kind TEXT,"
            "published TEXT,signed TEXT);"
            "CREATE TABLE edges(src TEXT,rel TEXT,dst TEXT,art TEXT,event_date TEXT,"
            "ordinal INTEGER,PRIMARY KEY(src,rel,ordinal));"
        )
        for eli, a in acts.items():
            db.execute(
                "INSERT INTO nodes VALUES(?,?,?,?,?,?)",
                (eli, a[6], a[3], a[0], None, None),
            )
        for eli, (typ, status) in NODES.items():
            db.execute(
                "INSERT INTO nodes VALUES(?,?,?,?,?,?)",
                (eli, "", status, typ, None, None),
            )
        for src, dsts in NOTICES.items():
            db.executemany(
                "INSERT INTO edges VALUES(?,?,?,?,?,?)",
                [
                    (src, "Inf. o tekście jednolitym", d, None, None, i)
                    for i, d in enumerate(dsts)
                ],
            )
        db.commit()
    retrieval.index(rel)
    (Path(target) / "releases" / "ACTIVE").write_text("r1\n")
    return rel


class FixtureTextTests(unittest.TestCase):
    """Text files on disk must match the sha256 declared for them in the manifest."""

    def test_texts_match_manifest_sha256(self):
        with tempfile.TemporaryDirectory() as tmp:
            rel = make_base(Path(tmp))
            lines = (rel / "texts" / "manifest.jsonl").read_text(encoding="utf-8")
            rows = [json.loads(line) for line in lines.splitlines()]
            self.assertTrue(rows)
            for r in rows:
                with self.subTest(eli=r["eli"]):
                    raw = (rel / "texts" / r["file"]).read_bytes()
                    self.assertEqual(hashlib.sha256(raw).hexdigest(), r["sha256"])


class FakeEli:
    """Transport for ec.Client: the changes feed from `items`, PDFs from `pdfs`
    {(eli, variant): bytes}. fail: {substring of URL: exception or callable}."""

    def __init__(self, items, pdfs=None):
        self.items = [dict(i) for i in items]
        self.pdfs = dict(pdfs or {})
        self.fail = {}
        self.calls = []
        self.offline = False

    def __call__(self, url, cap, accept):
        self.calls.append(url)
        if not url.startswith(ec.API):
            raise AssertionError(f"request outside the ELI API: {url}")
        if self.offline:
            raise URLError("Temporary failure in name resolution")
        for key, exc in self.fail.items():
            if key in url:
                raise exc() if callable(exc) else exc
        parts = urlsplit(url)
        if parts.path.endswith("/changes/acts"):
            q = parse_qs(parts.query)
            since = q["since"][0]
            limit, offset = int(q["limit"][0]), int(q["offset"][0])
            rows = sorted(
                (i for i in self.items if i["changeDate"] >= since),
                key=lambda i: i["changeDate"],
            )
            page = rows[offset : offset + limit]
            return json.dumps(
                {
                    "count": len(page),
                    "offset": offset,
                    "totalCount": len(rows),
                    "items": page,
                }
            ).encode()
        path = unquote(parts.path[len("/api/acts/") :])
        eli, rest = path.split("/text/")
        variant = rest.split("/")[0]
        if (eli, variant) not in self.pdfs:
            raise ec.HttpStatus(404)
        return self.pdfs[(eli, variant)]

    def pdf_calls(self):
        return [u for u in self.calls if "/text/" in u]


def client(fake, **kw):
    return ec.Client(transport=fake, interval=0, sleep=lambda s: None, **kw)


class ClientTests(unittest.TestCase):
    def test_paging_and_du_filter(self):
        fake = FakeEli(RECORDED["items"])
        items, info = client(fake).changes("2026-12-15T00:00:00", limit=3)
        self.assertEqual(len(items), len(RECORDED["items"]))
        self.assertEqual(len(fake.calls), 3)  # 9 records, 3 per page
        self.assertEqual(info["total"], 9)
        latest = ec.latest(items)
        self.assertNotIn("MP/2026/1225", [i["ELI"] for i in latest])
        self.assertEqual(len(latest), 8)
        stamps = [i["changeDate"] for i in latest]
        self.assertEqual(stamps, sorted(stamps))

    def test_feed_url_changes_every_second_and_old_records_are_dropped(self):
        """eli.gov.pl keeps /changes/acts answers per URL for hours (U10): the query
        starts up to a day early by a shift that changes every second, and records
        before `since` are dropped, so the result equals a query from `since`."""
        old = dict(
            RECORDED["items"][0], ELI="DU/2026/1", changeDate="2026-12-14T23:00:00"
        )
        fake = FakeEli([old, *RECORDED["items"]])
        since = "2026-12-15T00:00:00"
        a, info = client(fake, wall=lambda: 1_000_000_000).changes(since)
        b, _ = client(fake, wall=lambda: 1_000_000_001).changes(since)
        self.assertNotEqual(fake.calls[0], fake.calls[1])
        self.assertEqual(a, b)
        self.assertNotIn("DU/2026/1", [i["ELI"] for i in a])
        self.assertEqual(len(a), len(RECORDED["items"]))
        self.assertEqual(info["since"], since)
        # wall 1e9 s: 1e9 % 86400 = 6400 s earlier
        self.assertEqual(info["asked_since"], "2026-12-14T22:13:20")

    def test_stale_cached_feed_is_not_reused(self):
        fake, cache = FakeEli(RECORDED["items"][:3]), {}

        def cached(url, cap, accept):  # a server that answers one URL from its cache
            if url not in cache:
                cache[url] = fake(url, cap, accept)
            return cache[url]

        since = "2026-12-15T00:00:00"
        first, _ = ec.Client(
            transport=cached, interval=0, sleep=lambda s: None, wall=lambda: 5000
        ).changes(since)
        self.assertEqual(len(first), 3)
        fake.items = RECORDED["items"]  # ELI publishes more changes
        again, _ = ec.Client(
            transport=cached, interval=0, sleep=lambda s: None, wall=lambda: 5060
        ).changes(since)
        self.assertEqual(len(again), len(RECORDED["items"]))

    def test_retry_after_and_backoff(self):
        fake = FakeEli(RECORDED["items"])
        sleeps = []
        answers = [ec.HttpStatus(429, 2.0), ec.HttpStatus(503)]

        def flaky(url, cap, accept):
            if answers:
                raise answers.pop(0)
            return fake(url, cap, accept)

        c = ec.Client(transport=flaky, interval=0, sleep=sleeps.append)
        items, _ = c.changes("2026-12-15T00:00:00")
        self.assertEqual(len(items), 9)
        self.assertEqual(c.cost["retries"], 2)
        self.assertEqual(c.cost["requests"], 1)  # one logical request
        self.assertGreaterEqual(sleeps[0], 2.0)

    def test_refusal_and_long_retry_after(self):
        def refuse(url, cap, accept):
            raise ec.HttpStatus(403)

        with self.assertRaises(ec.SourceRefused) as e:
            client(refuse).changes("2026-12-15T00:00:00")
        self.assertEqual(e.exception.code, "eli_refused")

        def wait(url, cap, accept):
            raise ec.HttpStatus(429, 3600)

        with self.assertRaises(ec.SourceRefused):
            client(wait).changes("2026-12-15T00:00:00")

    def test_offline_and_budget(self):
        fake = FakeEli([])
        fake.offline = True
        with self.assertRaises(ec.SourceUnavailable) as e:
            client(fake).changes("2026-12-15T00:00:00")
        self.assertEqual(e.exception.code, "eli_unreachable")
        self.assertEqual(len(fake.calls), 3)  # short retries, then a clear error
        c = client(FakeEli(RECORDED["items"]), max_requests=1)
        c.changes("2026-12-15T00:00:00")
        with self.assertRaises(ec.BudgetExhausted):
            c.pdf("DU/2026/1686", "O", "D20261686.pdf")

    def test_tls_context_and_certificate_error(self):
        ctx = ec.tls_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        try:
            import certifi  # installed with mcp (httpx)
        except ImportError:
            certifi = None
        if (
            certifi is not None
        ):  # eli.gov.pl root; Windows may lack it until CryptoAPI fetches it
            names = {
                dict(x[0] for x in c["subject"]).get("commonName")
                for c in ctx.get_ca_certs()
            }
            self.assertIn("Certum EC-384 CA", names)
        calls = []

        def bad_cert(url, cap, accept):
            calls.append(url)
            raise URLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))

        with self.assertRaises(ec.SourceUnavailable) as e:
            client(bad_cert).changes("2026-12-15T00:00:00")
        self.assertEqual(e.exception.code, "eli_unreachable")
        self.assertIn("TLS certificate", str(e.exception))
        self.assertEqual(len(calls), 1)  # deterministic: no retries

    def test_bad_answers(self):
        with self.assertRaises(ec.BadResponse):
            client(lambda u, c, a: b"<html>").changes("2026-12-15T00:00:00")
        fake = FakeEli([], {("DU/2026/1686", "O"): b"not a pdf"})
        with self.assertRaises(ec.BadResponse):
            client(fake).pdf("DU/2026/1686", "O", "D20261686.pdf")
        with self.assertRaises(ec.BadResponse):
            client(fake).pdf("DU/2026/1686", "O", "../../x.pdf")
        with self.assertRaises(ValueError):
            client(fake).pdf("MP/2026/1", "O", "M1.pdf")

    def test_since_margin(self):
        self.assertEqual(ec.since_from("2026-12-15T11:51:01", 1), "2026-12-14T11:51:01")


class ClassifyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.rel = make_base(Path(cls.tmp.name))
        cls.base = ec.Base(cls.rel)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_base_view(self):
        self.assertEqual(self.base.cursor, "2026-12-15T11:51:01")
        self.assertEqual(self.base.history_kinds, {"statute"})
        self.assertEqual(self.base.local("DU/1990/1"), "history")
        self.assertTrue(self.base.known("DU/2018/2255"))
        self.assertIn("DU/2025/499", self.base.notices["DU/1997/679"])

    def test_kinds(self):
        changes = {c["eli"]: c for c in ec.classify(RECORDED["items"], self.base)}
        self.assertNotIn("MP/2026/1225", changes)
        kind = {e: c["kind"] for e, c in changes.items()}
        self.assertEqual(kind["DU/2026/1686"], "new_amending_act")  # title and refs
        self.assertEqual(kind["DU/2026/1709"], "new_amending_act")  # refs only
        self.assertEqual(kind["DU/2026/1695"], "new_regulation")
        self.assertEqual(kind["DU/2026/1705"], "new_act")  # a notice, outside scope
        self.assertEqual(kind["DU/2006/1496"], "repealed")
        self.assertEqual(kind["DU/1997/679"], "new_unified_text")
        self.assertEqual(kind["DU/1997/724"], "metadata_only")
        self.assertEqual(kind["DU/2018/2255"], "status_changed")
        c = changes["DU/2026/1686"]
        self.assertEqual(c["link"], "https://eli.gov.pl/eli/DU/2026/1686/ogl")
        self.assertEqual(c["dates"]["promulgation"], "2026-12-15")
        self.assertEqual(c["dates"]["announcement_date"], "2026-11-19")
        self.assertEqual(c["dates"]["entry_into_force"], "2028-01-01")
        self.assertEqual(c["dates"]["change_date"], "2026-12-17T13:01:36")
        amends = {a["eli"]: a["local"] for a in c["amends"]}
        self.assertEqual(amends["DU/2004/880"], "current")
        self.assertEqual(amends["DU/1996/3"], "absent")
        self.assertEqual(
            c["text"], {"action": "fetch", "variant": "O", "file": "D20261686.pdf"}
        )
        r = changes["DU/2006/1496"]
        self.assertEqual(
            (r["previous_status"], r["status"]), ("obowiązujący", "uchylony")
        )
        self.assertEqual(r["scope"], "history")
        self.assertIsNone(r["text"]["action"])  # announced text is immutable
        u = changes["DU/1997/679"]
        self.assertEqual(u["new_notices"], ["DU/2026/1705"])
        self.assertEqual(u["text"]["action"], "recheck_u")
        m = changes["DU/1997/724"]
        self.assertEqual(m["kinds"], ["metadata_only"])
        self.assertEqual(m["text"]["action"], "recheck_u")  # moved changeDate, U kept
        self.assertEqual(changes["DU/2026/1705"]["unified_text_for"], ["DU/1997/679"])
        self.assertIsNone(changes["DU/2026/1705"]["text"]["action"])
        self.assertEqual(changes["DU/2018/2255"]["scope"], "outside")
        self.assertEqual(changes["DU/2018/2255"]["local"], "known")
        self.assertEqual(
            list(ec.counts(changes.values())),
            [k for k in ec.KINDS if k in set(kind.values())],
        )

    def test_overlay_record_wins(self):
        overlay = {
            "DU/1997/724": {
                "status": "akt posiada tekst jednolity",
                "change_date": "2026-12-16T10:30:42",
                "variant": "U",
                "notices": ["DU/2026/1485"],
                "has_text": True,
            }
        }
        (c,) = ec.classify([ITEMS["DU/1997/724"]], self.base, overlay)
        self.assertIsNone(c["text"]["action"])  # same changeDate as the overlay
        self.assertEqual(c["local"], "overlay")
        self.assertEqual(
            c["new_notices"], ["DU/2020/638", "DU/2022/572", "DU/2023/1580"]
        )


if __name__ == "__main__":
    unittest.main()
