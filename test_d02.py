"""D02 views: limit parser, act title ranking, word diff, timeline, web helpers.

Offline by default. With LEXSCOPE_RELEASE (and optionally LEXSCOPE_MODEL) the real-data
checks also run: the title query list (test_titles_cases.json), the four expenditure-limit
findings and the two Art. 38a of DU/2010/857.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools import limits
from tools.compare import diff
from tools.timeline import timeline
from tools.titles import TitleIndex, evaluate, name_of

ROOT = Path(__file__).resolve().parent
RELEASE = os.environ.get("LEXSCOPE_RELEASE")
MLN = 100_000_000  # grosze in 1 mln zł


class LimitParserTests(unittest.TestCase):
    def test_year_rows_total_and_parts(self):
        text = (
            "Art. 36. 1. Maksymalny limit wydatków z budżetu państwa na lata 2017–2019\n"
            "na realizację ustawy wynosi 10,5 mln zł, z tego:\n1)\n\nw 2017 r. – 2,5 mln zł, w tym:\n"
            "a)\n\n1 mln zł na gminy,\n\nb)\n2)\n\n1,5 mln zł na ministra;\n\n"
            "w 2018 r. – 3 000 000 zł;\n3)\n\nw 2019 r. – 4 000 tys. zł.\n"
            "2. Minister monitoruje wykorzystanie limitu."
        )
        r = limits.parse(text)
        self.assertEqual(r["outcome"], "parsed")
        self.assertEqual([x["year"] for x in r["rows"]], ["2017", "2018", "2019"])
        self.assertEqual(
            [x["grosze"] for x in r["rows"]], [250_000_000, 300_000_000, 400_000_000]
        )
        self.assertEqual(r["sum"], int(9.5 * MLN))
        [stated] = r["stated"]
        self.assertEqual(
            (stated["grosze"], stated["years"]), (int(10.5 * MLN), [2017, 2019])
        )
        total = next(c for c in r["checks"] if c["kind"] == "total")
        self.assertEqual(total["difference"], -1 * MLN)
        self.assertFalse(total["match"])
        first = r["rows"][0]
        self.assertTrue(first["parts_match"])
        self.assertEqual(first["parts_sum"], 250_000_000)
        # Spans point at the source text.
        self.assertEqual(text[first["start"] : first["end"]], "w 2017 r. – 2,5 mln zł")
        self.assertEqual(text[stated["start"] : stated["end"]], "wynosi 10,5 mln zł")

    def test_formats(self):
        cases = {
            "w 2024 r. – 1 200 000 zł": 120_000_000,
            "w 2024 r. - 1,2 mln zł": 120_000_000,
            "2024 r. – 350 tys. zł": 35_000_000,
            "w roku 2024 – 2 mld zł": 200_000_000_000,
            "w 2024 r. – 0 zł": 0,
            "w 2024 r. – 12 500,50 zł": 1_250_050,
            "w 2024 r.: 7 milionów złotych": 700_000_000,
        }
        for text, grosze in cases.items():
            with self.subTest(text=text):
                [row] = limits.parse(text + ".")["rows"]
                self.assertEqual((row["years"], row["grosze"]), ([2024, 2024], grosze))

    def test_range_missing_year_and_two_lists(self):
        text = (
            "W latach 2023–2026 maksymalny limit wydatków wynosi: 10 mln zł, z tego:\n"
            "1) w części 44: a) 2023 r. – 1 mln zł, b) 2024 r. – 2 mln zł;\n"
            "2) w części 85: a) 2023 r. – 3 mln zł, b) 2024 r. – 4 mln zł.\n"
            "w latach 2025–2026 – 0 zł."
        )
        r = limits.parse(text)
        self.assertEqual(len(r["lists"]), 2)
        self.assertEqual(r["sum"], 10 * MLN)
        self.assertEqual(r["rows"][-1]["year"], "2025–2026")
        self.assertTrue(next(c for c in r["checks"] if c["kind"] == "total")["match"])
        self.assertFalse([c for c in r["checks"] if c["kind"] == "years"])
        r = limits.parse(text.replace("w latach 2025–2026 – 0 zł.", ""))
        years = next(c for c in r["checks"] if c["kind"] == "years")
        self.assertEqual(years["missing"], [2025, 2026])

    def test_no_false_rows(self):
        for text in (
            "Art. 38a. Sędzia sportowy korzysta z ochrony (Dz. U. z 2025 r. poz. 647).",
            "ustawy z dnia 27 kwietnia 2001 r. – Prawo ochrony środowiska",
            "Wchodzi w życie z dniem 1 stycznia 2024 r.\n2024-10-17\n©Kancelaria Sejmu",
            "kara do 5000 zł",
        ):
            with self.subTest(text=text):
                r = limits.parse(text)
                self.assertEqual(r["rows"], [])
                self.assertIn(r["outcome"], ("no_pattern", "stated_only"))
        self.assertEqual(limits.parse("")["outcome"], "no_pattern")
        self.assertFalse(limits.detect("Art. 38a. Sędzia sportowy"))
        self.assertTrue(limits.detect("Maksymalny limit wydatków w 2024 r. – 1 zł"))

    def test_table_and_stated_only(self):
        table = "Rok Limit\n2024\n1 000 000 zł\n2025\n2 000 000 zł\nRazem: 3 000 000 zł"
        r = limits.parse(table)
        self.assertTrue(r["table"])
        self.assertEqual(r["sum"], 300_000_000)
        self.assertEqual(r["confidence"], "medium")
        self.assertTrue(next(c for c in r["checks"] if c["kind"] == "total")["match"])
        r = limits.parse("Łączny limit wydatków wynosi 5 mln zł.")
        self.assertEqual(
            (r["outcome"], r["stated"][0]["grosze"]), ("stated_only", 5 * MLN)
        )

    def test_display(self):
        self.assertEqual(limits.zl(154255000000), "1 542 550 000,00 zł")
        with self.assertRaises(ValueError):
            limits.grosze("1", "234", None)


TITLES = {
    "DU/1964/93": ("Ustawa z dnia 23 kwietnia 1964 r. - Kodeks cywilny.", "statute"),
    "DU/1964/94": (
        "Ustawa z dnia 23 kwietnia 1964 r. - Przepisy wprowadzające Kodeks cywilny.",
        "statute",
    ),
    "DU/1990/55": (
        "Ustawa z dnia 28 lipca 1990 r. o zmianie ustawy - Kodeks cywilny.",
        "statute",
    ),
    "DU/1974/141": ("Ustawa z dnia 26 czerwca 1974 r. Kodeks pracy.", "statute"),
    "DU/2010/857": ("Ustawa z dnia 25 czerwca 2010 r. o sporcie", "statute"),
    "DU/2021/1": (
        "Ustawa z dnia 4 stycznia 2021 r. o zmianie ustawy o sporcie",
        "statute",
    ),
    "DU/2017/1051": (
        "Ustawa z dnia 21 kwietnia 2017 r. o zwalczaniu dopingu w sporcie",
        "statute",
    ),
    "DU/2018/2": (
        "Rozporządzenie Ministra Sportu z dnia 2 stycznia 2018 r. w sprawie ustawy o sporcie",
        "regulation",
    ),
    "DU/1997/483": (
        "Konstytucja Rzeczypospolitej Polskiej z dnia 2 kwietnia 1997 r.",
        "constitution",
    ),
    "DU/1960/168": (
        "Ustawa z dnia 14 czerwca 1960 r. Kodeks postępowania administracyjnego.",
        "statute",
    ),
    "DU/2002/1270": (
        "Ustawa z dnia 30 sierpnia 2002 r. Prawo o postępowaniu przed sądami administracyjnymi.",
        "statute",
    ),
    "DU/1997/926": (
        "Ustawa z dnia 29 sierpnia 1997 r. - Ordynacja podatkowa.",
        "statute",
    ),
    "DU/1994/414": ("Ustawa z dnia 7 lipca 1994 r. - Prawo budowlane.", "statute"),
    "DU/2015/9": (
        "Rozporządzenie Ministra Infrastruktury z dnia 1 lutego 2015 r. w sprawie warunków technicznych - prawo budowlane",
        "regulation",
    ),
}


class TitleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = TitleIndex(
            {k: v[0] for k, v in TITLES.items()}, {k: v[1] for k, v in TITLES.items()}
        )

    def top(self, query, n=1):
        return [r["eli"] for r in self.index.search(query, n)["results"]]

    def test_names(self):
        self.assertEqual(name_of(TITLES["DU/1964/93"][0]), "kodeks cywilny")
        self.assertEqual(name_of(TITLES["DU/2010/857"][0]), "o sporcie")
        self.assertEqual(
            name_of(TITLES["DU/1997/483"][0]), "konstytucja rzeczypospolitej polskiej"
        )

    def test_ranking(self):
        cases = {
            "kodeks cywilny": "DU/1964/93",
            "kodeksu cywilnego": "DU/1964/93",
            "kc": "DU/1964/93",
            "k.c.": "DU/1964/93",
            "kodeks pracy": "DU/1974/141",
            "ustawa o sporcie": "DU/2010/857",
            "ustawy o sporcie": "DU/2010/857",
            "sport": "DU/2010/857",
            "konstytucja": "DU/1997/483",
            "kpa": "DU/1960/168",
            "ppsa": "DU/2002/1270",
            "ordynacji podatkowej": "DU/1997/926",
            "prawo budowlane": "DU/1994/414",
            "rozporządzenie prawo budowlane": "DU/2015/9",
            "DU/2010/857": "DU/2010/857",
            "Dz.U. 2010 poz. 857": "DU/2010/857",
        }
        for query, eli in cases.items():
            with self.subTest(query=query):
                self.assertEqual(self.top(query), [eli])
        # Original before the amending and implementing acts with the same name.
        found = self.index.search("kodeks cywilny", 3)["results"]
        self.assertEqual(found[0]["eli"], "DU/1964/93")
        self.assertEqual([r["derived"] for r in found], [False, True, True])
        found = self.index.search("ustawa o sporcie", 5)["results"]
        self.assertEqual(found[0]["match"], "name_exact")
        self.assertTrue(next(r for r in found if r["eli"] == "DU/2021/1")["derived"])
        self.assertEqual(self.index.search("nic takiego", 5)["total"], 0)
        with self.assertRaises(ValueError):
            self.index.search("kc", 0)

    def test_newer_act_before_older_with_the_same_name(self):
        # The newest act with a given name is the one in force, even when the
        # older title is shorter (before this change "prawo bankowe" listed the
        # repealed 1975 act first). The titles below are synthetic.
        index = TitleIndex(
            {
                "DU/1975/108": "Ustawa z dnia 1 stycznia 1975 r. - Prawo bankowe.",
                "DU/1997/939": "Ustawa z dnia 29 sierpnia 1997 r. - Prawo bankowe.",
            }
        )
        found = index.search("prawo bankowe", 2)["results"]
        self.assertEqual([r["eli"] for r in found], ["DU/1997/939", "DU/1975/108"])
        self.assertEqual([r["year"] for r in found], ["1997", "1975"])

    def test_evaluate(self):
        result = evaluate(
            self.index,
            [{"q": "kc", "eli": "DU/1964/93"}, {"q": "kc", "eli": "DU/1974/141"}],
        )
        self.assertEqual(
            (result["top1"], result["top3"], len(result["misses"])), (1, 1, 1)
        )


class DiffTests(unittest.TestCase):
    def test_ops_rebuild_both_texts(self):
        a = "Art. 38a. Uprawianie sportu na boiskach\nstanowi korzystanie."
        b = "Art. 38a. Sędzia sportowy na boiskach stanowi\nkorzystanie z ochrony."
        d = diff(a, b)
        self.assertEqual("".join(o["a"] for o in d["ops"]), a)
        self.assertEqual("".join(o["b"] for o in d["ops"]), b)
        kinds = {o["op"] for o in d["ops"]}
        self.assertTrue({"equal", "replace"} <= kinds)
        self.assertGreater(d["words"]["common"], 3)
        # Line breaks alone are not differences.
        same = diff("a b\nc", "a\nb c")
        self.assertEqual([o["op"] for o in same["ops"]], ["equal"])
        self.assertEqual(same["similarity"], 1.0)
        self.assertEqual(diff("", "x")["ops"], [{"op": "insert", "a": "", "b": "x"}])


class TimelineTests(unittest.TestCase):
    def test_dated_undated_and_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "relations.sqlite"
            db = sqlite3.connect(path)
            db.executescript(
                """CREATE TABLE nodes(eli TEXT PRIMARY KEY,title TEXT,status TEXT,kind TEXT,published TEXT,signed TEXT);
                CREATE TABLE coverage(eli TEXT PRIMARY KEY,source TEXT,latest_notice TEXT,notice_published TEXT,notice_signed TEXT);
                CREATE TABLE edges(src TEXT,rel TEXT,dst TEXT,art TEXT,event_date TEXT,ordinal INTEGER);"""
            )
            db.executemany(
                "INSERT INTO nodes VALUES (?,?,?,?,?,?)",
                [
                    (
                        "DU/2010/1",
                        "Ustawa o czymś",
                        "obowiązujący",
                        "Ustawa",
                        "2010-01-05",
                        "2009-12-20",
                    ),
                    ("DU/2012/2", "Zmiana 1", None, "Ustawa", "2012-03-01", None),
                    (
                        "DU/2015/3",
                        "Obwieszczenie",
                        None,
                        "Obwieszczenie",
                        "2015-06-01",
                        "2015-05-20",
                    ),
                    ("DU/2016/4", "Zmiana 2", None, "Ustawa", "2016-02-01", None),
                    (
                        "DU/2017/5",
                        "Zmiana bez daty",
                        None,
                        "Ustawa",
                        None,
                        "2017-01-01",
                    ),
                ],
            )
            db.execute(
                "INSERT INTO coverage VALUES ('DU/2010/1','DU-2010-1-U.pdf','DU/2015/3','2015-06-01','2015-05-20')"
            )
            db.executemany(
                "INSERT INTO edges VALUES ('DU/2010/1',?,?,NULL,?,?)",
                [
                    ("Akty zmieniające", "DU/2012/2", "2012-04-01", 0),
                    ("Akty zmieniające", "DU/2016/4", None, 1),
                    ("Akty zmieniające", "DU/2017/5", None, 2),
                    ("Inf. o tekście jednolitym", "DU/2015/3", None, 0),
                    ("Akty wykonawcze", "DU/2016/4", None, 0),
                ],
            )
            db.commit()
            db.close()
            finding = {
                "id": "fd-1",
                "title": "Znalezisko",
                "dates": {
                    "about": [
                        {"date": "2013-01-01", "what": "utrata mocy"},
                        {"date": "2014-01-01", "what": "w opisie: coś"},
                    ]
                },
            }
            t = timeline(
                path,
                "DU/2010/1",
                findings=[finding, {"id": "fd-2", "title": "Bez daty"}],
                local={"DU/2010/1", "DU/2012/2"},
                entry="2010-02-01",
            )
            with self.assertRaises(ValueError):
                timeline(path, "DU/1900/1")
        dates = [e["date"] for e in t["events"]]
        self.assertEqual(dates, sorted(dates))
        types = [e["type"] for e in t["events"]]
        self.assertEqual(
            types,
            ["publication", "in_force", "amendment", "finding", "notice", "amendment"],
        )
        [undated] = t["undated"]
        self.assertEqual(
            (undated["eli"], undated["date"], undated["signed"]),
            ("DU/2017/5", None, "2017-01-01"),
        )
        self.assertEqual(undated["vs_notice"], "unknown")
        amend = [e for e in t["events"] if e["type"] == "amendment"]
        self.assertEqual([a["vs_notice"] for a in amend], ["before", "after"])
        self.assertEqual(amend[0]["effective"], "2012-04-01")
        self.assertTrue(amend[0]["local"] and not amend[1]["local"])
        self.assertTrue(next(e for e in t["events"] if e["type"] == "notice")["latest"])
        self.assertEqual([f["id"] for f in t["findings_without_date"]], ["fd-2"])
        self.assertEqual(t["counts"]["amendment"], 3)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class NodeTests(unittest.TestCase):
    def test_route_helpers(self):
        for script in ("web/route.js", "web/app.js"):
            run = subprocess.run(
                ["node", "--check", script],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
        run = subprocess.run(
            ["node", "web/route.test.js"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_source_texts_are_escaped(self):
        # Data from acts, findings and diffs go through e() only.
        script = (ROOT / "web/app.js").read_text(encoding="utf-8")
        for needle in (
            "${e(core)}",
            "${e(r.text)}",
            "${e(ev.title)}",
            "e(body.slice(pos,s.start))",
            "<h3>${e(u.title)}</h3>",
        ):
            self.assertIn(needle, script)


@unittest.skipUnless(RELEASE, "set LEXSCOPE_RELEASE to a full release")
class RealDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.explorer import Explorer

        cls.app = Explorer(Path(RELEASE))

    def test_title_queries(self):
        cases = json.loads(
            (ROOT / "test_titles_cases.json").read_text(encoding="utf-8")
        )
        self.assertGreaterEqual(len(cases), 30)
        for case in cases:
            self.assertIn(case["eli"], self.app.finder.titles, case)
        result = evaluate(self.app.title_index, cases)
        self.assertEqual(result["top1"], len(cases), result["misses"])
        found = self.app.find("ustawa o sporcie", 5, "text")
        self.assertEqual(found["acts"][0]["eli"], "DU/2010/857")
        self.assertIn("version", found["results"][0])

    def test_limit_findings(self):
        expected = {
            # unit: (rows, sum in mln zł, stated in mln zł, missing years)
            "DU/2014/1863:art-36": (12, "1542.55", "1541.55", []),
            "DU/2022/202:art-20": (4, "13000", "10000", []),
            "DU/2025/1302:art-19": (10, "889.4", "889.4", [2036]),
            "DU/2023/1429:art-70": (20, "2140.79", "2140.79", [2033]),
        }
        from decimal import Decimal

        for uid, (rows, total, stated, missing) in expected.items():
            with self.subTest(uid=uid):
                r = self.app.limits(uid)
                self.assertEqual(len(r["rows"]), rows)
                self.assertEqual(Decimal(r["sum"]) / MLN, Decimal(total))
                self.assertEqual(
                    Decimal(r["stated"][0]["grosze"]) / MLN, Decimal(stated)
                )
                years = [c for c in r["checks"] if c["kind"] == "years"]
                self.assertEqual(years[0]["missing"] if years else [], missing)
                self.assertTrue(r["findings"])
        for uid in ("DU/2010/857:art-38a", "DU/2010/857:art-38a:2"):
            self.assertEqual(self.app.limits(uid)["outcome"], "no_pattern")

    def test_two_38a(self):
        d = self.app.compare("DU/2010/857:art-38a", "DU/2010/857:art-38a:2")
        self.assertEqual((d["a"]["label"], d["b"]["label"]), ("Art. 38a", "Art. 38a"))
        self.assertLess(d["similarity"], 0.5)
        self.assertEqual(
            "".join(o["a"] for o in d["ops"]),
            self.app.unit("DU/2010/857:art-38a", 0, 50000)["body"],
        )
        t = self.app.timeline("DU/2010/857")
        self.assertEqual(t["counts"]["amendment"], 30)
        self.assertEqual(sum(1 for e in t["events"] if e.get("latest")), 1)
        o = self.app.outline("DU/1964/93")
        self.assertGreater(o["total"], 1000)


if __name__ == "__main__":
    unittest.main()
