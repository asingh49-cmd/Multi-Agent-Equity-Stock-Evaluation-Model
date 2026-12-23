"""Gold-fact recall of the filing brief on the pinned Progress Software 8-K.

    uv run python evals/run_brief.py [--repeats 3] [--cap 1.5]

Ten facts were written by hand from the filing (evals/gold/prgs_brief.json). A fact counts as covered when one
verified claim contains all its numbers and keywords. Each repeat is a fresh brief (two merged runs); the spread across
repeats is the point, because a single run can look better or worse than the method is.
"""

import sys

from common import argv_cap, fact_covered, fixture, gold, save_result, start

from equity_agents.brief import build_filings_graph


def main(argv: list[str]) -> int:
    repeats = int(argv[argv.index("--repeats") + 1]) if "--repeats" in argv else 3
    g, fx = gold("prgs_brief"), fixture("prgs_8k_q4_2026")
    run = start(argv_cap(argv, 1.5))
    graph = build_filings_graph(run.client, run.models, n_runs=2)
    rows = []
    for i in range(repeats):
        brief = graph.invoke(fx.brief_state())["brief"]
        hits = [fact_covered(f, brief["claims"]) for f in g["facts"]]
        missed = [f["id"] for f, h in zip(g["facts"], hits, strict=True) if not h]
        rows.append(
            {
                "recall": sum(hits),
                "of": len(hits),
                "claims": len(brief["claims"]),
                "missed": missed,
                "rejected": len(brief["rejected"]),
                "errors": brief["errors"],
                "stability": brief["stability"],
            }
        )
        print(
            f"repeat {i + 1}: recall {sum(hits)}/{len(hits)} | claims {len(brief['claims'])} | "
            f"rejected {len(brief['rejected'])} | missed {missed or 'none'}"
        )
        if brief["errors"]:
            print("  problems:", brief["errors"])
    used = [run.models.subagent]
    print(run.cost_line(used))
    print(f"saved {save_result('brief_recall', {'model': run.models.subagent, 'repeats': rows})}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
