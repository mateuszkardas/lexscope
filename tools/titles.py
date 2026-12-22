"""Act title search shared by CLI, MCP and the web reader (D02).

The release title list (acts.sqlite) is small, so matching runs in memory. A query
matches an act when every content word of the query (after expanding common
abbreviations such as kpa, ppsa or ksh) matches a word of the title by a shared
stem prefix or, when Morfeusz is installed, by an inflected form. Ranking prefers,
in this order: the act's own name equal to the query, the name starting with the
query, the query inside the name, then only elsewhere in the title; acts that are
not amending or implementing acts; statutes and codes before regulations when the
query does not ask for a regulation; the act whose own name is closest in length to
the query; the newer year (the latest act of a name is the one in force, not the
original); shorter titles.
"""

import re

from tools.build_snapshot import fold

# Common abbreviations of Polish codes and statutes, folded (no diacritics).
ABBREVIATIONS = {
    "kc": "kodeks cywilny",
    "kpc": "kodeks postepowania cywilnego",
    "kk": "kodeks karny",
    "kpk": "kodeks postepowania karnego",
    "kkw": "kodeks karny wykonawczy",
    "kks": "kodeks karny skarbowy",
    "kp": "kodeks pracy",
    "kpa": "kodeks postepowania administracyjnego",
    "kro": "kodeks rodzinny i opiekunczy",
    "ksh": "kodeks spolek handlowych",
    "kw": "kodeks wykroczen",
    "kpw": "kodeks postepowania w sprawach o wykroczenia",
    "km": "kodeks morski",
    "ppsa": "prawo o postepowaniu przed sadami administracyjnymi",
    "pzp": "prawo zamowien publicznych",
    "op": "ordynacja podatkowa",
    "pb": "prawo budowlane",
    "prd": "prawo o ruchu drogowym",
    "pos": "prawo ochrony srodowiska",
    "usp": "prawo o ustroju sadow powszechnych",
    "pit": "o podatku dochodowym od osob fizycznych",
    "cit": "o podatku dochodowym od osob prawnych",
    "vat": "o podatku od towarow i uslug",
    "kodo": "o ochronie danych osobowych",
    "uodo": "o ochronie danych osobowych",
    "ufp": "o finansach publicznych",
    "upea": "o postepowaniu egzekucyjnym w administracji",
}
# Words that name the kind of act rather than the act.
KIND_WORDS = {
    "ustawa": "statute",
    "ustawy": "statute",
    "ustawie": "statute",
    "ustawe": "statute",
    "ustawa:": "statute",
    "rozporzadzenie": "regulation",
    "rozporzadzenia": "regulation",
    "rozporzadzeniu": "regulation",
}
SHORT_OK = {"o", "w", "i", "z", "na", "do", "od", "po", "za", "we", "ze"}
WORD = re.compile(r"[^\W_]+")
DATE = re.compile(r"\bz dnia \d{1,2} [^\W\d_]+ \d{4} r\.?\s*")
DERIVED = re.compile(
    r"^(o zmianie|zmieniajac|przepisy wprowadzajace|o wejsciu w zycie|w sprawie ogloszenia|"
    r"o uchyleniu|uchylajac|o ratyfikacji|w sprawie zmiany)"
)
ELI = re.compile(r"^du/(\d{4})/(\d+)$")
DZU = re.compile(r"^dz\.?\s*u\.?\s*(?:z\s*)?(\d{4})\s*(?:r\.)?\s*poz\.?\s*(\d+)$")
KIND_RANK = {"constitution": 0, "statute": 1, "regulation": 2}


def words(text):
    return WORD.findall(fold(text))


def name_of(title):
    """The act's own name: the folded title after 'z dnia … r.' and a dash."""
    folded = fold(title).strip()
    found = DATE.search(folded)
    if found and folded.startswith("konstytucja"):
        rest = folded[: found.start()]
    elif found:
        rest = folded[found.end() :]
    else:
        rest = folded
    rest = re.sub(r"^[\s\-–—:]+", "", rest)
    return re.sub(r"[\s.]+$", "", rest)


def _variants(word):
    try:
        from tools.inflection import variants

        return set(variants(word))
    except ImportError:  # Morfeusz is optional (semantic extra)
        return set()


def stem_match(query_word, title_word):
    if len(query_word) <= 2 or len(title_word) <= 2:
        return query_word == title_word
    if query_word.isdigit() or title_word.isdigit():
        return query_word == title_word
    k = len(query_word) if len(query_word) <= 4 else max(4, len(query_word) - 2)
    return title_word.startswith(query_word[:k])


class TitleIndex:
    def __init__(self, titles, kinds=None):
        """titles: {eli: title}; kinds: {eli: 'statute'|'regulation'|'constitution'}."""
        self.rows = []
        kinds = kinds or {}
        for eli, title in titles.items():
            name = name_of(title or "")
            self.rows.append(
                {
                    "eli": eli,
                    "title": title,
                    "kind": kinds.get(eli),
                    "name": name,
                    "name_words": WORD.findall(name),
                    "words": set(words(title or "")),
                    "derived": bool(DERIVED.match(name)),
                }
            )
        self.by_eli = {r["eli"]: r for r in self.rows}
        self.postings = {}
        for i, r in enumerate(self.rows):
            for w in r["words"]:
                self.postings.setdefault(w, []).append(i)
        self._cache = {}

    def parse(self, query):
        """Folded query words with the act kind it asks for and abbreviations expanded."""
        raw = fold(query).strip()
        compact = re.sub(r"[.\s]", "", raw)
        if compact in ABBREVIATIONS:
            return ABBREVIATIONS[compact].split(), None, compact
        out, kind = [], None
        for w in WORD.findall(raw):
            if w in KIND_WORDS and not out:
                kind = KIND_WORDS[w]
                continue
            out.extend(ABBREVIATIONS.get(w, w).split())
        return out, kind, None

    def _matcher(self, qw):
        if qw not in self._cache:
            extra = _variants(qw) if len(qw) > 3 and qw.isalpha() else set()
            self._cache[qw] = extra
        extra = self._cache[qw]
        return lambda tw: stem_match(qw, tw) or tw in extra

    def search(self, query, limit=30, offset=0):
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("limit 1–100, offset >= 0")
        query = (query or "").strip()
        if len(query) > 500:
            raise ValueError("Query too long")
        folded = fold(query).strip()
        direct = ELI.match(folded) or DZU.match(folded)
        if direct:
            eli = f"DU/{direct.group(1)}/{direct.group(2)}"
            hit = self.by_eli.get(eli)
            results = [self.result(hit, "eli")] if hit else []
            return {"total": len(results), "offset": 0, "results": results[:limit]}
        qwords, kind, abbreviation = self.parse(query)
        content = [w for w in qwords if w not in SHORT_OK] or qwords
        if not content:
            return {"total": 0, "offset": offset, "results": []}
        matchers = [(w, self._matcher(w)) for w in content]
        candidates = None
        for _, m in matchers:
            hits = {i for tw, ids in self.postings.items() if m(tw) for i in ids}
            candidates = hits if candidates is None else candidates & hits
        scored = []
        for i in sorted(candidates):
            row = self.rows[i]
            name = row["name_words"]
            level = self.level(qwords, content, name, matchers)
            want = kind or ("statute" if abbreviation else None)
            kind_rank = KIND_RANK.get(row["kind"], 3)
            if want == "regulation":
                kind_rank = 0 if row["kind"] == "regulation" else 1
            year = int(row["eli"].split("/")[1]) if ELI.match(fold(row["eli"])) else 0
            scored.append(
                (
                    (
                        # "rozporządzenie …" or "ustawa …" asks for that kind first.
                        bool(kind) and row["kind"] != kind,
                        level,
                        row["derived"],
                        kind_rank,
                        len(row["name_words"]),
                        -year,  # newest first (unknown year 0 last)
                        len(row["title"]),
                        row["eli"],
                    ),
                    row,
                    level,
                )
            )
        scored.sort(key=lambda x: x[0])
        names = {0: "name_exact", 1: "name_prefix", 2: "in_name", 3: "in_title"}
        return {
            "total": len(scored),
            "offset": offset,
            "results": [
                self.result(row, names[level])
                for _, row, level in scored[offset : offset + limit]
            ],
        }

    @staticmethod
    def level(qwords, content, name, matchers):
        """0 exact name, 1 name starts with the query, 2 all words in the name, 3 elsewhere."""

        def same(seq_q, seq_t):
            return len(seq_q) == len(seq_t) and all(
                (stem_match(a, b) if a not in SHORT_OK else a == b)
                for a, b in zip(seq_q, seq_t, strict=True)
            )

        q = list(qwords)
        # "ustawa o sporcie" is stored as "o sporcie"; "konstytucja" as its full name.
        if same(q, name):
            return 0
        if len(q) <= len(name) and same(q, name[: len(q)]):
            return 1
        if all(any(m(tw) for tw in name) for _, m in matchers):
            return 2
        return 3

    def result(self, row, match):
        eli = row["eli"]
        year = eli.split("/")[1] if "/" in eli else None
        return {
            "eli": eli,
            "title": row["title"],
            "kind": row["kind"],
            "year": year,
            "derived": row["derived"],
            "match": match,
        }


def evaluate(index, cases):
    """Top-1 and top-3 hits for [{'q':…, 'eli':…}] cases; returns counts and misses."""
    top1 = top3 = 0
    misses = []
    for case in cases:
        found = [r["eli"] for r in index.search(case["q"], 3)["results"]]
        top1 += bool(found and found[0] == case["eli"])
        top3 += case["eli"] in found
        if not found or found[0] != case["eli"]:
            misses.append({"q": case["q"], "expected": case["eli"], "got": found})
    return {"cases": len(cases), "top1": top1, "top3": top3, "misses": misses}
