"""Domain packs: everything that changes by industry, kept out of the core.

A pack is a folder with a ``pack.yaml``. It can ``extend`` another pack; the child's sensitive
patterns are applied before the parent's, its gates are merged over the parent's (and may only be
as strict or stricter), and compliance maps are merged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PACKS_DIR = Path(__file__).parent


@dataclass(frozen=True)
class Gate:
    metric: str
    max: float
    blocks: bool


@dataclass
class Pack:
    name: str
    description: str
    sensitive_patterns: dict[str, re.Pattern[str]] = field(default_factory=dict)
    release_gates: dict[str, Gate] = field(default_factory=dict)
    compliance: dict[str, dict[str, str]] = field(default_factory=dict)
    risk_weights: dict[str, float] = field(default_factory=dict)  # see qecore.agents.risk
    lineage: list[str] = field(default_factory=list)  # this pack, then the packs it extends


def available_packs() -> list[str]:
    return sorted(p.parent.name for p in PACKS_DIR.glob("*/pack.yaml"))


def load_pack(name: str, _seen: tuple[str, ...] = ()) -> Pack:
    if name in _seen:
        raise ValueError(f"pack inheritance loop: {' -> '.join((*_seen, name))}")
    path = PACKS_DIR / name / "pack.yaml"
    if not path.is_file():
        raise ValueError(f"unknown pack {name!r}; available: {', '.join(available_packs())}")
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    parent = load_pack(raw["extends"], (*_seen, name)) if raw.get("extends") else None

    patterns = {k: re.compile(v) for k, v in (raw.get("sensitive_patterns") or {}).items()}
    gates = {
        k: Gate(k, float(v["max"]), bool(v.get("blocks", True)))
        for k, v in (raw.get("release_gates") or {}).items()
    }
    compliance = dict(raw.get("compliance") or {})
    weights = {k: float(v) for k, v in (raw.get("risk_weights") or {}).items()}
    if parent:
        for key, gate in parent.release_gates.items():
            if key in gates and (
                gates[key].max > gate.max or (gate.blocks and not gates[key].blocks)
            ):
                raise ValueError(f"pack {name!r} loosens inherited gate {key!r}")
            gates.setdefault(key, gate)
        patterns = {
            **patterns,
            **{k: v for k, v in parent.sensitive_patterns.items() if k not in patterns},
        }
        compliance = {**parent.compliance, **compliance}
        weights = {**parent.risk_weights, **weights}
    return Pack(
        name=raw.get("name", name),
        description=raw.get("description", ""),
        sensitive_patterns=patterns,
        release_gates=gates,
        compliance=compliance,
        risk_weights=weights,
        lineage=[name, *(parent.lineage if parent else [])],
    )
