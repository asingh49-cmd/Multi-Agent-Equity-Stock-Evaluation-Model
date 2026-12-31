"""The point-in-time check SPEC.md section 13.2 asks for before the fundamentals measures are used for anything.

    python evals/fundamentals_pit_check.py [--data-dir data] [--show META,WSM]

Reads the SEC company facts already saved under ``data/raw/edgar_companyfacts/`` (no request is made) and reports,
for the saved names:

1. coverage: for several as-of dates, how many names have each of the five measures;
2. the guard: every input of every measure was filed on or before its as-of date (a violation stops the script);
3. restatements: how often a later filing changed a figure that the first filing gave, per input. This is what the
   first-filed rule protects against: using the latest value would let a restatement leak backward;
4. first-filed or latest-public-by-as-of: how often the five measures differ between the two point-in-time rules;
5. for the names in ``--show``, every input of every measure with its filing date and accession number, so the figures
   can be checked by hand against the filings.

What it does not show: that the measures predict anything. It checks the data handling only.
"""

from __future__ import annotations

import argparse
import gzip
import json
import statistics
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from equity_agents import fundamentals as fd  # noqa: E402

AS_OFS = (date(2024, 6, 30), date(2025, 6, 30), date(2026, 6, 30), date(2026, 12, 30))
INPUTS = {
    "revenue": fd.REVENUE,
    "net income": fd.NET_INCOME,
    "operating cash flow": fd.OPERATING_CASH_FLOW,
    "operating income": fd.OPERATING_INCOME,
    "gross profit": fd.GROSS_PROFIT,
    "cost of revenue": fd.COST_OF_REVENUE,
    "total assets": fd.ASSETS,
    "current assets": fd.CURRENT_ASSETS,
    "current liabilities": fd.CURRENT_LIABILITIES,
}


def load_facts(data_dir: Path) -> dict[str, dict]:
    """The latest saved company-facts file per ticker."""
    out = {}
    for d in sorted((data_dir / "raw" / "edgar_companyfacts").iterdir()):
        bins = sorted(d.glob("*.bin"))
        if bins:
            out[d.name] = json.loads(gzip.decompress(bins[-1].read_bytes()))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--show", default="", help="comma-separated tickers whose inputs are listed in full")
    args = ap.parse_args(argv)
    facts = load_facts(args.data_dir)
    print(f"{len(facts)} names with saved company facts\n")

    print("1. coverage (names with each measure, at each as-of date)")
    print(f"   {'as of':<12}" + "".join(f"{m[:22]:>24}" for m in fd.MEASURES))
    for as_of in AS_OFS:
        counts = dict.fromkeys(fd.MEASURES, 0)
        for t, f in facts.items():
            for name, m in fd.compute(f, as_of).items():
                if m is not None:
                    counts[name] += 1
                    # 2. the guard: no input filed after as_of
                    late = [i for i in m.inputs if i.filed > as_of]
                    if late or m.available_at > as_of:
                        print(f"GUARD VIOLATION {t} {name} as of {as_of}: {late}")
                        return 1
        print(f"   {as_of.isoformat():<12}" + "".join(f"{counts[m]:>24}" for m in fd.MEASURES))
    print(
        "\n2. guard: every input of every measure was filed on or before its as-of date (checked above, no violation)\n"
    )

    print("3. restatements: periods where a later filing changed the first-filed value (as of 2026-12-30)")
    print(
        f"   {'input':<22}{'periods':>10}{'changed':>10}{'share':>9}{'median change':>16}{'largest':>10}{'over 1%':>9}"
    )
    for label, tags in INPUTS.items():
        periods = changed = 0
        rel: list[float] = []
        for f in facts.values():
            r = fd.restatements(f, tags, AS_OFS[-1])
            periods += r["periods"]
            changed += r["changed"]
            rel += r["relative_changes"]
        med = f"{100 * statistics.median(rel):.2f}%" if rel else "-"
        big = f"{100 * rel[int(0.9 * (len(rel) - 1))]:.1f}%" if rel else "-"
        over = sum(1 for x in rel if x > 0.01)
        share = f"{100 * changed / periods:.1f}%" if periods else "-"
        print(f"   {label:<22}{periods:>10}{changed:>10}{share:>9}{med:>16}{big:>10}{over:>9}")

    print("\n4. first-filed value or latest value public by the as-of date (as of 2026-12-30)")
    print(
        f"   {'measure':<26}{'both computed':>15}{'identical':>11}{'differ':>8}"
        f"{'median |difference|':>21}{'median |value|':>16}"
    )
    for name in fd.MEASURES:
        both = same = 0
        diffs: list[float] = []
        vals: list[float] = []
        for f in facts.values():
            a, b = fd.compute(f, AS_OFS[-1])[name], fd.compute(f, AS_OFS[-1], latest=True)[name]
            if a is None or b is None:
                continue
            both += 1
            vals.append(abs(a.value))
            if abs(a.value - b.value) <= 1e-12 * max(1.0, abs(a.value)):
                same += 1
            else:
                diffs.append(abs(a.value - b.value))
        md = f"{statistics.median(diffs):.4f}" if diffs else "-"
        mv = f"{statistics.median(vals):.4f}" if vals else "-"
        print(f"   {name:<26}{both:>15}{same:>11}{both - same:>8}{md:>21}{mv:>16}")

    for t in [x.strip().upper() for x in args.show.split(",") if x.strip()]:
        if t not in facts:
            print(f"\n{t}: not in the saved facts")
            continue
        print(f"\n5. inputs for {t} as of {AS_OFS[-1]}")
        for name, m in fd.compute(facts[t], AS_OFS[-1]).items():
            if m is None:
                print(f"   {name}: not computable (an input is missing)")
                continue
            print(f"   {name} = {m.value:+.5f}  (quarter ended {m.period_end}, public {m.available_at})")
            for i in m.inputs:
                print(f"       {i.label:<40} {i.end}  {i.value:>20,.0f}  filed {i.filed}  {', '.join(i.accessions)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
