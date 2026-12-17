"""The one result format every check returns."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

Layer = Literal["integrity", "provenance", "ring", "bank"]


@dataclass(frozen=True)
class Finding:
    check_id: str  # e.g. "integrity.running_balance"
    layer: Layer
    severity: float  # 0.0 informational to 1.0 strong evidence
    message: str  # plain English, written for a credit officer
    page: int | None = None  # 0-based page index
    bbox: tuple[float, float, float, float] | None = None  # PDF points (x0, y0, x1, y1)
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
