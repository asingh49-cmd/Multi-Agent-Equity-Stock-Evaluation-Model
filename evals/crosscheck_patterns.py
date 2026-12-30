"""What the disagreements in a saved `crosscheck` report look like (run after the fact; reads files, calls nothing).

    python evals/crosscheck_patterns.py data/crosscheck/crosscheck_<stamp>.json [--pull LABEL]

The report names the Yahoo pulls it compared and the folder of Alpha Vantage answers saved beside it. For the base
pull (the one the forward log was built from; default: the last one in the report) this prints:

1. beat/miss agreement: over every matched quarter with all four figures, how often the sign of (reported - estimate),
   in whole cents as the model's own beat flag counts it, is the same in Yahoo and Alpha Vantage, split into "one vendor
   shows exactly in line, the other a beat or miss" and "one shows a beat and the other a miss";
2. the quarters where a figure is outside the $0.02 band, grouped by a mechanical rule:
   - scale factor: estimate and reported both differ by the same whole number of 2 or more (within 6%), which is what a
     stock split restated on one side and not the other looks like;
   - reported figures agree, estimate gap up to $0.15 / more than $0.15;
   - estimate agrees, reported differs;
   - anything else.

The $0.15 line and the 6% are judgments, chosen on 2026-12-30 after seeing the first sample (docs/eval_log.md), so the
groups describe that sample and are not a test. Nothing here says which vendor is right.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from equity_agents import crosscheck as xc  # noqa: E402

SMALL_GAP = 0.15
SCALE_TOLERANCE = 0.06


def _sign(x: float) -> int:
    """Beat, in line or miss in whole cents, as the model's beat flag counts it (consensus.py BEAT_CENTS): a surprise
    of less than half a cent is in line. Alpha Vantage sometimes gives more than two decimals (0.3098, 1.9273)."""
    cents = round(x * 100)
    return (cents > 0) - (cents < 0)


def _whole_ratio(a: float | None, b: float | None) -> int | None:
    """The whole number (2 or more) that a and b differ by, within 6%, or None."""
    if not a or not b:
        return None
    r = max(abs(a), abs(b)) / min(abs(a), abs(b))
    k = round(r)
    return k if k >= 2 and abs(r - k) <= SCALE_TOLERANCE * k else None


def classify(p: dict) -> str:
    ye, yr, ae, ar = p["yahoo_estimate"], p["yahoo_reported"], p["av_estimate"], p["av_reported"]
    ke, kr = _whole_ratio(ye, ae), _whole_ratio(yr, ar)
    if ke is not None and ke == kr:
        return f"scale factor about {ke}"
    est_gap = abs(ye - ae) if None not in (ye, ae) else None
    if p["reported_agrees"] is not False and est_gap is not None:
        return (
            "reported figures agree, estimate gap up to $0.15"
            if est_gap <= SMALL_GAP
            else "reported figures agree, estimate gap over $0.15"
        )
    if p["estimate_agrees"] is not False:
        return "estimate agrees, reported figure differs"
    return "both figures differ, no scale pattern"


def load(report_path: Path, label: str | None):
    rep = json.loads(report_path.read_text(encoding="utf-8"))
    labels = list(rep["pulls"])
    base = label or labels[-1]
    stamp = report_path.stem.removeprefix("crosscheck_")
    raw = report_path.parent / "raw" / stamp
    return rep, labels, base, raw


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", type=Path)
    ap.add_argument("--pull", help="label of the base pull (default: the last one in the report)")
    args = ap.parse_args(argv)
    rep, labels, base, raw = load(args.report, args.pull)
    if base not in rep["pulls"]:
        ap.error(f"--pull must be one of {labels}")
    since = date.fromisoformat(rep["since"])
    pull = xc.load_pull(rep["pulls"][base])

    matched = []
    for f in sorted(raw.glob("*.json")):
        av = xc.parse_earnings(json.loads(f.read_text(encoding="utf-8")))
        for p in xc.match_quarters(pull.get(f.stem, []), av, since)["pairs"]:
            matched.append((f.stem, p))

    full = [
        (t, p)
        for t, p in matched
        if None not in (p["yahoo_estimate"], p["yahoo_reported"], p["av_estimate"], p["av_reported"])
    ]
    same, tie, real = 0, [], []
    for t, p in full:
        ys = _sign(p["yahoo_reported"] - p["yahoo_estimate"])
        avs = _sign(p["av_reported"] - p["av_estimate"])
        if ys == avs:
            same += 1
        elif ys == 0 or avs == 0:
            tie.append((t, p))  # one vendor shows exactly in line and the other a beat or miss
        else:
            real.append((t, p))  # one shows a beat and the other a miss
    print(f"base pull {base}; {len(matched)} matched quarters, {len(full)} with all four figures")
    print(f"beat/miss sign agrees: {same} of {len(full)}")
    print(f"  one vendor shows exactly in line, the other a beat or miss: {len(tie)}")
    print(f"  one shows a beat and the other a miss: {len(real)}")
    for t, p in real:
        print(
            f"    {t} {p['date']}: Yahoo est {p['yahoo_estimate']} rep {p['yahoo_reported']}; "
            f"AV est {p['av_estimate']} rep {p['av_reported']}"
        )

    outside = [(t, p) for t, p in matched if p["estimate_agrees"] is False or p["reported_agrees"] is False]
    groups: dict[str, list[str]] = {}
    for t, p in outside:
        groups.setdefault(classify(p), []).append(f"{t} {p['date']}")
    print(f"\n{len(outside)} quarters have a figure outside the ${xc.TOLERANCE} band, by pattern:")
    for name, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        print(f"  {len(items):3d}  {name}: {', '.join(items)}")
    est = [(t, p) for t, p in matched if p["estimate_agrees"] is not None]
    est_ok = sum(1 for t, p in est if p["estimate_agrees"])
    est_ex = [(t, p) for t, p in est if not classify(p).startswith("scale")]
    est_ex_ok = sum(1 for t, p in est_ex if p["estimate_agrees"])
    print(
        f"\nestimate within the band: {est_ok} of {len(est)}"
        f" ({100 * est_ok / len(est):.0f}%); setting aside {len(est) - len(est_ex)} scale-factor quarters:"
        f" {est_ex_ok} of {len(est_ex)} ({100 * est_ex_ok / len(est_ex):.0f}%)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
