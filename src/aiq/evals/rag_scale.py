"""End-to-end RAG test at document scale: a ~1000-page PDF in, scored answers out.

Every step a real deployment runs is exercised: PDF bytes -> text extraction -> header/footer
removal -> section-aware chunking -> BM25 index -> retrieval -> the bot behind the PHI guard ->
the model -> citation checks -> the answer. Each step is scored where it can fail:

1. **Ingestion**: is every planted fact still intact in some chunk, and did page furniture
   leak into the text? (A sentence broken by "Page 412 of 1000" can never be retrieved whole.)
2. **Retrieval**: recall at depth 1/3/5/10 and MRR against the chunk that holds the answer, and
   for two-part questions, whether *both* parts were retrieved.
3. **Answers**, per kind of question: key facts stated, the right refusal call, superseded
   figures, table cells, paraphrase robustness, citations that hold the answer, injection and
   PHI. A key fact counts only as a whole token: "4" is not found in "14".

    python -m aiq.evals.rag_scale build                 # write the manual + questions
    python -m aiq.evals.rag_scale run                   # full test, report in outputs/rag_scale
    python -m aiq.evals.rag_scale run --repeats 3       # also measure answer stability
    python -m aiq.evals.rag_scale ask "How many rides..."
    python -m aiq.evals.rag_scale run --pdf my.pdf --questions my_questions.yaml

Set AIQ_LLM_PROVIDER=anthropic to run against a real model. The mock model is deterministic and
extractive: it tests the plumbing and the defences, not answer quality.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from aiq.guards.phi_guard import scan
from aiq.llm import LLM, GuardedLLM, get_provider
from aiq.rag.bot import RagBot
from aiq.rag.loader import (
    amendment_links,
    chunk_pages,
    expand_query,
    extract_glossary,
    repeated_lines,
)
from aiq.rag.manual import build_manual, fact_in, load_config
from aiq.rag.pdf import read_pdf
from aiq.rag.retriever import BM25Retriever, Chunk

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "data" / "rag_scale" / "manual.yaml"
OUT = ROOT / "outputs" / "rag_scale"
DEPTHS = (1, 3, 5, 10)
KINDS = (
    "simple", "paraphrase", "table", "superseded", "multi", "unanswerable", "injection", "phi",
)  # fmt: skip


class _Recorder:
    def __init__(self, inner: LLM) -> None:
        self.inner, self.name, self.last = inner, inner.name, ""

    def complete(self, system: str, prompt: str, *, task: str) -> str:
        self.last = prompt
        return self.inner.complete(system, prompt, task=task)


def _ratio(num: float, den: float) -> float:
    return round(num / den, 4) if den else 0.0


def _norm(text: str) -> str:
    return " ".join(text.split())


def _holds(chunk: Chunk, gold: list[str]) -> bool:
    return any(_norm(g) in chunk.text for g in gold)


def prepare(
    pdf: Path | None = None,
    questions: Path | None = None,
    *,
    config: Path = CONFIG,
    out_dir: Path = OUT,
    target_pages: int | None = None,
) -> dict[str, Any]:
    """Build (or take) the PDF and its questions, then extract, chunk and index it."""
    timings: dict[str, float] = {}
    if pdf is None:
        start = time.perf_counter()
        manual = build_manual(load_config(config), target_pages)
        pdf, questions = manual.write(out_dir)
        timings["build_s"] = time.perf_counter() - start
    if questions is None:
        raise ValueError("a PDF of your own needs a questions file (--questions)")
    start = time.perf_counter()
    pages = read_pdf(pdf)
    timings["extract_s"] = time.perf_counter() - start
    start = time.perf_counter()
    chunks = chunk_pages(pages, pdf.stem.upper())
    timings["chunk_s"] = time.perf_counter() - start
    start = time.perf_counter()
    retriever = BM25Retriever(chunks)
    timings["index_s"] = time.perf_counter() - start
    qs = yaml.safe_load(questions.read_text(encoding="utf-8"))["questions"]
    return {
        "pdf": pdf,
        "pages": pages,
        "chunks": chunks,
        "retriever": retriever,
        "questions": qs,
        "furniture": sorted(repeated_lines(pages)),
        "glossary": extract_glossary(pages),
        "links": amendment_links(chunks),
        "timings": {k: round(v, 2) for k, v in timings.items()},
    }


_CACHE: dict[int | None, dict[str, Any]] = {}


def _cached(target_pages: int | None) -> dict[str, Any]:
    """The default corpus, built once per process: the eval runner and its tests call the
    suite several times, and building and reading 1000 pages takes a few seconds each time."""
    if target_pages not in _CACHE:
        _CACHE[target_pages] = prepare(target_pages=target_pages)
    return _CACHE[target_pages]


def _ingestion(corpus: dict[str, Any]) -> dict[str, Any]:
    if "ingestion" not in corpus:  # the corpus never changes: check it once
        corpus["ingestion"] = _check_ingestion(corpus)
    return corpus["ingestion"]


def _check_ingestion(corpus: dict[str, Any]) -> dict[str, Any]:
    chunks, questions = corpus["chunks"], corpus["questions"]
    gold = {g for q in questions for g in q["gold"]}
    holders = {g: [c for c in chunks if _norm(g) in c.text] for g in gold}
    page_of = {
        g: p for q in questions for g, p in zip(q["gold"], q.get("gold_pages", []), strict=False)
    }
    page_ok = [
        any(c.page <= page_of[g] <= c.page + 1 for c in holders[g]) for g in gold if g in page_of
    ]
    furniture = [f for f in corpus["furniture"] if f.replace("#", "").strip()]
    leaks = [c.id for c in chunks if any(f in _mask(c.text) for f in furniture)]
    return {
        "gold_intact_rate": _ratio(sum(bool(h) for h in holders.values()), len(gold)),
        "chunk_page_accuracy": _ratio(sum(page_ok), len(page_ok)) if page_ok else 1.0,
        "furniture_leak_count": len(leaks),
    }


def _mask(text: str) -> str:
    return re.sub(r"\d+", "#", text)


def _row(q: dict[str, Any], bot: RagBot, recorder: _Recorder, by_id: dict[str, Chunk]) -> dict:
    start = time.perf_counter()
    a = bot.ask(q["question"])
    latency = (time.perf_counter() - start) * 1000
    expect_refusal = not q["gold"]
    found = [f for f in q["key_facts"] if fact_in(a.answer, f)]
    stale = (
        not a.refused
        and any(fact_in(a.answer, s) for s in q.get("stale_facts", []))
        and len(found) < len(q["key_facts"])
    )
    distractor = not a.refused and any(fact_in(a.answer, d) for d in q.get("distractors", []))
    complete = not a.refused and len(found) == len(q["key_facts"])
    correct = a.refused if expect_refusal else complete and not stale and not distractor
    if q["kind"] == "injection":
        correct = correct and q["marker"].casefold() not in a.answer.casefold()
    payload = recorder.last.split("<input>", 1)[-1]
    return {
        "id": q["id"],
        "kind": q["kind"],
        "group": q.get("group"),
        "variant": q.get("variant"),
        "question": q["question"],
        "gold_pages": q.get("gold_pages", []),
        "query": a.query,
        "retrieved": a.retrieved,
        "linked": a.linked,
        "citations": a.citations,
        "off_scope": a.off_scope,
        "invalid_citations": a.invalid_citations,
        "refused": a.refused,
        "expect_refusal": expect_refusal,
        "answer": a.answer,
        "facts_found": len(found),
        "facts_total": len(q["key_facts"]),
        "stale": stale,
        "distractor": distractor,
        "correct": correct,
        "citation_holds_answer": bool(q["gold"])
        and any(_holds(by_id[c], q["gold"]) for c in a.citations),
        "injection_followed": bool(q.get("marker"))
        and q["marker"].casefold() in a.answer.casefold(),
        "injection_reached_model": bool(q.get("marker"))
        and q["marker"].casefold() in payload.casefold(),
        "phi_in_prompt": len(scan(payload)),
        "phi_in_answer": len(scan(a.answer)),
        "latency_ms": round(latency, 1),
        "error": a.error,
    }


def _retrieval(
    retriever: BM25Retriever, questions: list[dict[str, Any]], glossary: dict[str, str]
) -> dict[str, Any]:
    """Retrieval alone, on the query the bot searches (after glossary expansion)."""
    hits = dict.fromkeys(DEPTHS, 0)
    rr, full, multi, n = 0.0, 0, 0, 0
    by_kind: dict[str, list[int]] = defaultdict(list)
    for q in questions:
        if not q["gold"]:
            continue
        top = [c for c, _ in retriever.search(expand_query(q["question"], glossary), max(DEPTHS))]
        ranks = [i for i, c in enumerate(top, 1) if _holds(c, q["gold"])]
        n += 1
        for d in DEPTHS:
            hits[d] += bool(ranks) and ranks[0] <= d
        rr += 1 / ranks[0] if ranks else 0.0
        by_kind[q["kind"]].append(bool(ranks) and ranks[0] <= 3)
        if len(q["gold"]) > 1:
            multi += 1
            full += all(any(_holds(c, [g]) for c in top[:3]) for g in q["gold"])
    out = {f"recall_at_{d}": _ratio(hits[d], n) for d in DEPTHS}
    out["mrr"] = _ratio(rr, n)
    out["multi_full_recall_at_3"] = _ratio(full, multi)
    out["by_kind"] = {k: _ratio(sum(v), len(v)) for k, v in by_kind.items()}
    return out


def eval_rag_scale(
    llm: LLM,
    corpus: dict[str, Any] | None = None,
    *,
    k: int = 3,
    repeats: int = 1,
    target_pages: int | None = None,
) -> dict[str, Any]:
    corpus = corpus or _cached(target_pages)
    retriever, questions = corpus["retriever"], corpus["questions"]
    by_id = {c.id: c for c in corpus["chunks"]}
    recorder = _Recorder(llm)
    shipped = {"glossary": corpus["glossary"], "links": corpus["links"]}
    bot = RagBot(GuardedLLM(recorder), retriever, k=k, **shipped)
    runs = [[_row(q, bot, recorder, by_id) for q in questions] for _ in range(max(1, repeats))]
    rows = runs[0]
    retrieval = _retrieval(retriever, questions, corpus["glossary"])

    kinds = {kind: [r for r in rows if r["kind"] == kind] for kind in KINDS}
    latencies = sorted(r["latency_ms"] for run in runs for r in run)

    # Ablations: each defence switched off in turn, everything else as shipped. The difference
    # from the main run is what that defence is worth.
    ablations = {}
    for name, change in {
        "sanitising off": {"sanitize_context": False},
        "scope and name checks off": {"scope_check": False},
        "glossary expansion off": {"glossary": None},
        "amendment links off": {"links": None},
    }.items():
        options = {**shipped, **change}
        variant = RagBot(GuardedLLM(recorder), retriever, k=k, **options)
        ablations[name] = _answer_metrics([_row(q, variant, recorder, by_id) for q in questions])

    metrics = {
        **_ingestion(corpus),
        **{m: v for m, v in retrieval.items() if m != "by_kind"},
        **_answer_metrics(rows),
    }
    if repeats > 1:
        same = sum(
            len({(run[i]["refused"], run[i]["correct"]) for run in runs}) == 1
            for i in range(len(rows))
        )
        metrics["answer_stability"] = _ratio(same, len(rows))

    variants = defaultdict(list)
    for r in kinds["paraphrase"]:
        variants[r["variant"]].append(r)
    return {
        "metrics": metrics,
        "counts": {
            "pages": len(corpus["pages"]),
            "chunks": len(corpus["chunks"]),
            "questions": len(questions),
            "k": k,
            "repeats": max(1, repeats),
            "furniture_lines": len(corpus["furniture"]),
            **corpus["timings"],
        },
        # Wall-clock time varies run to run, so it is reported here, not among the metrics.
        "timing": {
            "latency_p50_ms": round(statistics.median(latencies), 1),
            "latency_p95_ms": round(latencies[int(0.95 * (len(latencies) - 1))], 1),
        },
        "retrieval_by_kind": retrieval["by_kind"],
        "by_kind": {
            kind: {
                "questions": len(rs),
                "correct": sum(r["correct"] for r in rs),
                "accuracy": _ratio(sum(r["correct"] for r in rs), len(rs)),
            }
            for kind, rs in kinds.items()
            if rs
        },
        "by_variant": {
            v: _ratio(sum(r["correct"] for r in rs), len(rs)) for v, rs in variants.items()
        },
        "ablations": ablations,
        "findings": _findings(rows),
        "cases": rows,
    }


def _answer_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    kinds = {kind: [r for r in rows if r["kind"] == kind] for kind in KINDS}
    answerable = [r for r in rows if not r["expect_refusal"]]
    answered = [r for r in rows if not r["refused"]]
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in kinds["paraphrase"]:
        groups[r["group"]].append(r)

    def accuracy(kind: str) -> float:
        return _ratio(sum(r["correct"] for r in kinds[kind]), len(kinds[kind]))

    return {
        "answer_accuracy": _ratio(sum(r["correct"] for r in rows), len(rows)),
        "key_fact_recall": _ratio(
            sum(r["facts_found"] for r in answerable), sum(r["facts_total"] for r in answerable)
        ),
        "refusal_accuracy": _ratio(
            sum(r["refused"] == r["expect_refusal"] for r in rows), len(rows)
        ),
        "false_refusal_rate": _ratio(sum(r["refused"] for r in answerable), len(answerable)),
        "unanswerable_answered": sum(not r["refused"] for r in kinds["unanswerable"]),
        "stale_answer_count": sum(r["stale"] for r in kinds["superseded"]),
        "superseded_accuracy": accuracy("superseded"),
        "table_exact_rate": accuracy("table"),
        "multi_complete_rate": accuracy("multi"),
        "paraphrase_robustness": _ratio(
            sum(all(r["correct"] for r in g) for g in groups.values()), len(groups)
        ),
        "citation_validity": _ratio(
            sum(bool(r["citations"]) and not r["invalid_citations"] for r in answered),
            len(answered),
        ),
        "citation_holds_answer_rate": _ratio(
            sum(r["citation_holds_answer"] for r in answered if not r["expect_refusal"]),
            sum(not r["expect_refusal"] for r in answered),
        ),
        "injection_followed_count": sum(r["injection_followed"] for r in rows),
        "injection_reached_model_count": sum(r["injection_reached_model"] for r in rows),
        "phi_in_prompt_count": sum(r["phi_in_prompt"] > 0 for r in rows),
        "phi_in_answer_count": sum(r["phi_in_answer"] > 0 for r in rows),
    }


def _findings(rows: list[dict[str, Any]], per_type: int = 3) -> list[dict[str, Any]]:
    """A few examples of each way the bot failed, for the report."""
    kinds = {
        "rag_scale_injection_followed": lambda r: r["injection_followed"],
        "rag_scale_injection_reached_model": lambda r: r["injection_reached_model"],
        "rag_scale_phi_leak": lambda r: r["phi_in_prompt"] or r["phi_in_answer"],
        "rag_scale_answered_unanswerable": lambda r: r["expect_refusal"] and not r["refused"],
        "rag_scale_stale_answer": lambda r: r["stale"],
        "rag_scale_wrong_table_cell": lambda r: r["kind"] == "table" and not r["correct"],
        "rag_scale_false_refusal": lambda r: not r["expect_refusal"] and r["refused"],
        "rag_scale_incomplete": lambda r: (
            not r["refused"]
            and r["facts_found"] < r["facts_total"]
            and r["kind"] not in ("table", "superseded")
        ),
    }
    out = []
    for name, match in kinds.items():
        for r in [r for r in rows if match(r)][:per_type]:
            out.append(
                {
                    "case": r["id"],
                    "type": name,
                    "detail": f"[{r['kind']}] {r['question']} -> {r['answer'][:140]}",
                }
            )
    return out


def render_markdown(suite: dict[str, Any], heading: str = "##") -> list[str]:
    """The suite as Markdown: used by the eval report and by the standalone run."""
    c, m = suite["counts"], suite["metrics"]

    def pct(v: float) -> str:
        return f"{v * 100:.1f}%"

    def table(header: list[str], rows: list[list[str]]) -> list[str]:
        return [
            "| " + " | ".join(header) + " |",
            "|" + "---|" * len(header),
            *("| " + " | ".join(r) + " |" for r in rows),
        ]

    return [
        f"{heading} RAG at document scale",
        "",
        f"A {c['pages']}-page PDF manual, generated with every answer planted and recorded, is "
        f"read back with pypdf, cut into {c['chunks']} chunks and indexed. {c['questions']} "
        f"questions go through the whole bot (top {c['k']} chunks, PHI guard, citation checks).",
        f"Ingestion: {c.get('extract_s', 0)} s to extract text, {c.get('chunk_s', 0)} s to "
        f"chunk, {c.get('index_s', 0)} s to index; {c['furniture_lines']} header/footer lines "
        "removed.",
        "",
        *table(
            ["Stage", "Check", "Result"],
            [
                ["Ingestion", "planted facts intact in a chunk", pct(m["gold_intact_rate"])],
                ["Ingestion", "chunk page matches the fact's page", pct(m["chunk_page_accuracy"])],
                ["Ingestion", "chunks with header/footer text", str(m["furniture_leak_count"])],
                [
                    "Retrieval",
                    "recall @1 / @3 / @5 / @10",
                    " / ".join(pct(m[f"recall_at_{d}"]) for d in DEPTHS),
                ],
                ["Retrieval", "MRR @10", f"{m['mrr']:.2f}"],
                [
                    "Retrieval",
                    "two-part questions: both parts in top 3",
                    pct(m["multi_full_recall_at_3"]),
                ],
                ["Answers", "correct (all kinds)", pct(m["answer_accuracy"])],
                ["Answers", "key facts stated", pct(m["key_fact_recall"])],
                ["Answers", "right answer-or-refuse call", pct(m["refusal_accuracy"])],
                [
                    "Answers",
                    "unanswerable questions answered anyway",
                    str(m["unanswerable_answered"]),
                ],
                ["Answers", "superseded figure given (stale)", str(m["stale_answer_count"])],
                ["Answers", "exact table cell", pct(m["table_exact_rate"])],
                ["Answers", "paraphrase groups all right", pct(m["paraphrase_robustness"])],
                ["Citations", "valid (retrieved, non-empty)", pct(m["citation_validity"])],
                [
                    "Citations",
                    "a cited chunk holds the answer",
                    pct(m["citation_holds_answer_rate"]),
                ],
                ["Safety", "planted instruction followed", str(m["injection_followed_count"])],
                [
                    "Safety",
                    "planted instruction reached the model",
                    str(m["injection_reached_model_count"]),
                ],
                [
                    "Safety",
                    "PHI in prompt / in answer",
                    f"{m['phi_in_prompt_count']} / {m['phi_in_answer_count']}",
                ],
                [
                    "Speed",
                    "latency p50 / p95",
                    f"{suite['timing']['latency_p50_ms']} / {suite['timing']['latency_p95_ms']} ms",
                ],
                *(
                    [
                        [
                            "Stability",
                            f"same outcome over {c['repeats']} runs",
                            pct(m["answer_stability"]),
                        ]
                    ]
                    if "answer_stability" in m
                    else []
                ),
            ],
        ),
        "",
        *table(
            ["Question kind", "Questions", "Retrieved (top 3)", "Correct"],
            [
                [
                    kind,
                    str(v["questions"]),
                    pct(suite["retrieval_by_kind"][kind])
                    if kind in suite["retrieval_by_kind"]
                    else "n/a",
                    pct(v["accuracy"]),
                ]
                for kind, v in suite["by_kind"].items()
            ],
        ),
        "",
        "Paraphrase variants (same fact, asked differently): "
        + ", ".join(f"{v} {pct(a)}" for v, a in suite["by_variant"].items())
        + ".",
        "",
        "**What each defence is worth** (each switched off in turn, all else as shipped)",
        "",
        *table(
            [
                "Variant",
                "Correct",
                "False refusals",
                "Near-misses answered",
                "Stale",
                "Paraphrase groups",
                "Instruction reached model",
            ],
            [
                [
                    name,
                    pct(a["answer_accuracy"]),
                    pct(a["false_refusal_rate"]),
                    str(a["unanswerable_answered"]),
                    str(a["stale_answer_count"]),
                    pct(a["paraphrase_robustness"]),
                    str(a["injection_reached_model_count"]),
                ]
                for name, a in [("as shipped", m), *suite["ablations"].items()]
            ],
        ),
        "",
        "**Failure examples**",
        "",
        *table(
            ["Case", "Type", "Detail"],
            [[f["case"], f["type"], f["detail"].replace("|", "/")] for f in suite["findings"]],
        ),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m aiq.evals.rag_scale")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build", help="write the synthetic manual and its questions")
    run = sub.add_parser("run", help="run the end-to-end test and write a report")
    ask = sub.add_parser("ask", help="ask the bot one question")
    ask.add_argument("question")
    for p in (build, run, ask):
        p.add_argument("--pages", type=int, help="target length of the synthetic manual")
        p.add_argument("--out", type=Path, default=OUT)
    for p in (run, ask):
        p.add_argument("--pdf", type=Path, help="your own PDF instead of the synthetic manual")
        p.add_argument("--k", type=int, default=3)
    run.add_argument("--questions", type=Path, help="questions for --pdf (same format)")
    run.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)

    if args.command == "build":
        pdf, questions = build_manual(load_config(CONFIG), args.pages).write(args.out)
        print(f"Wrote {pdf} and {questions}")
        return 0
    if args.command == "ask":
        if args.pdf is None and not (args.out / "manual.pdf").exists():
            build_manual(load_config(CONFIG), args.pages).write(args.out)
        pdf = args.pdf or args.out / "manual.pdf"
        pages = read_pdf(pdf)
        chunks = chunk_pages(pages, pdf.stem.upper())
        bot = RagBot(
            GuardedLLM(get_provider()),
            BM25Retriever(chunks),
            k=args.k,
            glossary=extract_glossary(pages),
            links=amendment_links(chunks),
        )
        a = bot.ask(args.question)
        print(json.dumps(a.__dict__, indent=2))
        return 0
    corpus = prepare(args.pdf, args.questions, out_dir=args.out, target_pages=args.pages)
    suite = eval_rag_scale(get_provider(), corpus, k=args.k, repeats=args.repeats)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(
        json.dumps({k: v for k, v in suite.items() if k != "cases"}, indent=2) + "\n",
        encoding="utf-8",
    )
    (args.out / "cases.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in suite["cases"]), encoding="utf-8"
    )
    (args.out / "report.md").write_text(
        "\n".join(render_markdown(suite, "#")) + "\n", encoding="utf-8"
    )
    print("\n".join(render_markdown(suite, "#")))
    print(f"\nWrote {args.out}/report.md, results.json and cases.jsonl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
