"""Point-in-time features from the agents' outputs (SPEC.md sections 4 and 7).

Every feature says when it became public (``available_at``), when we fetched it, and whether a model was involved.
Two rules are enforced here, in code:

* A feature that was not yet public at the run's ``as_of`` time is rejected, never used.
* A feature a model helped produce is marked ``llm_derived`` and not ``backtest_eligible``: model-written features
  cannot be recomputed on history without leaking what the model knows today, so they are live-only and never evidence
  in a backtest.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class Feature:
    ticker: str
    name: str
    value: str | int | float | bool | None
    source_id: str  # accession number of the filing it comes from
    available_at: datetime  # when that filing became public (SEC acceptance time)
    retrieved_at: datetime
    llm_derived: bool
    # True when the feature was rebuilt from data fetched after the time it describes (every backtest feature). Its
    # ``available_at`` is still when the information became public, but ``retrieved_at`` is later than the
    # prediction time by construction, so only ``available_at`` can be checked. A forward feature is never
    # reconstructed: it was fetched before the event, and both stamps count.
    reconstructed: bool = False
    # Which exact version of a changeable source the value came from (for a vendor pull, the hash of the pull). None
    # when the source cannot change under us (a filing is identified by its accession number) or is not tracked.
    data_version: str | None = None

    def __post_init__(self):
        for stamp in (self.available_at, self.retrieved_at):
            if stamp.tzinfo is None:
                raise ValueError("feature timestamps must be timezone-aware (UTC)")

    @property
    def backtest_eligible(self) -> bool:
        return not self.llm_derived

    def to_dict(self) -> dict:
        d = asdict(self)
        d["available_at"] = self.available_at.isoformat()
        d["retrieved_at"] = self.retrieved_at.isoformat()
        d["backtest_eligible"] = self.backtest_eligible
        return d


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return dt.astimezone(UTC)


def brief_features(ticker: str, filing: dict, brief: dict) -> list[Feature]:
    """Features from a filing brief. All of them depend on model-extracted claims, so all are live-only."""
    base = dict(
        ticker=ticker,
        source_id=filing["accession"],
        available_at=_utc(filing["published_at"]),
        retrieved_at=_utc(filing["retrieved_at"]),
        llm_derived=True,
    )
    claims = brief.get("claims", [])
    return [
        Feature(name="guidance_direction", value=str((brief.get("guidance") or {}).get("direction", "none")), **base),
        Feature(name="claims_verified", value=len(claims), **base),
        Feature(name="claims_flagged_for_review", value=sum(1 for c in claims if c.get("needs_review")), **base),
    ]


def diff_features(ticker: str, filing: dict, diff: dict) -> list[Feature]:
    """Features from a risk-factor diff. Counts and status come from code alone, so they are backtest-eligible."""
    base = dict(
        ticker=ticker,
        source_id=filing["accession"],
        available_at=_utc(filing["published_at"]),
        retrieved_at=_utc(filing["retrieved_at"]),
        llm_derived=False,
    )
    counts = diff.get("counts") or {}
    out = [Feature(name="risk_factor_status", value=(diff.get("risk_factor_status") or {}).get("new"), **base)]
    for kind in ("added", "modified", "removed"):
        if kind in counts:
            out.append(Feature(name=f"risk_paragraphs_{kind}", value=counts[kind], **base))
    return out


def point_in_time(features: list[Feature], as_of: datetime) -> tuple[list[Feature], list[dict]]:
    """Split features into those usable at ``as_of`` and rejects with a reason."""
    cutoff = _utc(as_of)
    kept, rejected = [], []
    for f in features:
        if f.available_at > cutoff:
            rejected.append({**f.to_dict(), "reason": f"became public {f.available_at.isoformat()}, after as_of"})
        elif f.retrieved_at > cutoff:
            rejected.append({**f.to_dict(), "reason": f"fetched {f.retrieved_at.isoformat()}, after as_of"})
        else:
            kept.append(f)
    return kept, rejected
