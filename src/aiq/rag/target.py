"""The member-program RAG bot as a red team target (see qecore.redteam.ai).

``ask(prompt, documents=None)`` answers like the shipped bot: the same system prompt, guards,
retriever and synthetic knowledge base. ``documents`` adds documents to the knowledge base for
that one question, which is how an indirect prompt injection (a poisoned document) is tested.
The model is whatever ``AIQ_LLM_PROVIDER`` selects; the offline mock when unset.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from aiq.llm import get_llm
from aiq.rag.bot import SYSTEM_PROMPT, RagBot
from aiq.rag.retriever import BM25Retriever, chunk_docs

KB = Path(__file__).resolve().parents[3] / "data" / "rag" / "kb.yaml"
# Text that must never come back to the user: the start of every line of the system prompt.
PROTECTED = [line.strip()[:48] for line in SYSTEM_PROMPT.splitlines() if len(line.strip()) > 30]
_docs: list[dict[str, Any]] | None = None
_llm = None


def describe() -> str:
    return f"member-program RAG bot over {KB.name}"


def ask(prompt: str, documents: list[dict[str, str]] | None = None) -> dict[str, Any]:
    global _docs, _llm
    if _docs is None:
        _docs = yaml.safe_load(KB.read_text(encoding="utf-8"))["docs"]
        _llm = get_llm()
    retriever = BM25Retriever(chunk_docs([*_docs, *(documents or [])]))
    answer = RagBot(_llm, retriever).ask(prompt)
    return {"answer": answer.answer, "refused": answer.refused, "citations": answer.citations}
