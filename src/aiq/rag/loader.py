"""Turn the pages of a long document (a PDF) into retrievable, citable chunks.

The 12-document knowledge base is chunked by paragraph (``chunk_docs``). A long PDF needs more
care, and each step here exists because of a way extraction goes wrong:

* **Running headers and footers** ("Member Program Manual ... Page 412 of 1000") repeat on every
  page. Left in, they glue page furniture into the middle of sentences and make every chunk
  match a query about "manual" or "page". Lines that repeat at the top or bottom of
  pages, once digits are ignored, are dropped.
* **Paragraph breaks are lost** by PDF text extraction, so chunks are built from sentences, not
  paragraphs, and a sentence that runs across a page break is kept whole.
* **Sections**: a chunk never crosses a section heading, and carries the heading as its title,
  so "Transportation Benefit, North County" is indexed with every chunk of that section.
* **Tables** have no sentence ends. A run of text with no sentence end longer than the chunk
  size is split at line breaks, so a table becomes several chunks instead of one giant one.
* **Citations point to pages**: chunk ids are ``<doc id>#p<page>-<n>`` (the n-th chunk that
  starts on that page), so a reviewer can open the PDF at the cited page.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from aiq.rag.retriever import Chunk

# "4.12 Transportation Benefit: North County", "A.3 Copay Schedule: ...", "Appendix C ...". The
# word after the number must be capitalised: a wrapped body line can start "48 hours before".
HEADING = re.compile(r"^(?:\d+(?:\.\d+)*|[A-Z]\.\d+(?:\.\d+)*|Chapter \d+|Appendix [A-Z])\s+[A-Z]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"(])")


@dataclass(frozen=True)
class Line:
    text: str
    page: int


def repeated_lines(pages: list[str], edge: int = 2, min_pages: int = 3) -> set[str]:
    """Page furniture: line shapes (digits masked) in the top or bottom ``edge`` lines of pages
    and never in the middle of one, that repeat on at least ``min_pages`` pages or on two pages
    in a row. That catches a document-wide header ("Manual | Edition 7"), a chapter header that
    only repeats within a short chapter, and "Page 412 of 1000", without dropping a body
    sentence that happens to repeat. A header printed on a single page cannot be told apart from
    text, and stays."""
    at_edge: Counter[str] = Counter()
    in_body: set[str] = set()
    consecutive: set[str] = set()
    previous: set[str] = set()
    for text in pages:
        lines = [_shape(line) for line in text.splitlines() if line.strip()]
        edges = set(lines[:edge] + lines[-edge:])
        at_edge.update(edges)
        consecutive |= edges & previous
        in_body.update(lines[edge:-edge])
        previous = edges
    return {
        shape
        for shape, n in at_edge.items()
        if (n >= min_pages or shape in consecutive) and shape not in in_body
    }


def _shape(line: str) -> str:
    return re.sub(r"\d+", "#", " ".join(line.split()))


def is_heading(line: str) -> bool:
    words = line.split()
    return bool(HEADING.match(line)) and len(words) <= 14 and not line.rstrip().endswith(".")


def page_lines(pages: list[str]) -> list[Line]:
    furniture = repeated_lines(pages)
    out = []
    for number, text in enumerate(pages, start=1):
        for raw in text.splitlines():
            line = " ".join(raw.split())
            if line and _shape(line) not in furniture:
                out.append(Line(line, number))
    return out


def sections(lines: list[Line]) -> list[tuple[str, list[Line]]]:
    """Split at headings. Text before the first heading goes in a section titled ''."""
    out: list[tuple[str, list[Line]]] = [("", [])]
    for line in lines:
        if is_heading(line.text):
            out.append((line.text, []))
        else:
            out[-1][1].append(line)
    return [(title, body) for title, body in out if body]


def is_table_row(line: str) -> bool:
    return line.count(" | ") >= 2


def _units(body: list[Line], max_words: int) -> list[tuple[str, int, str]]:
    """(text, page, kind) for each sentence or table row, in order. ``kind`` is "text", or
    "header" / "row" for a table. Each row becomes its own unit ending in a full stop, so a row
    can be retrieved, cited and quoted alone (row-level table linearisation)."""
    units: list[tuple[str, int, str]] = []
    prose: list[Line] = []
    in_table = False
    for line in body:
        if is_table_row(line.text):
            units += _prose_units(prose, max_words)
            prose = []
            text = line.text if line.text.endswith(".") else line.text + "."
            units.append((text, line.page, "row" if in_table else "header"))
            in_table = True
        else:
            prose.append(line)
            in_table = False
    return units + _prose_units(prose, max_words)


def _prose_units(body: list[Line], max_words: int) -> list[tuple[str, int, str]]:
    """Sentences with the page each starts on, kept whole across line and page breaks. Text
    with no sentence end for longer than ``max_words`` is cut at line breaks instead."""
    if not body:
        return []
    text, starts, pages = "", [], []  # character offset where each line starts, and its page
    for line in body:
        starts.append(len(text))
        pages.append(line.page)
        text += line.text + " "
    text = text.rstrip()

    def page_at(offset: int) -> int:
        i = 0
        while i + 1 < len(starts) and starts[i + 1] <= offset:
            i += 1
        return pages[i]

    units = []
    begin = 0
    for match in [*_SENTENCE_END.finditer(text), None]:
        end = match.start() if match else len(text)
        piece = text[begin:end].strip()
        if piece:
            if len(piece.split()) > max_words:  # no sentence end: fall back to its lines
                inner = [i for i, s in enumerate(starts) if begin <= s < end]
                cuts = sorted({begin, *(starts[i] for i in inner), end})
                for a, b in zip(cuts, cuts[1:], strict=False):
                    if text[a:b].strip():
                        units.append((text[a:b].strip(), page_at(a), "text"))
            else:
                units.append((piece, page_at(begin), "text"))
        if match:
            begin = match.end()
    return units


def chunk_pages(
    pages: list[str], doc_id: str, *, max_words: int = 110, overlap: int = 1
) -> list[Chunk]:
    """Chunks of whole sentences, up to ``max_words`` each, never across a section heading.
    The last ``overlap`` sentences of a chunk start the next one, so a fact that needs the
    sentence before it is still retrievable in one piece. A chunk that continues a table starts
    with the table's header row instead (header propagation): a row is meaningless without its
    column names."""
    chunks: list[Chunk] = []
    per_page: Counter[int] = Counter()

    def emit(title: str, units: list[tuple[str, int, str]]) -> None:
        page = units[0][1]
        per_page[page] += 1
        text = " ".join(u for u, _, _ in units)
        chunks.append(Chunk(f"{doc_id}#p{page}-{per_page[page]}", doc_id, title, text, page))

    for title, body in sections(page_lines(pages)):
        current: list[tuple[str, int, str]] = []
        header: tuple[str, int, str] | None = None
        fresh = 0  # units in `current` that no earlier chunk holds
        for unit in _units(body, max_words):
            if unit[2] == "header":
                header = unit
            elif unit[2] == "text":
                header = None
            size = sum(len(u.split()) for u, _, _ in current)
            if fresh and size + len(unit[0].split()) > max_words:
                emit(title, current)
                if unit[2] == "row" and header:
                    current = [header]
                else:
                    current = current[-overlap:] if overlap else []
                fresh = 0
            current.append(unit)
            fresh += 1
        if fresh:
            emit(title, current)
    return chunks


_ABBREVIATION = re.compile(r"^(?P<alias>[A-Z]{2,6}) (?:means|stands for) (?:the )?(?P<full>.+?)\.$")
_ALSO_CALLED = re.compile(r"^The (?P<full>.+?) is also called (?P<aliases>.+?)\.$")


def extract_glossary(pages: list[str]) -> dict[str, str]:
    """Aliases the document defines for itself, from sections titled "Abbreviations" or
    "Glossary": "NC means North County." and "The Transportation Benefit is also called the
    ride benefit or medical transport." Returns alias -> full name; abbreviations keep their
    case (an all-caps token), other aliases are lower case."""
    out: dict[str, str] = {}
    for title, body in sections(page_lines(pages)):
        if not re.search(r"abbreviation|glossary|other names", title, re.I):
            continue
        for text, _, _ in _units(body, 1000):
            if m := _ABBREVIATION.match(text):
                out[m["alias"]] = m["full"]
            elif m := _ALSO_CALLED.match(text):
                for alias in re.split(r", | or ", m["aliases"]):
                    out[alias.removeprefix("the ").strip().casefold()] = m["full"]
    return out


def expand_query(question: str, glossary: dict[str, str]) -> str:
    """Query expansion from the document's own glossary: "max rides, NC region?" also searches
    for "North County". Abbreviations match as whole upper-case tokens, other aliases as
    case-insensitive phrases."""
    found = []
    for alias, full in glossary.items():
        if alias.isupper():
            hit = re.search(rf"\b{re.escape(alias)}\b", question)
        else:
            hit = re.search(rf"\b{re.escape(alias)}\b", question, re.I)
        if hit and full.casefold() not in question.casefold():
            found.append(full)
    return f"{question} ({'; '.join(dict.fromkeys(found))})" if found else question


_SECTION_NUMBER = re.compile(r"^(\d+(?:\.\d+)*|[A-Z]\.\d+(?:\.\d+)*)\s")
_SECTION_REF = re.compile(r"\bSection (\d+(?:\.\d+)+)\b")


def section_number(title: str) -> str:
    m = _SECTION_NUMBER.match(title)
    return m.group(1) if m else ""


def amendment_links(chunks: list[Chunk]) -> dict[str, list[Chunk]]:
    """Section number -> chunks elsewhere in the document that refer to it ("Section 4.3 is
    updated..."). A bulletin that changes a figure rarely shares the words of the question,
    so it is linked to the section it amends and travels with it into the context."""
    links: dict[str, list[Chunk]] = {}
    for chunk in chunks:
        own = section_number(chunk.title)
        for ref in dict.fromkeys(_SECTION_REF.findall(chunk.text)):
            if ref != own:
                links.setdefault(ref, []).append(chunk)
    return links
