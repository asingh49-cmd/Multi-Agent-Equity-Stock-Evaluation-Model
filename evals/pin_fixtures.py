"""Pin the cleaned filing text the evals run on, from the local raw store (``data/raw``).

The evals must score the same text every time, and EDGAR documents are re-cleaned whenever ``textclean.py`` improves,
so the cleaned text is committed as fixtures with its hash, source URL and timestamps. Run this only to add or refresh a
fixture; an existing file is never overwritten unless you pass ``--refresh``. If the text changes, the gold labels that
quote it must be re-checked (the drivers verify every gold quote against the fixture and stop if one is missing).

    uv run python evals/pin_fixtures.py                # pin what is missing
    uv run python evals/pin_fixtures.py --refresh      # rewrite from the current store
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from pathlib import Path

from equity_agents.store import RawStore

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
GZIP_ABOVE = 100_000  # characters; the 10-Ks are stored gzipped

# (name, ticker, form, accession)
PINS = [
    ("prgs_8k_q4_2026", "PRGS", "8-K", "0000876167-26-000145"),
    ("nflx_8k_q3_2026", "NFLX", "8-K", "0001065280-26-000290"),
    ("spot_6k_q3_2026", "SPOT", "6-K", "0001140361-26-040435"),
    ("skhy_6k_q3_2026", "SKHY", "6-K", "0001193125-26-434994"),
    ("nflx_10k_fy2025", "NFLX", "10-K", "0001065280-26-000034"),
    ("nflx_10k_fy2024", "NFLX", "10-K", "0001065280-25-000044"),
]


def find_key(store: RawStore, accession: str) -> str:
    folder = store.root / "filing_text"
    matches = sorted(p.name for p in folder.glob(f"{accession}_*") if p.is_dir())
    if len(matches) != 1:
        raise SystemExit(f"{accession}: expected one stored text under {folder}, found {matches}")
    return matches[0]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data-dir", default="data")
    ap.add_argument("--refresh", action="store_true", help="overwrite fixtures that already exist")
    args = ap.parse_args()
    store = RawStore(Path(args.data_dir) / "raw")
    manifest_path = FIXTURES / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for name, ticker, form, accession in PINS:
        if name in manifest and not args.refresh:
            print(f"keep   {name}")
            continue
        key = find_key(store, accession)
        rec = store.get("filing_text", key)
        text = rec.read_text()
        big = len(text) > GZIP_ABOVE
        fname = f"{name}.txt.gz" if big else f"{name}.txt"
        data = text.encode("utf-8")
        (FIXTURES / fname).write_bytes(gzip.compress(data, mtime=0) if big else data)
        manifest[name] = {
            "ticker": ticker,
            "form": form,
            "accession": accession,
            "file": fname,
            "url": rec.url,
            "published_at": rec.published_at.isoformat(),
            "retrieved_at": rec.retrieved_at.isoformat(),
            "chars": len(text),
            "text_sha256": hashlib.sha256(data).hexdigest(),
        }
        print(f"pinned {name}: {len(text):,} chars -> {fname}")
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
