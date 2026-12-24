"""The freeze step of the larger-universe replication (pre-registered in docs/eval_log.md, 2026-12-23, "late night").

Run after the dataset is built and before any model touches it. It reports where rows were lost, picks the 15 rows to
check by hand against the filings, lists every reaction above 40%, and runs the leakage canary:

* **Guard check.** For every row, a planted signal equal to the row's own outcome and stamped one second after the
  release must be rejected by ``splits.features_for``. Any miss stops the work.
* **Teeth check.** With the guard bypassed, a model fed that planted signal must score near-perfectly in the same
  walk-forward folds. If it did not, the canary would prove nothing about the guard.

Nothing here fits a real model or looks at a real signal.
"""

from __future__ import annotations

import hashlib
import random
from collections import Counter
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

from equity_agents.dataset import SUE, Row
from equity_agents.features import Feature
from equity_agents.model import SoftmaxModel
from equity_agents.splits import MIN_TRAIN_ROWS, features_for, quarter_of, walk_forward

BIG_MOVE = 0.40
AUDIT_ROWS = 15
AUDIT_SEED = 20261223
CANARY_MIN_ACCURACY = 0.95  # "near-perfect": a planted copy of the label must be learned almost exactly
_CODE = {"up": 1.0, "flat": 0.0, "down": -1.0}


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _planted(row: Row) -> Feature:
    """A signal that is the row's own SUE class, stamped one second after the release: a deliberate leak."""
    at = row.release_published_at + timedelta(seconds=1)
    return Feature(
        ticker=row.ticker,
        name="canary_sue",
        value=_CODE[row.sue_label],
        source_id="canary",
        available_at=at,
        retrieved_at=at,
        llm_derived=False,
        reconstructed=True,
    )


def canary_guard(rows: Sequence[Row]) -> dict:
    planted = [r for r in rows if r.sue_usable]
    kept = sum(1 for r in planted if features_for(r, [_planted(r)])[0])
    return {"rows": len(planted), "accepted_by_guard": kept}


def canary_teeth(rows: Sequence[Row], min_train: int = MIN_TRAIN_ROWS) -> dict:
    """Walk-forward accuracy of a softmax model fed only the planted signal, guard bypassed."""
    hits = n = 0
    for fold in walk_forward(rows, SUE, min_train=min_train):
        train = [r for r in fold.train if r.sue_usable]
        x = [{"canary_sue": _CODE[r.sue_label]} for r in train]
        model = SoftmaxModel.fit(x, [r.sue_label for r in train], ("canary_sue",))
        test = [r for r in fold.test if r.sue_usable]
        preds = model.predict_class([{"canary_sue": _CODE[r.sue_label]} for r in test])
        hits += sum(p == r.sue_label for p, r in zip(preds, test, strict=True))
        n += len(test)
    return {"scored": n, "accuracy": (hits / n if n else None)}


def audit_rows(rows: Sequence[Row], k: int = AUDIT_ROWS, seed: int = AUDIT_SEED) -> list[Row]:
    """The rows to check by hand: a seeded draw from the SUE-usable rows, in a fixed order."""
    pool = sorted((r for r in rows if r.sue_usable), key=lambda r: (r.ticker, r.release_accession))
    return random.Random(seed).sample(pool, min(k, len(pool)))


def freeze_report(rows: Sequence[Row], sectors: dict[str, str], excluded: Sequence[dict]) -> dict:
    flags: Counter[str] = Counter()
    for r in rows:
        flags.update(r.flags)
    by_sector: Counter[str] = Counter(sectors.get(r.ticker, "unknown") for r in rows)
    by_quarter: Counter[str] = Counter(quarter_of(r.release_published_at) for r in rows)
    big = [
        {"ticker": r.ticker, "release": r.release_published_at.date().isoformat(), "excess_return": r.excess_return}
        for r in rows
        if r.return_usable and r.excess_return is not None and abs(r.excess_return) > BIG_MOVE
    ]
    return {
        "rows": len(rows),
        "names": len({r.ticker for r in rows}),
        "sue_usable": sum(r.sue_usable for r in rows),
        "return_usable": sum(r.return_usable for r in rows),
        "by_flag": dict(flags.most_common()),
        "by_sector": dict(by_sector.most_common()),
        "by_quarter": dict(sorted(by_quarter.items())),
        "skipped_names": list(excluded),
        "moves_over_40_percent": big,
        "canary_guard": canary_guard(rows),
        "canary_teeth": canary_teeth(rows),
    }


def canary_passed(rep: dict) -> bool:
    g, t = rep["canary_guard"], rep["canary_teeth"]
    return g["accepted_by_guard"] == 0 and t["accuracy"] is not None and t["accuracy"] >= CANARY_MIN_ACCURACY


def format_freeze(rep: dict) -> list[str]:
    g, t = rep["canary_guard"], rep["canary_teeth"]
    acc = "n/a" if t["accuracy"] is None else f"{t['accuracy']:.1%}"
    lines = [
        f"rows {rep['rows']} from {rep['names']} names; SUE-usable {rep['sue_usable']}, "
        f"return-usable {rep['return_usable']}",
        "rows by flag: " + (", ".join(f"{k} {v}" for k, v in rep["by_flag"].items()) or "none"),
        "rows by sector: " + ", ".join(f"{k} {v}" for k, v in rep["by_sector"].items()),
        f"quarters covered: {len(rep['by_quarter'])} ({min(rep['by_quarter'], default='-')} to "
        f"{max(rep['by_quarter'], default='-')}); "
        f"fewest rows in a quarter {min(rep['by_quarter'].values(), default=0)}",
        f"names skipped: {len(rep['skipped_names'])}",
        f"reactions above {BIG_MOVE:.0%}: {len(rep['moves_over_40_percent'])}",
        f"canary, guard: the guard accepted {g['accepted_by_guard']} of {g['rows']} planted leaks (must be 0)",
        f"canary, teeth: a model fed the planted leak scored {acc} over {t['scored']} rows (must be at least "
        f"{CANARY_MIN_ACCURACY:.0%})",
        "canary: " + ("PASSED" if canary_passed(rep) else "FAILED: stop and fix before any model runs"),
    ]
    return lines
