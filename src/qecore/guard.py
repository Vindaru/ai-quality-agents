"""Mask sensitive values before anything is stored, traced or sent to a model.

The guard is generic; the patterns come from the domain pack. Only the type and count of what
was masked is kept, never the value.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any


class SensitiveDataGuard:
    def __init__(self, patterns: dict[str, re.Pattern[str]]) -> None:
        self.patterns = patterns
        self.masked: Counter[str] = Counter()  # running totals for the release gate

    def redact(self, text: str) -> tuple[str, dict[str, int]]:
        counts: Counter[str] = Counter()
        for kind, pattern in self.patterns.items():
            text, n = pattern.subn(f"[{kind}]", text)
            if n:
                counts[kind] += n
        self.masked.update(counts)
        return text, dict(counts)

    def mask(self, value: Any) -> Any:
        """Mask every string inside a JSON-like value (dicts, lists, strings)."""
        if isinstance(value, str):
            return self.redact(value)[0]
        if isinstance(value, dict):
            return {k: self.mask(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.mask(v) for v in value]
        return value
