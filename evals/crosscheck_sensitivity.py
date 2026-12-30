"""How much would a name's live signals change if Alpha Vantage's figures were used instead of Yahoo's?

    python evals/crosscheck_sensitivity.py data/crosscheck/crosscheck_<stamp>.json [--pull FILE] [--as-of YYYY-MM-DD]

Reads a saved `crosscheck` report and the Alpha Vantage answers saved beside it (no request is made). For each sampled
name it computes the three primary street signals (beat_rate_8, last_surprise_pct, mean_surprise_4; the same code the
forward log uses) from the Yahoo pull, and again with the estimate and reported figure of every quarter Alpha Vantage
also has replaced by Alpha Vantage's (surprise percent recomputed as (reported - estimate) / |estimate|). It then counts
the names whose signals move.

What it shows is how much the signals depend on the vendor, not which vendor is right: Alpha Vantage states two
decimals, and some gaps are a different consensus date or a different EPS definition (docs/eval_log.md, 2026-12-30).
Nothing here touches the model, the log or the dashboard.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import UTC, date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from equity_agents import consensus as cs  # noqa: E402
from equity_agents import crosscheck as xc  # noqa: E402

MEAN_MOVE = 2.0  # points of mean_surprise_4
BIG_MEAN_MOVE = 5.0
BEAT_MOVE = 0.125  # one quarter of eight


def history(pull_rows: list[dict], ticker: str, av: list[dict] | None) -> list[cs.YRow]:
    out = []
    for r in pull_rows:
        if r["reported"] is None:
            continue
        at = datetime.fromisoformat(r["at"])
        est, rep, pct = r["estimate"], r["reported"], r["surprise_pct"]
        if av:
            day = at.astimezone(UTC).date()
            near = [
                x
                for x in av
                if abs((x["date"] - day).days) <= xc.MATCH_DAYS
                and x["estimate"] is not None
                and x["reported"] is not None
            ]
            if near:
                x = min(near, key=lambda x: abs((x["date"] - day).days))
                est, rep = x["estimate"], x["reported"]
                pct = (rep - est) / abs(est) * 100 if est else None
        out.append(cs.YRow(ticker, at, est, rep, pct))
    return out


def signals(hist: list[cs.YRow], as_of: datetime) -> tuple[float, float, float] | None:
    known = cs.known_history(hist, as_of)
    if len(known) < cs.MIN_HISTORY:
        return None
    k8, k4 = known[-cs.BEAT_WINDOW :], known[-cs.SURPRISE_WINDOW :]
    return (
        sum(y.beat for y in k8) / len(k8),
        cs._clip(known[-1].surprise_pct, cs.SURPRISE_CLIP),
        statistics.fmean(cs._clip(y.surprise_pct, cs.SURPRISE_CLIP) for y in k4),
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", type=Path)
    ap.add_argument("--pull", type=Path, help="Yahoo pull to compute signals from (default: the report's last pull)")
    ap.add_argument("--as-of", default=date.today().isoformat())
    args = ap.parse_args(argv)
    rep = json.loads(args.report.read_text(encoding="utf-8"))
    pull_path = args.pull or Path(list(rep["pulls"].values())[-1])
    pull = xc.load_pull(pull_path)
    as_of = datetime.combine(date.fromisoformat(args.as_of), datetime.min.time(), tzinfo=UTC)
    raw = args.report.parent / "raw" / args.report.stem.removeprefix("crosscheck_")

    rows = []
    for f in sorted(raw.glob("*.json")):
        t = f.stem
        if t not in pull:
            continue
        av = xc.parse_earnings(json.loads(f.read_text(encoding="utf-8")))
        a, b = signals(history(pull[t], t, None), as_of), signals(history(pull[t], t, av), as_of)
        if a and b:
            rows.append((t, a, b))
    n = len(rows)
    if not n:
        print("no name has enough history on both bases")
        return 1
    mean2 = [r for r in rows if abs(r[1][2] - r[2][2]) >= MEAN_MOVE]
    mean5 = [r for r in rows if abs(r[1][2] - r[2][2]) >= BIG_MEAN_MOVE]
    beat = [r for r in rows if abs(r[1][0] - r[2][0]) >= BEAT_MOVE]
    sign = [
        r for r in rows if (r[1][1] > 0) != (r[2][1] > 0) and min(abs(r[1][1]), abs(r[2][1])) >= 1.0
    ]  # a flip between two near-zero values is rounding
    print(f"as of {args.as_of}, pull {pull_path.name}: {n} names with signals on both bases")
    print(f"  mean_surprise_4 moves by {MEAN_MOVE:g} points or more: {len(mean2)} ({100 * len(mean2) / n:.0f}%)")
    print(f"  mean_surprise_4 moves by {BIG_MEAN_MOVE:g} points or more: {len(mean5)} ({100 * len(mean5) / n:.0f}%)")
    print(f"  beat_rate_8 moves by a quarter or more: {len(beat)} ({100 * len(beat) / n:.0f}%)")
    print(f"  last_surprise_pct changes sign (both at least 1%): {len(sign)}")
    print("\nnames that moved on any measure (Yahoo -> Alpha Vantage):")
    for t, a, b in rows:
        if abs(a[2] - b[2]) >= MEAN_MOVE or abs(a[0] - b[0]) >= BEAT_MOVE or (t, a, b) in sign:
            print(
                f"  {t:5} beat8 {a[0]:.2f}->{b[0]:.2f}  last {a[1]:+.1f}->{b[1]:+.1f}  mean4 {a[2]:+.1f}->{b[2]:+.1f}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
