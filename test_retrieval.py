"""Shared retrieval: modes, result previews of long units and the C02 evaluator.

Default run is offline and needs no model. A tiny synthetic release (same pipeline as
test_interfaces) holds one long unit whose distinctive sentence sits far from its start.
The inflected mode needs morfeusz2 (semantic extra). Real-release checks are opt-in with
LEXSCOPE_RELEASE and LEXSCOPE_MODEL.
"""

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import ClassVar
from unittest import mock

from test_interfaces import ACTS, REFERENCES, make_release
from tools import retrieval
from tools.retrieval import chunk_span, excerpt, raw_offset

ROOT = Path(__file__).resolve().parent
HAS_MORFEUSZ = bool(importlib.util.find_spec("morfeusz2"))
HAS_TOKENIZERS = bool(importlib.util.find_spec("tokenizers"))
MODEL = Path(os.environ["LEXSCOPE_MODEL"]) if os.environ.get("LEXSCOPE_MODEL") else None
RELEASE = (
    Path(os.environ["LEXSCOPE_RELEASE"]) if os.environ.get("LEXSCOPE_RELEASE") else None
)
LONG_ELI = "DU/2020/7"
DEEP = "Odszkodowanie za utracony bagaż przysługuje pasażerowi niezwłocznie."
FILLER = "".join(
    f"Zdanie porządkowe numer {i} dotyczy spraw ogólnych.\n" for i in range(160)
)
LONG_ACTS = {
    **ACTS,
    LONG_ELI: (
        "Ustawa",
        "U",
        0,
        "Ustawa z dnia 1 lutego 2020 r. o przewozie pasażerów.",
        "Ustawa o przewozie\nArt. 5. Przewoźnik prowadzi rejestr podróży.\n"
        + FILLER
        + DEEP
        + "\nArt. 6. Koniec.\f",
    ),
}
FIXTURE = {}


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    FIXTURE.update(tmp=tmp, release=Path(tmp.name) / "release")
    REFERENCES.setdefault(LONG_ELI, {})  # no ELI links for the extra act
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(FIXTURE["release"], LONG_ACTS)


def tearDownModule():
    FIXTURE["tmp"].cleanup()


class Excerpt(unittest.TestCase):
    BODY = "Art. 1.  Początek\n\ntekstu " + " ".join(f"słowo{i}" for i in range(300))

    def test_default_is_start_cut_at_word_with_ellipsis(self):
        found = excerpt(self.BODY)
        self.assertEqual(found["preview_from"], "start")
        self.assertEqual(found["preview_offset"], 0)
        self.assertTrue(found["preview"].startswith("Art. 1. Początek tekstu słowo0"))
        self.assertTrue(found["preview"].endswith(" …"))
        last = found["preview"].removesuffix(" …").split()[-1]
        self.assertRegex(last, r"^słowo\d+$")
        self.assertIn(last + " ", " ".join(self.BODY.split()))
        self.assertLessEqual(len(found["preview"]), retrieval.PREVIEW + 4)

    def test_short_unit_has_no_ellipsis(self):
        self.assertEqual(
            excerpt("Art. 2.\nKrótki  przepis.")["preview"], "Art. 2. Krótki przepis."
        )

    def test_span_moves_window_to_word_boundary_and_maps_raw_offset(self):
        text = " ".join(self.BODY.split())
        at = text.index("słowo150") + 3  # inside a word: must snap forward
        found = excerpt(self.BODY, (at, at + 500))
        self.assertEqual(found["preview_from"], "chunk")
        self.assertTrue(found["preview"].startswith("… słowo151 "))
        self.assertTrue(self.BODY[found["preview_offset"] :].startswith("słowo151 "))

    def test_terms_centre_window_far_from_start(self):
        body = self.BODY + " Odszkodowanie za BAGAŻ podróżnego. " + self.BODY
        found = excerpt(body, terms=("bagaz",))
        self.assertEqual(found["preview_from"], "terms")
        self.assertIn("Odszkodowanie za BAGAŻ", found["preview"])
        self.assertTrue(found["preview"].startswith("… "))

    def test_terms_near_start_keep_unit_start(self):
        found = excerpt(self.BODY, terms=("poczatek",))
        self.assertEqual(found["preview_from"], "start")
        self.assertEqual(found["preview_offset"], 0)

    def test_terms_outside_span_are_ignored(self):
        text = " ".join(self.BODY.split())
        at = text.index("słowo200")
        found = excerpt(self.BODY, (at, len(text)), terms=("poczatek",))
        self.assertTrue(found["preview"].startswith("… słowo200"))

    def test_raw_offset_counts_collapsed_whitespace(self):
        body = "  a\n\nbb \f ccc"
        self.assertEqual(raw_offset(body, 0), 2)
        self.assertEqual(raw_offset(body, 2), 5)
        self.assertEqual(raw_offset(body, 5), 10)


@unittest.skipUnless(HAS_TOKENIZERS, "needs tokenizers")
class ChunkSpan(unittest.TestCase):
    def tokenizer(self, words):
        from tokenizers import Tokenizer, models, pre_tokenizers

        tok = Tokenizer(models.WordLevel({w: i for i, w in enumerate(words)}, "w0"))
        tok.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
        return tok

    def test_offset_maps_to_characters_of_that_token(self):
        words = [f"w{i}" for i in range(2000)]
        text = " ".join(words)
        tok = self.tokenizer(words)
        start, end = chunk_span(tok, text, 384)
        self.assertTrue(text[start:].startswith("w384 "))
        # The end is estimated when the encoded prefix stops before it.
        self.assertLess(abs(end - (text.index(" w800 "))), 200)
        start, end = chunk_span(tok, text, 1920)
        self.assertTrue(text[start:].startswith("w1920 "))
        self.assertEqual(end, len(text))
        self.assertIsNone(chunk_span(tok, text, 5000))

    def test_very_long_prefix_is_estimated(self):
        words = [f"w{i:05d}" for i in range(20000)]  # uniform characters per token
        text = " ".join(words)
        tok = self.tokenizer(words)
        exact = text.index(" w15000 ") + 1
        start, end = chunk_span(tok, text, 15000, exact_chars=5000)
        self.assertLess(abs(start - exact), 0.1 * exact)
        self.assertLessEqual(end, len(text))
        self.assertGreater(end, start)


class FakeVectors:
    """Stands in for LocalVectors: the long unit's best chunk is the second one."""

    def __init__(self, rid, text):
        self.rid, self.at = rid, text.index("Odszkodowanie")

    def search(self, q, k):
        return {self.rid: (0.91, 384)}

    def chunk_span(self, text, token_offset):
        return (self.at - 40, self.at + 600) if token_offset == 384 else None


class FinderPreview(unittest.TestCase):
    def setUp(self):
        self.finder = retrieval.Finder(FIXTURE["release"])

    def long_unit(self):
        with retrieval.closing(retrieval.ro(FIXTURE["release"] / "units.sqlite")) as db:
            return db.execute(
                "SELECT rowid,body FROM units WHERE eli=? AND label='Art. 5'",
                (LONG_ELI,),
            ).fetchone()

    def test_text_hit_preview_centres_on_matched_terms(self):
        hit = self.finder.find("utracony bagaż", 5, "text")["results"][0]
        self.assertEqual((hit["eli"], hit["label"]), (LONG_ELI, "Art. 5"))
        self.assertEqual(hit["preview_from"], "terms")
        self.assertIn("utracony bagaż", hit["preview"])
        self.assertGreater(hit["preview_offset"], 1000)
        self.assertIn("score", hit)

    def test_semantic_hit_preview_follows_token_offset(self):
        rid, body = self.long_unit()
        self.finder.vectors = FakeVectors(rid, " ".join(body.split()))
        hit = self.finder.find("rekompensata za zgubione walizki", 5, "semantic")
        hit = hit["results"][0]
        self.assertEqual(hit["token_offset"], 384)
        self.assertEqual(hit["similarity"], 0.91)
        self.assertEqual(hit["preview_from"], "chunk")
        self.assertTrue(hit["preview"].startswith("… "))
        self.assertIn(DEEP[:40], hit["preview"])
        self.assertIn(body[hit["preview_offset"] :][:20], hit["preview"])

    def test_first_chunk_semantic_hit_keeps_start(self):
        rid, body = self.long_unit()
        fake = FakeVectors(rid, " ".join(body.split()))
        fake.search = lambda q, k: {rid: (0.8, 0)}
        self.finder.vectors = fake
        hit = self.finder.find("rejestr podróży", 5, "semantic")["results"][0]
        self.assertEqual(hit["preview_offset"], 0)
        self.assertTrue(hit["preview"].startswith("Art. 5. Przewoźnik"))

    def test_hybrid_without_morfeusz_keeps_words_and_vectors(self):
        """B07: the basic and qwen environments have no morfeusz2; hybrid (the default
        mode) must still answer with FTS5 words plus vectors, not fail."""
        import sys
        from unittest.mock import patch

        from tools import inflection

        rid, body = self.long_unit()
        self.finder.vectors = FakeVectors(rid, " ".join(body.split()))
        inflection.variants.cache_clear()
        had = hasattr(inflection._local, "m")
        saved = inflection._local.__dict__.pop("m", None)
        try:
            with patch.dict(sys.modules, {"morfeusz2": None}):
                found = self.finder.find("utracony bagaż", 5, "hybrid")
                with self.assertRaises(ValueError):
                    self.finder.find("utracony bagaż", 5, "inflected")
        finally:
            inflection.variants.cache_clear()
            if had:
                inflection._local.m = saved
        self.assertEqual(found["mode"], "hybrid")
        self.assertIn("without inflection", found["fallback"])
        self.assertTrue(found["results"])

    def test_hybrid_without_model_and_morfeusz_says_no_inflection(self):
        """Both missing: the note must not claim inflection (B07 E2E)."""
        import sys
        from unittest.mock import patch

        from tools import inflection
        from tools.retrieval import SemanticUnavailable

        class Down:
            def search(self, q, k):
                raise SemanticUnavailable("local Ollama not reachable.")

        self.finder.vectors = Down()
        inflection.variants.cache_clear()
        had = hasattr(inflection._local, "m")
        saved = inflection._local.__dict__.pop("m", None)
        try:
            with patch.dict(sys.modules, {"morfeusz2": None}):
                found = self.finder.find("utracony bagaż", 5, "hybrid")
        finally:
            inflection.variants.cache_clear()
            if had:
                inflection._local.m = saved
        self.assertIn("no inflection", found["fallback"])
        self.assertNotIn("with inflection", found["fallback"])
        self.assertTrue(found["results"])

    def test_address_unchanged_and_duplicate_labels_distinct(self):
        found = self.finder.find("art. 52 kp")
        self.assertEqual(found["mode"], "address")
        self.assertEqual(found["results"][0]["eli"], "DU/1974/141")
        both = self.finder.find("DU/2010/857 art 38a")["results"]
        self.assertEqual(len({r["id"] for r in both}), 2)

    def test_text_mode_relaxes_to_any_word_only_when_all_words_fail(self):
        strict = self.finder.find("sędzia sportowy", 5, "text")
        self.assertFalse(strict["relaxed"])
        self.assertTrue(strict["results"])
        # "kiedy" and "zwolnić" occur nowhere: all-words search is empty.
        found = self.finder.find(
            "kiedy pracodawca może rozwiązać umowę o pracę", 5, "text"
        )
        self.assertTrue(found["relaxed"])
        self.assertEqual(
            (found["results"][0]["eli"], found["results"][0]["label"]),
            ("DU/1974/141", "Art. 52"),
        )
        self.assertEqual(self.finder.find("xyzzy qwerty", 5, "text")["results"], [])

    def test_unknown_mode_refused(self):
        with self.assertRaises(ValueError):
            self.finder.find("sport", 5, "fuzzy")


@unittest.skipUnless(HAS_MORFEUSZ, "needs morfeusz2 (semantic extra)")
class InflectedMode(unittest.TestCase):
    def setUp(self):
        self.finder = retrieval.Finder(FIXTURE["release"])

    def test_inflected_forms_found_without_vectors(self):
        query = "zagubionego bagażu"
        self.assertEqual(self.finder.find(query, 5, "text")["results"], [])
        found = self.finder.find(query, 5, "inflected")
        self.assertEqual(found["mode"], "inflected")
        hit = found["results"][0]
        self.assertEqual((hit["eli"], hit["label"]), (LONG_ELI, "Art. 5"))
        self.assertIn("bagaż", hit["preview"])

    def test_cli_accepts_inflected_mode(self):
        proc = subprocess.run(
            [sys.executable, "lexscope.py", "--release", FIXTURE["release"]]
            + ["find", "zagubionego bagażu", "--mode", "inflected"],
            capture_output=True,
            text=True,
            cwd=ROOT,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["mode"], "inflected")


HISTORY_ELI = "DU/1919/4"
HISTORY_ACTS = {
    **ACTS,
    HISTORY_ELI: (
        "Ustawa",
        "O",
        0,
        "Ustawa z dnia 1 lutego 1919 r. o pracy najemnej.",
        (
            "Ustawa o pracy\nArt. 1. Pracodawca może rozwiązać umowę o pracę bez"
            " wypowiedzenia z winy pracownika najemnego.\nArt. 2. Koniec.\f"
        ),
    ),
}


def mark_history(root, eli):
    """Set scope=history in a synthetic acts.sqlite and rebuild the lookup."""
    import sqlite3

    with closing(sqlite3.connect(root / "acts.sqlite")) as db:
        meta = json.loads(
            db.execute("SELECT metadata FROM acts WHERE eli=?", (eli,)).fetchone()[0]
        )
        meta["scope"] = "history"
        db.execute("UPDATE acts SET metadata=? WHERE eli=?", (json.dumps(meta), eli))
        db.commit()
    retrieval.index(root)


class HistoryScopeIndex(unittest.TestCase):
    """A release with history answers without --history as one without it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.with_history = Path(cls.tmp.name) / "with"
        cls.without = Path(cls.tmp.name) / "without"
        REFERENCES.setdefault(HISTORY_ELI, {})
        with contextlib.redirect_stdout(io.StringIO()):
            make_release(cls.with_history, HISTORY_ACTS)
            make_release(cls.without, ACTS)
        mark_history(cls.with_history, HISTORY_ELI)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def hits(self, root, query, mode, history=False):
        found = retrieval.Finder(root).find(query, 10, mode, history)
        return [(r["eli"], r["label"], r["score"]) for r in found["results"]]

    def test_default_scope_table_holds_only_current_units(self):
        tables = retrieval.lookup_tables(self.with_history / "lookup.sqlite")
        self.assertIn("words_current", tables)
        self.assertNotIn(
            "words_current", retrieval.lookup_tables(self.without / "lookup.sqlite")
        )
        self.assertEqual(retrieval.Finder(self.with_history).current, "words_current")

    def test_same_results_and_scores_as_a_release_without_history(self):
        modes = ["text"] + (["inflected"] if HAS_MORFEUSZ else [])
        for mode in modes:
            for query in ("rozwiązać umowę bez wypowiedzenia", "wniosek na piśmie"):
                with self.subTest(mode=mode, query=query):
                    self.assertEqual(
                        self.hits(self.with_history, query, mode),
                        self.hits(self.without, query, mode),
                    )

    def test_history_flag_still_reaches_the_history_act(self):
        wide = self.hits(self.with_history, "pracownika najemnego", "text", True)
        self.assertIn(HISTORY_ELI, [e for e, _, _ in wide])
        narrow = self.hits(self.with_history, "pracownika najemnego", "text")
        self.assertNotIn(HISTORY_ELI, [e for e, _, _ in narrow])

    def test_old_lookup_without_the_table_still_hides_history(self):
        import shutil

        old = Path(self.tmp.name) / "old"
        shutil.copytree(self.with_history, old)
        import sqlite3

        with closing(sqlite3.connect(old / "lookup.sqlite")) as db:
            db.execute("DROP TABLE words_current")
            db.commit()
        finder = retrieval.Finder(old)
        self.assertIsNone(finder.current)
        found = finder.find("rozwiązać umowę bez wypowiedzenia", 10, "text")
        self.assertNotIn(HISTORY_ELI, [r["eli"] for r in found["results"]])


def mojibake(text):
    """Polish text as a 2000-2009 Dz.U. font layer renders it (QUALITY.md)."""
    from tools.quality import POLISH

    return text.translate(
        str.maketrans({c: c.encode("mac_latin2").decode("mac_roman") for c in POLISH})
    )


class MojibakeIndex(unittest.TestCase):
    """Units flagged font_mojibake are searchable by their correct words."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name) / "release"
        body = mojibake(
            "Ustawa o łowiectwie\nArt. 1. Zwierzęta łowne żyjące w stanie wolnym"
            " są dobrem ogólnonarodowym.\nArt. 2. Myśliwy dba o łowisko.\f"
        )
        acts = {
            **ACTS,
            "DU/2004/7": ("Ustawa", "O", 0, "Ustawa z dnia 1 marca 2004 r.", body),
        }
        REFERENCES.setdefault("DU/2004/7", {})
        with contextlib.redirect_stdout(io.StringIO()):
            make_release(cls.root, acts)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_correct_words_find_the_repaired_view(self):
        found = retrieval.Finder(self.root).find("zwierzęta łowne", 5, "text")
        hits = [(r["eli"], r["label"]) for r in found["results"]]
        self.assertEqual(hits[0], ("DU/2004/7", "Art. 1"))
        self.assertIn("font_mojibake", found["results"][0]["flags"])
        # The stored unit text keeps the original glyphs.
        import sqlite3

        with closing(sqlite3.connect(self.root / "units.sqlite")) as db:
            body = db.execute(
                "SELECT body FROM units WHERE eli='DU/2004/7' AND label='Art. 1'"
            ).fetchone()[0]
        self.assertNotIn("łowne", body)
        # The preview shows the readable view.
        self.assertEqual(found["results"][0].get("view"), "readable")
        self.assertIn("Zwierzęta łowne", found["results"][0]["preview"])

    def test_unit_reads_readable_view_by_default_and_raw_on_request(self):
        from tools.explorer import Explorer
        from tools.quality import MAC_VIEW

        app = Explorer(self.root)
        uid = app.contents("DU/2004/7", "Art. 1")["units"][0]["id"]
        shown = app.unit(uid)
        raw = app.unit(uid, raw=True)
        self.assertEqual(shown["view"], "readable")
        self.assertIn("Zwierzęta łowne", shown["body"])
        self.assertEqual(raw["view"], "raw")
        self.assertNotIn("łowne", raw["body"])
        # Same length and offsets: a window of the view is the view of the raw window.
        self.assertEqual(shown["total"], raw["total"])
        self.assertEqual(raw["body"].translate(MAC_VIEW), shown["body"])
        part = app.unit(uid, offset=10, length=20)
        self.assertEqual(part["body"], shown["body"][10:30])
        # Numbering and line breaks are kept.
        self.assertEqual(shown["body"].count("\n"), raw["body"].count("\n"))
        self.assertTrue(shown["body"].startswith("Art. 1."))

    def test_clean_unit_has_no_view_marker(self):
        from tools.explorer import Explorer

        app = Explorer(self.root)
        uid = app.contents("DU/2010/857", "Art. 38a")["units"][0]["id"]
        self.assertNotIn("view", app.unit(uid))


class Evaluator(unittest.TestCase):
    """The evaluator matches targets by stable unit ID and text, never by label alone."""

    RECORDS: ClassVar[list] = [
        {
            "id": "t1",
            "question": "sędzia sportowy korzysta z ochrony",
            "domain": "sport",
            "style": "keywords",
            "answerable": True,
            "targets": [
                {
                    "unit_id": "DU/2010/857:art-38a:2",
                    "quote": "Sędzia sportowy korzysta z ochrony prawnej.",
                    "primary": True,
                }
            ],
        },
        {
            "id": "t2",
            "question": "pumptracki boiska wielofunkcyjne",
            "domain": "sport",
            "style": "keywords",
            "answerable": True,
            "targets": [
                {
                    "unit_id": "DU/2010/857:art-38a:2",
                    "quote": "Sędzia sportowy korzysta z ochrony prawnej.",
                    "primary": True,
                }
            ],
        },
        {
            "id": "t3",
            "question": "kosmodromy marsjańskie",
            "domain": "inne",
            "style": "question",
            "answerable": False,
            "targets": [],
        },
    ]

    def test_targets_resolve_to_distinct_units(self):
        from tools.evaluate import resolve_targets

        found = resolve_targets(FIXTURE["release"], self.RECORDS)
        first = found["t1"][0]
        self.assertTrue(first["primary"])
        self.assertEqual(first["unit_id"], "DU/2010/857:art-38a:2")
        self.assertEqual(found["t3"], [])

    def test_wrong_quote_is_refused(self):
        from tools.evaluate import resolve_targets

        bad = json.loads(json.dumps(self.RECORDS[:1]))
        bad[0]["targets"][0]["quote"] = "Pumptracki i boiska wielofunkcyjne."
        with self.assertRaisesRegex(ValueError, "quote"):
            resolve_targets(FIXTURE["release"], bad)

    def test_unresolved_targets_are_listed_not_counted(self):
        from tools.evaluate import resolvable

        bad = json.loads(json.dumps(self.RECORDS))
        bad[0]["targets"][0]["quote"] = "Pumptracki i boiska wielofunkcyjne."
        keep, skipped = resolvable(FIXTURE["release"], bad)
        self.assertEqual([r["id"] for r in keep], [r["id"] for r in bad[1:]])
        self.assertEqual(skipped[0][0], bad[0]["id"])
        self.assertIn("quote", skipped[0][1])

    def test_same_label_other_occurrence_is_not_a_hit(self):
        from tools.evaluate import run_mode, summarise

        run = run_mode(FIXTURE["release"], None, "text", self.RECORDS)
        rows = {r["id"]: r for r in run["rows"]}
        self.assertEqual(rows["t1"]["strict"], 1)
        # Only the other Art. 38a (pumptracks) is found: same label, no credit.
        self.assertIsNone(rows["t2"]["lenient"])
        self.assertEqual(rows["t2"]["top"]["label"], "Art. 38a")
        self.assertEqual(rows["t3"]["n"], 0)
        report = summarise(self.RECORDS, run)
        self.assertEqual(report["answerable"], 2)
        self.assertEqual(report["strict"]["top1"], 1)
        self.assertEqual(report["lenient"]["top10"], 1)
        self.assertEqual(report["lenient"]["top5"], 1)
        self.assertEqual(report["strict"]["mrr"], 0.5)
        self.assertEqual(report["unanswerable"]["empty"], 1)
        self.assertGreaterEqual(run["peak_rss_mb"], 0)

    def test_top5_counts_ranks_up_to_five(self):
        from tools.evaluate import ranks

        got = ranks([{"r": 1}, {"r": 5}, {"r": 6}, {"r": None}], "r")
        self.assertEqual((got["top1"], got["top5"], got["top10"]), (1, 2, 3))

    def test_history_flag_reaches_every_query(self):
        from tools import evaluate

        seen = []

        class Fake:
            def __init__(self, root, model):
                pass

            def find(self, query, limit, mode, history=False):
                seen.append(history)
                return {"mode": mode, "results": []}

        with (
            mock.patch("tools.explorer.Explorer", Fake),
            mock.patch.object(evaluate, "resolve_targets", lambda root, rows: {}),
        ):
            evaluate.run_mode(Path("."), None, "text", [], history=True)
        self.assertEqual(seen, [True])
        a = evaluate.argparse.Namespace(
            release=Path("R"),
            model=Path("M"),
            set="control",
            split=None,
            history=True,
            only_ids=None,
            skip_unresolved=True,
        )
        self.assertIn("--history", evaluate.worker_args(a, "text"))

    def test_dev_set_targets_use_unit_ids_and_quotes(self):
        from tools.evaluate import DEV, dev_records

        self.assertEqual(len(DEV), 24)
        records = dev_records()
        targets = [r["targets"][0] for r in records]
        self.assertTrue(all(t["unit_id"] and len(t["quote"]) >= 20 for t in targets))
        sport = {
            r["question"]: r["targets"][0]["unit_id"]
            for r in records
            if "DU/2010/857" in r["targets"][0]["unit_id"]
        }
        self.assertEqual(len(set(sport.values())), 2)


@unittest.skipUnless(MODEL and RELEASE, "set LEXSCOPE_MODEL and LEXSCOPE_RELEASE")
class RealRelease(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.finder = retrieval.Finder(RELEASE, MODEL)

    def test_dev_targets_resolve(self):
        from tools.evaluate import dev_records, resolve_targets

        found = resolve_targets(RELEASE, dev_records())
        self.assertEqual(len(found), 24)
        ids = {
            r["question"]: t[0]["fragment_id"]
            for r, t in zip(dev_records(), found.values())
        }
        self.assertNotEqual(
            ids["sędzia sportowy ochrona funkcjonariusza publicznego"],
            ids["uprawianie sportu na pumptrackach"],
        )

    def test_chunk_span_matches_stored_chunking(self):
        """Second chunk of a real long unit starts at token 384 of its normalised text."""
        with retrieval.closing(retrieval.ro(RELEASE / "units.sqlite")) as db:
            body = db.execute(
                "SELECT body FROM units WHERE eli='DU/1974/141' AND label='Art. 97'"
            ).fetchone()[0]
        text = " ".join(body.split())
        ids = self.finder.vectors.splitter.encode(text, add_special_tokens=False)
        start, _ = self.finder.vectors.chunk_span(text, 384)
        self.assertEqual(start, ids.offsets[384][0])
        self.assertGreater(start, 1000)

    def test_hybrid_hit_from_later_chunk_shows_mid_unit_preview(self):
        query = "sprostowanie świadectwa pracy przez sąd pracy"
        hits = self.finder.find(query, 10, "hybrid")["results"]
        later = [h for h in hits if h.get("token_offset", 0) > 0]
        self.assertTrue(later, [h["label"] for h in hits])
        for hit in later:
            self.assertNotEqual(hit["preview_offset"], 0)
            self.assertTrue(hit["preview"].startswith("… "))


if __name__ == "__main__":
    unittest.main()
