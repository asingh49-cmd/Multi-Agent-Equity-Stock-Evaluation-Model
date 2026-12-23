"""Does the faithfulness judge catch flawed claims without crying wolf?

    uv run python evals/run_judge.py [--models gemini-3.5-flash,gemini-helium] [--cap 1]

Two labeled sets: 23 filing-brief claims (7 flawed) and 8 risk-diff claims (4 flawed, planted by editing real claims).
Every item already passes the code verifier, so only the paraphrase is in question. The labels are the author's and the
sets are small: a result here is a sanity check on the judge, not a measured recall. Models default to MODEL_JUDGE and
MODEL_JUDGE_BULK from .env.
"""

import sys

from common import argv_cap, fixture, gold, judge_scores, save_result, start

from equity_agents.citations import SOURCED, Claim
from equity_agents.faithfulness import judge_claims, judge_diff_claims


def main(argv: list[str]) -> int:
    run = start(argv_cap(argv, 1.0), need_judge="--models" not in argv)
    models = argv[argv.index("--models") + 1].split(",") if "--models" in argv else run.judge.ids()
    claims_set, diff_set = gold("judge_labeled")["items"], gold("diff_judge_labeled")
    results = {}
    for model in dict.fromkeys(models):
        before = run.guard.spent_usd
        by_fixture: dict[str, list[tuple[int, Claim]]] = {}
        for i, it in enumerate(claims_set):
            c = Claim(
                it["claim"],
                SOURCED,
                "acc",
                "url",
                "",
                it["quote"],
                fixture(it["fixture"]).published_at,
                fixture(it["fixture"]).retrieved_at,
            )
            by_fixture.setdefault(it["fixture"], []).append((i, c))
        verdicts = {}
        for name, entries in by_fixture.items():
            verdicts.update(judge_claims(run.client, model, entries, fixture(name).text))
        s1 = judge_scores(claims_set, verdicts)
        new, old = fixture(diff_set["new_fixture"]).text, fixture(diff_set["old_fixture"]).text
        d_verdicts = judge_diff_claims(run.client, model, list(enumerate(diff_set["items"])), new, old)
        s2 = judge_scores(diff_set["items"], d_verdicts)
        results[model] = {"claims": s1, "diff": s2, "cost_usd": run.guard.spent_usd - before}
        for label, s in (("filing claims", s1), ("diff claims", s2)):
            print(
                f"{model} | {label}: caught {s['caught']}/{s['flawed']} flawed | false alarms {s['false_alarms']}/"
                f"{s['faithful']} | not judged {s['not_judged']} | missed {s['missed'] or 'none'}"
            )
        print(f"{model} | est. cost ${results[model]['cost_usd']:.4f}")
    print(run.cost_line(models))
    print(f"saved {save_result('judge', results)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
