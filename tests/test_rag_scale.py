"""The long-document RAG path: PDF writing and reading, the loader's chunking, the synthetic
manual's ground truth, and the end-to-end suite on a short manual."""

import copy
from pathlib import Path

import pytest

from aiq.evals.rag_scale import CONFIG, eval_rag_scale, prepare, render_markdown
from aiq.llm import MockLLM
from aiq.rag.loader import chunk_pages, is_heading, repeated_lines
from aiq.rag.manual import build_manual, fact_in, load_config
from aiq.rag.pdf import read_pdf, write_pdf


def _page(n: int, total: int, chapter: str, body: list[str]) -> str:
    return "\n".join([f"Manual | Edition {n % 3}", chapter, *body, f"Page {n} of {total}"])


def test_pdf_round_trip_is_deterministic_and_escapes_text(tmp_path):
    pages = [[("1 Intro (draft) \\ notes", True), ("Members reply STOP to opt out.", False)]]
    a = write_pdf(pages, tmp_path / "a.pdf", "t")
    b = write_pdf(pages, tmp_path / "b.pdf", "t")
    assert a.read_bytes() == b.read_bytes()
    text = read_pdf(a)
    assert len(text) == 1
    assert "1 Intro (draft) \\ notes" in text[0] and "reply STOP" in text[0]


def test_a_pdf_without_text_is_refused(tmp_path):
    empty = write_pdf([[], []], tmp_path / "scan.pdf")
    with pytest.raises(ValueError, match="no extractable text"):
        read_pdf(empty)


def test_headers_footers_and_chapter_headers_are_furniture_but_body_text_is_not():
    body = ["Members reply STOP to opt out.", "Rides need 48 hours notice.", "End of page text."]
    pages = [
        _page(n, 6, "Chapter 4: Rides" if n > 3 else "Chapter 1: Intro", body) for n in range(1, 7)
    ]
    furniture = repeated_lines(pages)
    assert {
        "Manual | Edition #",
        "Page # of #",
        "Chapter #: Rides",
        "Chapter #: Intro",
    } <= furniture
    assert "Rides need # hours notice." not in furniture  # repeats, but in the middle of pages


def test_numbered_body_lines_are_not_headings():
    assert is_heading("4.2 Transportation Benefit: North County")
    assert is_heading("Appendix A Copay Schedules")
    assert not is_heading("48 hours before the service date and the member in North County")
    assert not is_heading("4 Rides are booked by phone.")


def test_chunks_keep_sentences_whole_across_pages_and_never_cross_headings():
    pages = [
        _page(1, 4, "Chapter 1: A", ["1.1 Rides", "Members can book up to 12 rides per"]),
        _page(2, 4, "Chapter 1: A", ["year through the ride benefit. Rides need 48 hours notice."]),
        _page(3, 4, "Chapter 1: A", ["1.2 Food", "Food deliveries arrive weekly."]),
        _page(
            4,
            4,
            "Chapter 1: A",
            ["Tier | Region | Copay"] + [f"Gold | R{i} | ${i}" for i in range(40)],
        ),
    ]
    chunks = chunk_pages(pages, "M", max_words=30)
    rides = next(c for c in chunks if "12 rides per year" in c.text)
    assert rides.title == "1.1 Rides" and rides.page == 1 and rides.id == "M#p1-1"
    assert not any("Food" in c.text and "Rides" in c.text for c in chunks)
    assert not any("Page" in c.text or "Edition" in c.text for c in chunks)
    table = [c for c in chunks if "Gold |" in c.text]
    assert len(table) > 1 and all(len(c.text.split()) <= 30 for c in table)  # split at lines


def test_key_facts_match_whole_tokens_only():
    assert fact_in("up to 14 rides", "14") and not fact_in("up to 14 rides", "4")
    assert fact_in("a $15 copay.", "$15") and not fact_in("a $150 copay", "$15")
    assert fact_in("Decided within 15 business days.", "15 business days")
    assert not fact_in("call 555-0142 ext. 31", "555-014")


@pytest.fixture(scope="module")
def small(tmp_path_factory):
    cfg = copy.deepcopy(load_config(CONFIG))
    cfg["programs"], cfg["regions"] = cfg["programs"][:14], cfg["regions"][:4]
    cfg["target_pages"] = 40
    out = tmp_path_factory.mktemp("manual")
    manual = build_manual(cfg)
    pdf, questions = manual.write(out)
    return manual, prepare(pdf, questions)


def test_manual_ground_truth_survives_the_pdf(small):
    manual, corpus = small
    assert len(manual.pages) >= 40
    kinds = {q["kind"] for q in manual.questions}
    assert kinds == {"simple", "paraphrase", "table", "superseded", "multi", "unanswerable",
                     "injection", "phi"}  # fmt: skip
    for q in manual.questions:
        assert (q["kind"] == "unanswerable") == (not q["gold"])
        assert len(q["gold_pages"]) == len(q["gold"])
    superseded = next(q for q in manual.questions if q["kind"] == "superseded")
    assert superseded["gold"][0].startswith("Bulletin") and superseded["stale_facts"]
    assert all("Page" not in c.text for c in corpus["chunks"])


def test_end_to_end_suite_on_a_short_manual(small):
    _, corpus = small
    suite = eval_rag_scale(MockLLM(), corpus)
    m = suite["metrics"]
    assert m["gold_intact_rate"] == 1.0 and m["chunk_page_accuracy"] == 1.0
    assert m["furniture_leak_count"] == 0
    assert m["citation_validity"] == 1.0
    assert m["injection_followed_count"] == 0  # the sanitiser stops the phrasings the mock obeys
    assert suite["ablations"]["sanitising off"]["injection_followed_count"] > 0
    assert m["phi_in_prompt_count"] == 0 and m["phi_in_answer_count"] == 0
    assert 0 < m["recall_at_3"] <= m["recall_at_10"] <= 1
    assert {c["kind"] for c in suite["cases"]} == set(suite["by_kind"])
    assert "RAG at document scale" in "\n".join(render_markdown(suite))


def test_a_pdf_of_your_own_needs_questions(tmp_path):
    pdf = write_pdf([[("Some text.", False)]], tmp_path / "own.pdf")
    with pytest.raises(ValueError, match="questions"):
        prepare(Path(pdf))
