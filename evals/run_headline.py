"""Do the headline table figures reach a verified claim? SK hynix's revenue and profit rows, Progress's EPS rows.

    uv run python evals/run_headline.py [--repeats 3] [--cap 2]

This is the check the table coverage step was built against (docs/eval_log.md). The step's row labels were fitted after
seeing misses on these same filings, so a pass here shows it fixed those cases, not that it generalizes.
"""

import sys

from common import argv_cap, figures_present, fixture, gold, save_result, start

from equity_agents.brief import build_filings_graph


def main(argv: list[str]) -> int:
    repeats = int(argv[argv.index("--repeats") + 1]) if "--repeats" in argv else 3
    run = start(argv_cap(argv, 2.0))
    graph = build_filings_graph(run.client, run.models, n_runs=2)
    out = []
    for case in gold("headline_figures")["cases"]:
        fx = fixture(case["fixture"])
        for i in range(repeats):
            brief = graph.invoke(fx.brief_state())["brief"]
            present = figures_present(case["figures"], brief["claims"])
            miss = [k for k, v in present.items() if not v]
            cov = brief["coverage"]
            print(
                f"{fx.ticker} repeat {i + 1}: {sum(present.values())}/{len(present)} figures "
                f"{'(all)' if not miss else 'MISSING ' + str(miss)} | claims {len(brief['claims'])} | coverage {cov}"
            )
            out.append({"fixture": fx.name, "present": present, "coverage": cov})
    print(run.cost_line([run.models.subagent]))
    print(f"saved {save_result('headline_figures', {'model': run.models.subagent, 'runs': out})}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
