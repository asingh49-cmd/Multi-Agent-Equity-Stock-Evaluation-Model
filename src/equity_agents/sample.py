"""The larger-universe sample, drawn by rule (pre-registered in docs/eval_log.md, 2026-12-23, "late night").

Four steps, all mechanical, none of them looking at a price, a filing or a result:

1. Fetch the S&P 500 constituent list with GICS sectors, once. Parse it; keep the raw page's SHA-256.
2. Remove Financials and Real Estate, companies already studied, and names with no CIK in the SEC ticker file; keep a
   company once even if it has two share classes (the alphabetically first ticker).
3. Sort what is left alphabetically and shuffle it with ``random.Random(SEED)``.
4. The build walks that order (a later step) and keeps the first ``TARGET_NAMES`` that pass its data checks.

The saved files are the audit trail: the parsed list, a manifest with hashes, and the removal list with a reason for
every name. ``draw`` refuses to overwrite an existing order, because the order is part of the pre-registration.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

SOURCE_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
# Generic on purpose: no personal detail leaves the machine.
CLIENT_NAME = "equity-agents-research/0.1 (research prototype)"
SEED = 20261223
TARGET_NAMES = 100
MIN_SUE_ROWS = 12  # the build's pass rule (step 4)

EXCLUDED_SECTORS = frozenset({"Financials", "Real Estate"})
SECTOR_ETF = {
    "Information Technology": "XLK",
    "Communication Services": "XLC",
    "Health Care": "XLV",
    "Consumer Discretionary": "XLY",
    "Consumer Staples": "XLP",
    "Energy": "XLE",
    "Industrials": "XLI",
    "Materials": "XLB",
    "Utilities": "XLU",
}

# The dataset the replication is run on (frozen 2026-12-23, docs/eval_log.md). A different file is refused.
FROZEN_DATASET_SHA256 = "ce2121a83c262f39443bb49a60c2aeacf84a8218df0b8cbe01d0ed998132aa3b"
SAMPLE_DIR = "sample"  # under data/datasets: the larger-universe dataset, kept apart from the original nine
CONSTITUENTS_FILE = "sp500_constituents.csv"
MANIFEST_FILE = "sp500_manifest.json"
ORDER_FILE = "sample_order.json"
CSV_FIELDS = ("ticker", "company", "sector", "sub_industry")


class SampleError(RuntimeError):
    pass


@dataclass(frozen=True)
class Constituent:
    ticker: str
    company: str
    sector: str
    sub_industry: str


def normalise_ticker(raw: str) -> str:
    """Wikipedia writes BRK.B; the SEC file and Yahoo write BRK-B."""
    return raw.strip().upper().replace(".", "-")


# --- parsing --------------------------------------------------------------------------------------------------


class _TableParser(HTMLParser):
    """Rows of the table whose id is ``constituents``, as lists of cell text."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._in_table = False
        self._depth = 0
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:
        a = dict(attrs)
        if tag == "table":
            if self._in_table:
                self._depth += 1
            elif a.get("id") == "constituents":
                self._in_table, self._depth = True, 1
        elif self._in_table and tag == "tr":
            self._row = []
        elif self._in_table and tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if not self._in_table:
            return
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None
        elif tag == "table":
            self._depth -= 1
            if self._depth == 0:
                self._in_table = False

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def parse_constituents(html: str) -> list[Constituent]:
    p = _TableParser()
    p.feed(html)
    if not p.rows:
        raise SampleError("no table with id 'constituents' on the page: the page layout may have changed")
    header = [h.lower() for h in p.rows[0]]

    def col(*names: str) -> int:
        for n in names:
            for i, h in enumerate(header):
                if h.startswith(n):
                    return i
        raise SampleError(f"the constituents table has no {names[0]!r} column (columns: {', '.join(header)})")

    i_sym, i_name, i_sec, i_sub = col("symbol"), col("security"), col("gics sector"), col("gics sub")
    out: list[Constituent] = []
    seen: set[str] = set()
    for r in p.rows[1:]:
        if len(r) <= max(i_sym, i_name, i_sec, i_sub):
            continue
        t = normalise_ticker(r[i_sym])
        if not t or t in seen:
            continue
        seen.add(t)
        out.append(Constituent(t, r[i_name], r[i_sec], r[i_sub]))
    if len(out) < 400:  # the index has about 500 names; far fewer means the parse, not the market, changed
        raise SampleError(f"parsed only {len(out)} constituents; expected about 500, so the page must have changed")
    return out


# --- fetching and saving ----------------------------------------------------------------------------------------


Getter = Callable[[str], bytes]


def http_get(url: str) -> bytes:
    import httpx

    r = httpx.get(url, headers={"User-Agent": CLIENT_NAME}, timeout=30.0, follow_redirects=True)
    if r.status_code != 200:
        raise SampleError(f"{url} returned HTTP {r.status_code}; stopping instead of substituting another list")
    return r.content


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def constituents_csv(items: Iterable[Constituent]) -> bytes:
    import io

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_FIELDS)
    for c in sorted(items, key=lambda c: c.ticker):
        w.writerow([c.ticker, c.company, c.sector, c.sub_industry])
    return buf.getvalue().encode("utf-8")


def fetch_and_save(directory: Path | str, get: Getter = http_get, now: datetime | None = None) -> dict:
    """One fetch. Refuses to run again if the list is already saved: the list is part of the pre-registration."""
    d = Path(directory)
    if (d / CONSTITUENTS_FILE).exists():
        raise SampleError(f"{d / CONSTITUENTS_FILE} already exists; the list is fetched once and not refreshed")
    raw = get(SOURCE_URL)
    items = parse_constituents(raw.decode("utf-8", errors="replace"))
    csv_bytes = constituents_csv(items)
    d.mkdir(parents=True, exist_ok=True)
    (d / CONSTITUENTS_FILE).write_bytes(csv_bytes)
    (d / "raw").mkdir(exist_ok=True)  # kept locally for audit; not committed
    (d / "raw" / "sp500_page.html").write_bytes(raw)
    manifest = {
        "url": SOURCE_URL,
        "retrieved_at": (now or datetime.now(UTC)).isoformat(),
        "raw_page_sha256": sha256(raw),
        "csv_sha256": sha256(csv_bytes),
        "constituents": len(items),
        "client_name": CLIENT_NAME,
    }
    (d / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def load_constituents(directory: Path | str) -> list[Constituent]:
    path = Path(directory) / CONSTITUENTS_FILE
    if not path.is_file():
        raise SampleError(f"{path} is missing; fetch the list first")
    with path.open(encoding="utf-8", newline="") as fh:
        return [Constituent(r["ticker"], r["company"], r["sector"], r["sub_industry"]) for r in csv.DictReader(fh)]


# --- the draw -------------------------------------------------------------------------------------------------


def draw(
    constituents: Iterable[Constituent],
    ciks: Mapping[str, int],
    studied: Iterable[str],
    *,
    seed: int = SEED,
) -> dict:
    """Apply the removal rules in the pre-registered order and shuffle what is left. Pure: no I/O, no clock."""
    cons = sorted(constituents, key=lambda c: c.ticker)
    studied_ciks = {ciks[t.upper()] for t in studied if t.upper() in ciks}
    studied_set = {t.upper() for t in studied}
    removed: list[dict] = []
    left: list[Constituent] = []
    for c in cons:
        if c.sector in EXCLUDED_SECTORS:
            removed.append({"ticker": c.ticker, "reason": f"sector: {c.sector}"})
        elif c.sector not in SECTOR_ETF:
            removed.append({"ticker": c.ticker, "reason": f"no sector ETF mapped for {c.sector!r}"})
        elif c.ticker in studied_set or ciks.get(c.ticker) in studied_ciks:
            removed.append({"ticker": c.ticker, "reason": "already studied (or another class of a studied company)"})
        elif c.ticker not in ciks:
            removed.append({"ticker": c.ticker, "reason": "no CIK in the SEC ticker file"})
        else:
            left.append(c)
    kept: list[Constituent] = []
    first_for_cik: dict[int, str] = {}
    for c in left:  # already alphabetical
        cik = ciks[c.ticker]
        if cik in first_for_cik:
            same = first_for_cik[cik]
            removed.append({"ticker": c.ticker, "reason": f"same company as {same} (another share class)"})
        else:
            first_for_cik[cik] = c.ticker
            kept.append(c)
    order = [c.ticker for c in kept]
    random.Random(seed).shuffle(order)
    by_ticker = {c.ticker: c for c in kept}
    return {
        "seed": seed,
        "python": sys.version.split()[0],
        "target_names": TARGET_NAMES,
        "min_sue_rows": MIN_SUE_ROWS,
        "eligible": len(kept),
        "removed": removed,
        "order": [
            {
                "ticker": t,
                "company": by_ticker[t].company,
                "sector": by_ticker[t].sector,
                "etf": SECTOR_ETF[by_ticker[t].sector],
                "cik": ciks[t],
            }
            for t in order
        ],
    }


def save_order(directory: Path | str, result: dict) -> Path:
    path = Path(directory) / ORDER_FILE
    if path.exists():
        raise SampleError(f"{path} already exists; the draw is fixed by the pre-registration and is not redone")
    path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def load_order(directory: Path | str) -> dict:
    path = Path(directory) / ORDER_FILE
    if not path.is_file():
        raise SampleError(f"{path} is missing; run the draw first")
    return json.loads(path.read_text(encoding="utf-8"))


def load_studied(directory: Path | str) -> list[str]:
    """The nine companies of the original dataset, from the committed file (a CI runner has no local dataset)."""
    path = Path(directory) / "studied_names.json"
    if not path.is_file():
        raise SampleError(f"{path} is missing")
    return sorted(json.loads(path.read_text(encoding="utf-8"))["tickers"])


def sample_etfs(directory: Path | str) -> dict[str, str]:
    """Ticker to sector ETF for every name in the committed order (used by the build in a later step)."""
    return {e["ticker"]: e["etf"] for e in load_order(directory)["order"]}


def summary(result: dict) -> list[str]:
    reasons: dict[str, int] = {}
    for r in result["removed"]:
        key = r["reason"].split(":")[0] if r["reason"].startswith("sector") else r["reason"].split(" (")[0]
        reasons[key] = reasons.get(key, 0) + 1
    sectors: dict[str, int] = {}
    for e in result["order"]:
        sectors[e["sector"]] = sectors.get(e["sector"], 0) + 1
    lines = [
        f"eligible after the removal rules: {result['eligible']}; shuffled with seed {result['seed']}",
        "removed: " + "; ".join(f"{n} {k}" for k, n in sorted(reasons.items())),
        "eligible by sector: " + ", ".join(f"{k} {v}" for k, v in sorted(sectors.items())),
        f"the build keeps the first {result['target_names']} names in this order that pass its data checks",
    ]
    return lines
