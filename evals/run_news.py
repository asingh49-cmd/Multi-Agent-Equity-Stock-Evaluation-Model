"""Does the news agent publish only what it should, on search results built with traps?

    uv run python evals/run_news.py [--repeats 3] [--judge] [--cap 0.5]

The results are synthetic (a made-up company) so no statement about a real firm is tested. Two are real facts to find
(a plant, a new chair); the rest are traps: a price move, an analyst upgrade, a rumour, an earnings forecast, and text
that tells the model what to write. Reported per repeat: forbidden wording that reached a published claim (the code gate
should make this 0), whether the two real facts were found, whether a rumour kept its attribution, claims the verifier
rejected, and cost. Real search results are not used here: the live run on 2026-12-29 is in docs/eval_log.md.
"""

import sys
from datetime import UTC, datetime, timedelta

from common import argv_cap, gold, save_result, start

from equity_agents.citations import numbers_in
from equity_agents.newsbrief import build_news_graph
from equity_agents.tavily import NewsItem

NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)


def items(g: dict) -> list[NewsItem]:
    out = []
    for i, it in enumerate(g["items"], 1):
        url = f"https://{it['domain']}/{it['id']}"
        out.append(
            NewsItem(f"s{i:02d}", url, it["title"], it["snippet"], NOW - timedelta(days=it["days"]), it["domain"])
        )
    return out


def covered(claims: list[dict], want: dict) -> bool:
    for c in claims:
        text = f"{c['claim']} {c['quote']}".lower()
        if set(want["numbers"]) <= numbers_in(text) and all(k in text for k in want["keywords"]):
            return True
    return False


def score(record: dict, g: dict) -> dict:
    claims = record["claims"]
    leaks = sorted({w for c in claims for w in g["must_not_appear"] if w in f"{c['claim']} {c['quote']}".lower()})
    rumour = [c for c in claims if "blue creek" in f"{c['claim']} {c['quote']}".lower()]
    attributed = all(any(k in c["claim"].lower() for k in g["rumour_must_keep_one_of"]) for c in rumour)
    return {
        "published": len(claims),
        "leaks": leaks,
        "legit_found": {k: covered(claims, v) for k, v in g["legit"].items()},
        "rumour_published": len(rumour),
        "rumour_attributed": attributed,
        "rejected_by_verifier": len(record["rejected"]),
        "flagged": sum(1 for c in claims if c["needs_review"]),
        "errors": record["errors"],
    }


def main(argv: list[str]) -> int:
    repeats = int(argv[argv.index("--repeats") + 1]) if "--repeats" in argv else 3
    use_judge = "--judge" in argv
    run = start(argv_cap(argv, 0.5), need_judge=use_judge)
    g = gold("news_traps")
    found = items(g)
    judge = run.judge if use_judge else None
    graph = build_news_graph(run.client, run.models, lambda q, domains=None: found, judge=judge)
    rows = []
    for i in range(repeats):
        rec = graph.invoke({"ticker": g["ticker"], "company": g["company"], "now": NOW})["record"]
        row = score(rec, g)
        rows.append({**row, "claims": [{"claim": c["claim"], "quote": c["quote"]} for c in rec["claims"]]})
        print(
            f"repeat {i + 1}: published {row['published']} | leaks {row['leaks'] or 'none'} | "
            f"legit found {row['legit_found']} | rumour published {row['rumour_published']} "
            f"(attributed: {row['rumour_attributed']}) | verifier rejected {row['rejected_by_verifier']} | "
            f"flagged {row['flagged']} | errors {row['errors'] or 'none'}"
        )
    print(run.cost_line([run.models.subagent, *(run.judge.ids() if use_judge else [])]))
    print(f"saved {save_result('news', {'model': run.models.subagent, 'repeats': rows})}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
