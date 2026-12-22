"""Retrieval evaluation (C02): dev set and held-out control set, all search modes.

Every mode runs through Explorer.find, the function behind CLI, MCP and web. A target
counts only when the returned fragment is the target unit: dev targets by stable unit ID
and a verbatim quote, control targets by (ELI, label, occurrence) checked against the
SHA-256 of the unit text (tools/eval_control.py). Equal labels never count on their own.

Each mode runs in a fresh subprocess, so peak RSS and cold start belong to that mode
alone. Text modes load no model or vectors, as in a Basic install.

    python -m tools.evaluate RELEASE MODEL                   # dev set, all modes
    python -m tools.evaluate RELEASE MODEL --set control --split held_out --json OUT
"""

import argparse
import json
import math
import os
import platform
import sqlite3

try:
    import resource
except ImportError:  # Windows has no resource module
    resource = None
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from contextlib import closing
from pathlib import Path

# Development examples: tuning on these is allowed. Targets are stable unit IDs plus a
# verbatim quote of the unit; label is for readers and the held-out overlap check only.
DEV = [
    {
        "query": "wolność wyrażania swoich poglądów",
        "unit_id": "DU/1997/483:art-54",
        "label": "Art. 54",
        "quote": "Każdemu zapewnia się wolność wyrażania swoich poglądów",
    },
    {
        "query": "prawo do prywatności i ochrony życia rodzinnego",
        "unit_id": "DU/1997/483:art-47",
        "label": "Art. 47",
        "quote": "Każdy ma prawo do ochrony prawnej życia prywatnego, rodzinnego",
    },
    {
        "query": "prawo do nauki",
        "unit_id": "DU/1997/483:art-70",
        "label": "Art. 70",
        "quote": "Każdy ma prawo do nauki. Nauka do 18 roku życia jest obowiązkowa.",
    },
    {
        "query": "domniemanie niewinności oskarżonego",
        "unit_id": "DU/1997/555:art-5",
        "label": "Art. 5",
        "quote": "Oskarżonego uważa się za niewinnego, dopóki wina jego nie zostanie udowodniona",
    },
    {
        "query": "kto ponosi ciężar udowodnienia faktu",
        "unit_id": "DU/1964/93:art-6",
        "label": "Art. 6",
        "quote": "Ciężar udowodnienia faktu spoczywa na osobie",
    },
    {
        "query": "naprawienie szkody wyrządzonej z własnej winy",
        "unit_id": "DU/1964/93:art-415",
        "label": "Art. 415",
        "quote": "Kto z winy swej wyrządził drugiemu szkodę, obowiązany jest do jej naprawienia.",
    },
    {
        "query": "co to są dobra osobiste człowieka",
        "unit_id": "DU/1964/93:art-23",
        "label": "Art. 23",
        "quote": "Dobra osobiste człowieka, jak w szczególności zdrowie, wolność, cześć",
    },
    {
        "query": "kiedy pracodawca może mnie zwolnić dyscyplinarnie",
        "unit_id": "DU/1974/141:art-52",
        "label": "Art. 52",
        "quote": "Pracodawca może rozwiązać umowę o pracę bez wypowiedzenia z winy pracownika",
    },
    {
        "query": "ile dni urlopu wypoczynkowego mi przysługuje",
        "unit_id": "DU/1974/141:art-154",
        "label": "Art. 154",
        "quote": "Wymiar urlopu wynosi: 1) 20 dni – jeżeli pracownik jest zatrudniony krócej niż 10 lat",
    },
    {
        "query": "co to jest mobbing",
        "unit_id": "DU/1974/141:art-94^3",
        "label": "Art. 94[3]",
        "quote": "Pracodawca jest obowiązany systematycznie przeciwdziałać mobbingowi",
    },
    {
        "query": "wynagrodzenie za godziny nadliczbowe",
        "unit_id": "DU/1974/141:art-151^1",
        "label": "Art. 151[1]",
        "quote": "Za pracę w godzinach nadliczbowych, oprócz normalnego wynagrodzenia, przysługuje dodatek",
    },
    {
        "query": "ochrona przed wypowiedzeniem przed emeryturą",
        "unit_id": "DU/1974/141:art-39",
        "label": "Art. 39",
        "quote": "Pracodawca nie może wypowiedzieć umowy o pracę pracownikowi, któremu brakuje",
    },
    {
        "query": "jak długo urząd może załatwiać moją sprawę",
        "unit_id": "DU/1960/168:art-35",
        "label": "Art. 35",
        "quote": "Organy administracji publicznej obowiązane są załatwiać sprawy bez zbędnej zwłoki.",
    },
    {
        "query": "kiedy mogę wnieść ponaglenie",
        "unit_id": "DU/1960/168:art-37",
        "label": "Art. 37",
        "quote": "Stronie służy prawo do wniesienia ponaglenia, jeżeli",
    },
    {
        "query": "termin wniesienia odwołania od decyzji administracyjnej",
        "unit_id": "DU/1960/168:art-129",
        "label": "Art. 129",
        "quote": "Odwołanie wnosi się w terminie czternastu dni od dnia doręczenia decyzji stronie",
    },
    {
        "query": "ile dni na odstąpienie od umowy zawartej na odległość",
        "unit_id": "DU/2014/827:art-27",
        "label": "Art. 27",
        "quote": "może w terminie 14 dni odstąpić od niej bez podawania przyczyny",
    },
    {
        "query": "czy mogę zwrócić rzecz kupioną przez internet",
        "unit_id": "DU/2014/827:art-27",
        "label": "Art. 27",
        "quote": "może w terminie 14 dni odstąpić od niej bez podawania przyczyny",
    },
    {
        # The second Art. 38a of the sports act (two units share the label).
        "query": "sędzia sportowy ochrona funkcjonariusza publicznego",
        "unit_id": "DU/2010/857:art-38a:2",
        "label": "Art. 38a",
        "quote": "Sędzia sportowy, który wykonuje zadania związane z prowadzeniem współzawodnictwa sportowego",
    },
    {
        # The first Art. 38a of the sports act.
        "query": "uprawianie sportu na pumptrackach",
        "unit_id": "DU/2010/857:art-38a",
        "label": "Art. 38a",
        "quote": "skateparkach, rolkowiskach i pumptrackach stanowi powszechne korzystanie ze środowiska",
    },
    {
        "query": "dostęp do informacji publicznej bez wykazywania interesu prawnego",
        "unit_id": "DU/2001/1198:art-2",
        "label": "Art. 2",
        "quote": "Od osoby wykonującej prawo do informacji publicznej nie wolno żądać wykazania",
    },
    {
        "query": "co powinno zawierać świadectwo pracy",
        "unit_id": "DU/1974/141:art-97",
        "label": "Art. 97",
        "quote": "pracodawca jest obowiązany wydać pracownikowi świadectwo pracy w dniu",
    },
    {
        "query": "jak uzyskać zaświadczenie w urzędzie",
        "unit_id": "DU/1960/168:art-217",
        "label": "Art. 217",
        "quote": "Organ administracji publicznej wydaje zaświadczenie na żądanie osoby ubiegającej się o zaświadczenie.",
    },
    {
        "query": "odpowiedzialność za szkodę wyrządzoną przez zwierzę",
        "unit_id": "DU/1964/93:art-431",
        "label": "Art. 431",
        "quote": "Kto zwierzę chowa albo się nim posługuje, obowiązany jest do naprawienia wyrządzonej przez nie szkody",
    },
    {
        "query": "terminy przedawnienia roszczeń majątkowych",
        "unit_id": "DU/1964/93:art-118",
        "label": "Art. 118",
        "quote": "Jeżeli przepis szczególny nie stanowi inaczej, termin przedawnienia wynosi sześć lat",
    },
]
MODES = ("text", "inflected", "semantic", "hybrid")
NEEDS_MODEL = {"semantic", "hybrid"}
WARMUP = "rozgrzewka wyszukiwarki przed pomiarem"
K = 10


def dev_records():
    return [
        {
            "id": f"dev-{i:02d}",
            "question": d["query"],
            "domain": "dev",
            "style": "dev",
            "answerable": True,
            "split": "dev",
            "targets": [
                {
                    "unit_id": d["unit_id"],
                    "label": d["label"],
                    "quote": d["quote"],
                    "primary": True,
                }
            ],
        }
        for i, d in enumerate(DEV, 1)
    ]


def records(which, split=None):
    from tools import eval_control

    rows = []
    if which in ("dev", "all"):
        rows += dev_records()
    if which in ("control", "all"):
        for r in eval_control.load():
            rows.append({**r, "split": eval_control.split(r)})
    if split:
        rows = [r for r in rows if r["split"] in (split, "dev")]
    return rows


def resolve_targets(root, rows):
    """{record id: [{fragment_id, unit_id, label, primary}]} in this release.

    Raises ValueError when a target is missing, its quote is not in the unit text or a
    dev label disagrees with the resolved unit."""
    from tools import identity
    from tools.eval_control import locate, normalise

    root = Path(root)
    ident = root / "identity.sqlite"
    out = {}
    with closing(
        sqlite3.connect(f"file:{root / 'units.sqlite'}?mode=ro", uri=True)
    ) as db:
        for r in rows:
            found = []
            for t in r.get("targets") or []:
                if "unit_id" in t:
                    hit = (
                        identity.resolve(ident, t["unit_id"])
                        if ident.exists()
                        else None
                    )
                    if not hit or hit["status"] != "current":
                        raise ValueError(f"{r['id']}: unit {t['unit_id']} not current")
                    fid = hit["fragment_id"]
                    label, body = db.execute(
                        "SELECT label,body FROM units WHERE id=?", (fid,)
                    ).fetchone()
                    text = normalise(body)
                    if t.get("label") and t["label"] != label:
                        raise ValueError(f"{r['id']}: label {label} != {t['label']}")
                else:
                    hit = locate(db, t)
                    if hit is None:
                        raise ValueError(f"{r['id']}: target {t['label']} not found")
                    fid, text, _ = hit
                    label = t["label"]
                if t["quote"] not in text:
                    raise ValueError(f"{r['id']}: quote not in {fid}")
                found.append(
                    {"fragment_id": fid, "label": label, "primary": t["primary"]}
                )
            out[r["id"]] = found
    frags = [t["fragment_id"] for v in out.values() for t in v]
    ids = identity.annotate(ident, frags) if ident.exists() else {}
    for v in out.values():
        for t in v:
            t["unit_id"] = ids.get(t["fragment_id"], (None,))[0]
    return out


def machine():
    cpu = platform.processor()
    loadavg = None
    getloadavg = getattr(os, "getloadavg", None)
    if getloadavg is not None:
        try:
            loadavg = getloadavg()
        except (OSError, AttributeError):
            loadavg = None
    return {
        "cpu": cpu,
        "logical_cpus": os.cpu_count(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "loadavg_at_start": loadavg,
        "onnx_intra_op_threads": 3,
        "device": "CPU (onnxruntime CPUExecutionProvider)",
    }


def run_mode(root, model, mode, rows, history=False):
    """Run one mode in this process. Ranks are 1-based within the top K, or None.

    history=True searches acts outside the default scope too (find --history)."""
    started = time.monotonic()
    from tools.explorer import Explorer

    targets = resolve_targets(root, rows)
    t0 = time.monotonic()
    app = Explorer(root, model if mode in NEEDS_MODEL else None)
    load_s = time.monotonic() - t0
    t0 = time.monotonic()
    app.find(WARMUP, K, mode, history)
    first_s = time.monotonic() - t0
    cold_s = time.monotonic() - started
    out = []
    for r in rows:
        t0 = time.monotonic()
        found = app.find(r["question"], K, mode, history)
        ms = 1000 * (time.monotonic() - t0)
        hits = found["results"]
        want = targets[r["id"]]
        primary = {t["fragment_id"] for t in want if t["primary"]}
        anyone = {t["fragment_id"] for t in want}
        rank = {
            name: next((i for i, h in enumerate(hits, 1) if h["id"] in ids), None)
            for name, ids in (("strict", primary), ("lenient", anyone))
        }
        top = hits[0] if hits else None
        out.append(
            {
                "id": r["id"],
                "mode": found["mode"],
                "ms": round(ms, 2),
                "n": len(hits),
                **rank,
                "top": top
                and {
                    k: top.get(k)
                    for k in (
                        "unit_id",
                        "id",
                        "eli",
                        "label",
                        "title",
                        "score",
                        "similarity",
                        "preview",
                    )
                },
                "hits": [h.get("unit_id") or h["id"] for h in hits],
            }
        )
    return {
        "mode": mode,
        "load_s": round(load_s, 3),
        "first_query_s": round(first_s, 3),
        "cold_start_s": round(cold_s, 3),
        "peak_rss_mb": round(
            (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
            if resource is not None
            else 0.0,
            1,
        ),
        "targets": targets,
        "rows": out,
    }


def pct(values, q):
    """Nearest-rank percentile."""
    values = sorted(values)
    return values[max(0, math.ceil(q * len(values)) - 1)] if values else None


def ranks(rows, key):
    n = len(rows)
    got = [r[key] for r in rows]
    return {
        "top1": sum(x == 1 for x in got),
        "top5": sum(x is not None and x <= 5 for x in got),
        "top10": sum(x is not None for x in got),
        "mrr": round(sum(1 / x for x in got if x) / n, 3) if n else None,
    }


def auc(pos, neg):
    """P(score of an answerable question > score of an unanswerable one)."""
    if not pos or not neg:
        return None
    wins = sum((p > q) + 0.5 * (p == q) for p in pos for q in neg)
    return round(wins / (len(pos) * len(neg)), 3)


def separation(pos, neg):
    """How well a top-hit signal separates answerable from unanswerable questions."""
    if not pos or not neg:
        return None
    out = {
        "auc": auc(pos, neg),
        "answerable": {
            "min": min(pos),
            "p10": pct(pos, 0.1),
            "median": statistics.median(pos),
        },
        "unanswerable": {
            "median": statistics.median(neg),
            "p90": pct(neg, 0.9),
            "max": max(neg),
        },
    }
    # Thresholds that keep 95% / 90% of answerable questions: share of unanswerable cut.
    for keep in (0.95, 0.9):
        cut = pct(pos, 1 - keep)
        out[f"keep_{int(keep * 100)}"] = {
            "threshold": cut,
            "unanswerable_rejected": round(sum(q < cut for q in neg) / len(neg), 3),
        }
    return out


def summarise(rows, run):
    by_id = {r["id"]: r for r in run["rows"]}
    ans = [r for r in rows if r["answerable"]]
    una = [r for r in rows if not r["answerable"]]
    got = [by_id[r["id"]] for r in ans]
    times = [x["ms"] for x in run["rows"]]
    report = {
        "mode": run["mode"],
        "answerable": len(ans),
        "strict": ranks(got, "strict"),
        "lenient": ranks(got, "lenient"),
        "latency_ms": {
            "median": round(statistics.median(times), 1) if times else None,
            "p95": round(pct(times, 0.95), 1) if times else None,
            "max": round(max(times), 1) if times else None,
        },
        "load_s": run["load_s"],
        "first_query_s": run["first_query_s"],
        "cold_start_s": run["cold_start_s"],
        "peak_rss_mb": run["peak_rss_mb"],
        "address_overrides": sum(x["mode"] == "address" for x in run["rows"]),
    }
    splits = defaultdict(list)
    for r in ans:
        splits[r.get("split", "all")].append(by_id[r["id"]])
    report["by_split"] = {
        g: {"n": len(v), "strict": ranks(v, "strict"), "lenient": ranks(v, "lenient")}
        for g, v in sorted(splits.items())
    }
    for key in ("domain", "style"):
        groups = defaultdict(list)
        for r in ans:
            groups[r[key]].append(by_id[r["id"]])
        report["by_" + key] = {
            g: {"n": len(v), **ranks(v, "lenient")} for g, v in sorted(groups.items())
        }
    empty = [by_id[r["id"]]["n"] == 0 for r in una]
    report["unanswerable"] = {"n": len(una), "empty": sum(empty)}
    for signal in ("score", "similarity"):
        pos = [
            by_id[r["id"]]["top"][signal]
            for r in ans
            if by_id[r["id"]]["top"] and by_id[r["id"]]["top"].get(signal) is not None
        ]
        neg = [
            by_id[r["id"]]["top"][signal]
            for r in una
            if by_id[r["id"]]["top"] and by_id[r["id"]]["top"].get(signal) is not None
        ]
        sep = separation(pos, neg)
        if sep:
            report["unanswerable"][signal] = sep
    return report


def failures(rows, run, n=5):
    """Answerable questions whose first result is not an acceptable target."""
    by_id = {r["id"]: r for r in run["rows"]}
    out = []
    for r in rows:
        got = by_id[r["id"]]
        if not r["answerable"] or got["lenient"] == 1:
            continue
        want = run["targets"][r["id"]]
        top = got["top"] or {}
        out.append(
            {
                "id": r["id"],
                "question": r["question"],
                "style": r["style"],
                "expected": [t["unit_id"] for t in want if t["primary"]],
                "expected_label": next(t["label"] for t in want if t["primary"]),
                "rank": got["lenient"],
                "first": top
                and {
                    "unit_id": top.get("unit_id"),
                    "label": top.get("label"),
                    "title": (top.get("title") or "")[:90],
                    "preview": (top.get("preview") or "")[:140],
                },
            }
        )
    # Misses first, then low ranks, stable by id.
    out.sort(key=lambda x: (x["rank"] is not None, x["rank"] or 0, x["id"]))
    return out[:n]


def table(reports):
    head = (
        "| tryb | ścisłe top1 | top10 | MRR | łagodne top1 | top10 | MRR "
        "| mediana ms | p95 ms | RSS MB | zimny start s |"
    )
    lines = [head, "|" + "---|" * 11]
    for rep in reports:
        s, le, t = rep["strict"], rep["lenient"], rep["latency_ms"]
        n = rep["answerable"]
        lines.append(
            f"| {rep['mode']} | {s['top1']}/{n} | {s['top10']}/{n} | {s['mrr']:.3f} "
            f"| {le['top1']}/{n} | {le['top10']}/{n} | {le['mrr']:.3f} "
            f"| {t['median']} | {t['p95']} | {rep['peak_rss_mb']:.0f} | {rep['cold_start_s']:.1f} |"
        )
    return "\n".join(lines)


def resolvable(root, rows):
    """(rows whose targets resolve in this release, [(id, reason)] of the others).

    Segmentation may change between releases (units-v1 -> v2): a control target can
    then be missing. Such questions are reported, never silently counted as misses."""
    keep, skipped = [], []
    for r in rows:
        try:
            resolve_targets(root, [r])
        except ValueError as e:
            skipped.append((r["id"], str(e)))
        else:
            keep.append(r)
    return keep, skipped


def select(a, rows):
    if a.only_ids:
        wanted = set(a.only_ids.read_text().split())
        rows = [r for r in rows if r["id"] in wanted]
    skipped = []
    if a.skip_unresolved:
        rows, skipped = resolvable(a.release, rows)
    return rows, skipped


def worker_args(a, mode):
    args = [sys.executable, "-m", "tools.evaluate", str(a.release), str(a.model)]
    args += ["--set", a.set, "--worker", mode]
    args += ["--history"] if a.history else []
    args += ["--only-ids", str(a.only_ids)] if a.only_ids else []
    args += ["--skip-unresolved"] if a.skip_unresolved else []
    return args + (["--split", a.split] if a.split else [])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("release", type=Path)
    p.add_argument("model", type=Path)
    p.add_argument("--set", choices=("dev", "control", "all"), default="dev")
    p.add_argument("--split", choices=("tune", "held_out"))
    p.add_argument("--modes", default=",".join(MODES))
    p.add_argument("--json", type=Path, help="write the full report here")
    p.add_argument(
        "--history", action="store_true", help="include acts outside the default scope"
    )
    p.add_argument(
        "--skip-unresolved",
        action="store_true",
        help="leave out (and list) questions whose targets do not resolve here",
    )
    p.add_argument("--only-ids", type=Path, help="file of record ids to evaluate")
    p.add_argument("--worker", choices=MODES, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    rows, skipped = select(a, records(a.set, a.split))
    if a.worker:
        json.dump(run_mode(a.release, a.model, a.worker, rows, a.history), sys.stdout)
        return
    report = {
        "set": a.set,
        "split": a.split,
        "history": a.history,
        "skipped_unresolved": skipped,
        "k": K,
        "records": len(rows),
        "machine": machine(),
        "modes": {},
    }
    reports = []
    for mode in a.modes.split(","):
        proc = subprocess.run(
            worker_args(a, mode),
            capture_output=True,
            text=True,
            check=False,
            cwd=Path(__file__).resolve().parent.parent,
        )
        if proc.returncode:
            sys.exit(f"{mode} failed:\n{proc.stderr}")
        run = json.loads(proc.stdout)
        rep = summarise(rows, run)
        reports.append(rep)
        report["modes"][mode] = {
            **rep,
            "failures": failures(rows, run, 8),
            "rows": run["rows"],
        }
        print(f"{mode} done", file=sys.stderr)
    report["targets"] = run["targets"]
    print(table(reports))
    for rep in reports:
        u = rep["unanswerable"]
        if u["n"]:
            sim = u.get("similarity", {}).get("auc")
            score = u.get("score", {}).get("auc")
            print(
                f"{rep['mode']}: unanswerable {u['n']}, empty {u['empty']}, "
                f"AUC score {score}, AUC similarity {sim}"
            )
    if a.json:
        a.json.write_text(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
