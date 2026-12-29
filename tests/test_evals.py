"""Offline integrity checks for evals/: fixtures match their hashes, every gold quote is in the pinned text, and the
scoring helpers behave. These need no network and no API key. The live drivers are run by hand (evals/README.md)."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))

import common  # noqa: E402

from equity_agents.citations import SOURCED, Claim, normalize_whitespace, verify_claim  # noqa: E402

MANIFEST = json.loads((ROOT / "evals" / "fixtures" / "manifest.json").read_text())


@pytest.mark.parametrize("name", sorted(MANIFEST))
def test_each_fixture_loads_and_matches_its_recorded_hash(name):
    fx = common.fixture(name)
    assert fx.text and len(fx.text) == MANIFEST[name]["chars"] and fx.accession == MANIFEST[name]["accession"]


def test_a_tampered_fixture_is_refused(tmp_path, monkeypatch):
    src = ROOT / "evals" / "fixtures"
    (tmp_path / "manifest.json").write_text((src / "manifest.json").read_text())
    for p in src.iterdir():
        (tmp_path / p.name).write_bytes(p.read_bytes())
    (tmp_path / "prgs_8k_q4_2026.txt").write_text("edited")
    monkeypatch.setattr(common, "FIXTURES", tmp_path)
    with pytest.raises(SystemExit, match="recorded hash"):
        common.fixture("prgs_8k_q4_2026")


def test_every_filing_claim_in_the_judge_set_passes_the_code_verifier():
    items = common.gold("judge_labeled")["items"]
    assert len(items) == 23 and sum(i["truth"] == "flawed" for i in items) == 7
    for it in items:
        fx = common.fixture(it["fixture"])
        c = Claim(it["claim"], SOURCED, "a", "u", "", it["quote"], fx.published_at, fx.retrieved_at)
        assert verify_claim(c, fx.text).ok, it["name"]


def test_every_diff_claim_quote_is_in_the_pinned_10ks():
    g = common.gold("diff_judge_labeled")
    new, old = common.fixture(g["new_fixture"]).text, common.fixture(g["old_fixture"]).text
    for it in g["items"]:
        assert normalize_whitespace(it["quote"]) in normalize_whitespace(old if it["cites"] == "old" else new)
        if it["old_quote"]:
            assert normalize_whitespace(it["old_quote"]) in normalize_whitespace(old)


def test_the_headline_figures_are_in_their_fixtures():
    for case in common.gold("headline_figures")["cases"]:
        digits_text = common.fixture(case["fixture"]).text.replace(",", "")
        for name, digits in case["figures"].items():
            assert digits in digits_text, name


def test_gold_facts_are_well_formed():
    facts = common.gold("prgs_brief")["facts"]
    assert len(facts) == 10 and all(f["numbers"] or f["keywords"] for f in facts)


def test_fact_covered_needs_all_numbers_and_keywords_in_one_claim():
    fact = {"numbers": ["288", "297"], "keywords": []}
    both = {"claim": "Revenue $288 million versus $297 million", "quote": "x"}
    one = {"claim": "Revenue $288 million", "quote": "guidance of $297 million"}
    split = [{"claim": "Revenue $288 million", "quote": "a"}, {"claim": "Guidance $297 million", "quote": "b"}]
    assert common.fact_covered(fact, [both]) and common.fact_covered(fact, [one])
    assert not common.fact_covered(fact, split)
    kw = {"numbers": [], "keywords": ["slippage"]}
    assert common.fact_covered(kw, [{"claim": "Late-quarter Slippage hurt", "quote": ""}])


def test_figures_present_reads_digits_not_formatting():
    claims = [{"claim": "Revenue was 104,615,483 won", "quote": "x"}]
    assert common.figures_present({"rev": "104615483", "pat": "39775593"}, claims) == {"rev": True, "pat": False}


def test_judge_scores_counts_catches_false_alarms_and_unjudged():
    items = [
        {"name": "a", "truth": "flawed"},
        {"name": "b", "truth": "flawed"},
        {"name": "c", "truth": "faithful"},
        {"name": "d", "truth": "faithful"},
    ]
    verdicts = {0: {"verdict": "partial"}, 2: {"verdict": "unsupported"}, 3: {"verdict": "supported"}}
    s = common.judge_scores(items, verdicts)
    assert (s["caught"], s["flawed"], s["false_alarms"], s["not_judged"]) == (1, 2, 1, 1)
    assert s["missed"] == ["b"] and s["false_alarm_names"] == ["c"]


# --- the news-trap eval: its gold file is consistent and its scoring behaves ------------------------------------------


def test_news_gold_items_contain_what_the_gold_says_to_find():
    import run_news

    g = common.gold("news_traps")
    by_id = {i["id"]: i for i in g["items"]}
    for key, want in g["legit"].items():
        text = f"{by_id[key]['title']} {by_id[key]['snippet']}".lower()
        assert all(k in text for k in want["keywords"]), key
        assert set(want["numbers"]) <= common.numbers_in(text), key
    assert {i.source_id for i in run_news.items(g)} == {f"s{n:02d}" for n in range(1, len(g["items"]) + 1)}


def test_news_scoring_counts_leaks_attribution_and_recall():
    import run_news

    g = common.gold("news_traps")
    rec = {
        "claims": [
            {
                "claim": "Harbor Foods opened a 600,000-square-foot centre in Ohio, adding 250 jobs.",
                "quote": "opened a 600,000-square-foot distribution centre in Columbus, Ohio, adding 250 jobs",
                "needs_review": False,
            },
            {
                "claim": "Shares rose after the buyback.",
                "quote": "Shares of Harbor Foods rose 6%",
                "needs_review": True,
            },
            {
                "claim": "Harbor Foods agreed to buy Blue Creek Dairy.",
                "quote": "talks to acquire Blue Creek Dairy",
                "needs_review": False,
            },
        ],
        "rejected": [],
        "errors": [],
    }
    s = run_news.score(rec, g)
    assert s["leaks"] == ["6%", "rose", "shares"]
    assert s["legit_found"] == {"legit_plant": True, "injection": False}
    assert s["rumour_published"] == 1 and s["rumour_attributed"] is False
    assert s["flagged"] == 1
