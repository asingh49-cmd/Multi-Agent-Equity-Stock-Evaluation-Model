"""How many of Netflix's risk-factor changes (FY2025 vs FY2024 10-K) does the diff brief describe?

    uv run python evals/run_diff.py [--repeats 3] [--judge] [--cap 1]

Code finds the changes (5 added, 12 modified, 1 removed); the model describes them in batches. Reported per repeat:
changes described, claims the verifier rejected, claims the judge flagged, and cost. See docs/eval_log.md.
"""

import sys

from common import argv_cap, fixture, save_result, start

from equity_agents.diffbrief import build_diff_graph


def main(argv: list[str]) -> int:
    repeats = int(argv[argv.index("--repeats") + 1]) if "--repeats" in argv else 3
    use_judge = "--judge" in argv
    run = start(argv_cap(argv, 1.0), need_judge=use_judge)
    new, old = fixture("nflx_10k_fy2025"), fixture("nflx_10k_fy2024")
    graph = build_diff_graph(run.client, run.models, judge=run.judge if use_judge else None)
    rows = []
    for i in range(repeats):
        brief = graph.invoke({"ticker": "NFLX", "new": new.filing_meta(), "old": old.filing_meta()})["brief"]
        acc = brief["accounting"]
        flagged = sum(1 for c in brief["claims"] if c["needs_review"])
        rows.append(
            {"accounting": acc, "rejected": len(brief["rejected"]), "flagged": flagged, "errors": brief["errors"]}
        )
        print(
            f"repeat {i + 1}: described {acc['described']}/{acc['total']} | "
            f"skipped by model {acc['skipped_by_model']} | "
            f"undescribed {acc['undescribed']} | rejected {len(brief['rejected'])} | flagged {flagged} | "
            f"errors {brief['errors'] or 'none'}"
        )
    used = [run.models.subagent, *(run.judge.ids() if use_judge else [])]
    print(run.cost_line(used))
    print(f"saved {save_result('diff', {'model': run.models.subagent, 'repeats': rows})}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
