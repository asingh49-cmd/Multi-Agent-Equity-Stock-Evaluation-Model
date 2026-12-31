"""The committed file behind the dashboard's fundamentals panel: ``data/fundamentals/latest.json``.

For each name in the forward log, the five measures of ``fundamentals.py`` as of one date, each with the quarter it
describes, the day its last input became public, and the SEC accession numbers it came from. The dashboard reads this
file and nothing else; it never fetches and never computes.

This is context shown beside a name. It is not part of the street-beat model, it is not in the forward log, and nothing
here says the measures predict anything. A name without saved SEC facts, or whose facts cannot give a measure, is left
out or shown as ``None``; no number is ever filled in.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path

from equity_agents import fundamentals as fnd

DIR = "fundamentals"
FILE = "latest.json"
VERSION = 1
SOURCE = "SEC XBRL company facts (us-gaap, 10-K and 10-Q), as first filed"


class FundamentalsFileError(RuntimeError):
    pass


def _entry(m: fnd.Measure | None) -> dict | None:
    if m is None:
        return None
    accessions = list(dict.fromkeys(a for i in m.inputs for a in i.accessions if a))
    return {
        "value": m.value,
        "quarter_end": m.period_end.isoformat(),
        "available_at": m.available_at.isoformat(),
        "accessions": accessions,
    }


def build_document(facts_by_ticker: Mapping[str, dict], as_of: date, now: datetime) -> dict:
    """Every name's measures as of ``as_of`` (first-filed rule, public by that day). Pure, so it is testable."""
    names = {}
    for ticker in sorted(facts_by_ticker):
        measures = fnd.compute(facts_by_ticker[ticker], as_of)
        names[ticker] = {k: _entry(measures[k]) for k in fnd.MEASURES}
    return {
        "version": VERSION,
        "built_at": now.isoformat(),
        "as_of": as_of.isoformat(),
        "source": SOURCE,
        "names": names,
    }


def save(doc: dict, directory: Path | str) -> Path:
    d = Path(directory) / DIR
    d.mkdir(parents=True, exist_ok=True)
    path = d / FILE
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    return path


def load(path: Path | str) -> dict | None:
    """The committed file, or None if it is missing or not the expected shape (the panel then shows nothing)."""
    p = Path(path)
    if not p.is_file():
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        if doc.get("version") != VERSION:
            return None
        date.fromisoformat(doc["as_of"])
        for entries in doc["names"].values():
            for key, e in entries.items():
                if key not in fnd.MEASURES:
                    return None
                if e is not None:
                    float(e["value"])
                    date.fromisoformat(e["quarter_end"])
                    date.fromisoformat(e["available_at"])
                    if not isinstance(e["accessions"], list):
                        return None
        return doc
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
