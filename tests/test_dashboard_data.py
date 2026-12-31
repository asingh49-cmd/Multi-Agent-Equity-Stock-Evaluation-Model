"""What the dashboard shows: unranked, no estimates, chain status, honest states."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from equity_agents.dashboard_data import (
    NOT_ADVICE,
    STATE_AWAITING,
    STATE_EXCLUDED,
    STATE_GRADED,
    STATE_SKIPPED,
    STATE_UPCOMING,
    data_age_text,
    earlier_log_rows,
    evidence_progress,
    in_window,
    load_news,
    load_street,
    md_escape,
    name_history,
    name_rows,
    news_for,
    next_release,
    release_calendar,
    safe_link,
    spotlight,
)
from equity_agents.forward import GRADES_NAME, LOG_NAME, append_entries
from equity_agents.streetforward import STREET_GRADES, STREET_LOG

NOW = datetime(2027, 1, 10, 12, tzinfo=UTC)


def street(ticker, day="2027-02-01", p=0.7, logged=NOW - timedelta(days=1), est="e1", **kw) -> dict:
    return {
        "kind": "street_beat",
        "logged_at": logged.isoformat(),
        "ticker": ticker,
        "expected_day": day,
        "expected_release_at": f"{day}T21:00:00+00:00",
        "p_beat": p,
        "estimate_sha256": est,
        "signals": {"beat_rate_8": 0.75, "last_surprise_pct": 5.0, "mean_surprise_4": 4.0},
        "baselines": {
            "own_rate_recent_8": 0.7,
            "own_rate_all": 0.72,
            "pooled_rate": 0.73,
            "last_quarter_beat": True,
            "known_quarters": 40,
        },
        "model": {"id": "m1", "frozen_pull_sha256": "f"},
        "pull_sha256": "p",
        "fingerprint": "fp" + ticker + est,
        **kw,
    }


def skipped(ticker, reason="no upcoming earnings row") -> dict:
    return {
        "kind": "street_beat",
        "logged_at": (NOW - timedelta(days=1)).isoformat(),
        "ticker": ticker,
        "skipped": reason,
        "fingerprint": "s" + ticker,
    }


def write_street(d, bodies):
    return append_entries(d, bodies, log_name=STREET_LOG)


def grade(entry, status="graded", **kw) -> dict:
    return {
        "entry_hash": entry["hash"],
        "ticker": entry["ticker"],
        "logged_at": entry["logged_at"],
        "graded_at": NOW.isoformat(),
        "expected_day": entry["expected_day"],
        "status": status,
        **kw,
    }


class TestLoad:
    def test_intact_chain_and_counts(self, tmp_path):
        write_street(tmp_path, [street("AAA"), street("BBB"), skipped("CCC")])
        v = load_street(tmp_path)
        assert v.problems == []
        assert v.report["entries"] == 3 and v.report["names_logged"] == 2
        assert v.skipped_reasons == {"no upcoming earnings row": 1}
        assert v.last_logged_at == NOW - timedelta(days=1)

    def test_an_edited_line_is_reported(self, tmp_path):
        write_street(tmp_path, [street("AAA"), street("BBB")])
        path = tmp_path / STREET_LOG
        lines = path.read_text().splitlines()
        first = json.loads(lines[0])
        first["p_beat"] = 0.99
        lines[0] = json.dumps(first)
        path.write_text("\n".join(lines) + "\n")
        assert load_street(tmp_path).problems

    def test_an_empty_folder_is_not_an_error(self, tmp_path):
        v = load_street(tmp_path)
        assert v.entries == [] and v.problems == [] and v.last_logged_at is None

    def test_the_reading_says_when_n_is_too_small(self, tmp_path):
        write_street(tmp_path, [street("AAA")])
        assert "support no conclusion" in load_street(tmp_path).report["reading"]


class TestRows:
    def test_ordered_by_release_date_never_by_p_beat(self, tmp_path):
        es = write_street(
            tmp_path,
            [
                street("LOW", day="2027-02-01", p=0.10),
                street("HIGH", day="2027-03-01", p=0.99),
                street("MID", day="2027-02-15", p=0.50),
            ],
        )
        rows = name_rows(es, [], NOW)
        assert [r["ticker"] for r in rows] == ["LOW", "MID", "HIGH"]

    def test_same_day_breaks_ties_by_ticker(self, tmp_path):
        es = write_street(tmp_path, [street("ZZZ", p=0.9), street("AAA", p=0.1), street("MMM", p=0.5)])
        assert [r["ticker"] for r in name_rows(es, [], NOW)] == ["AAA", "MMM", "ZZZ"]

    def test_no_rank_and_no_estimate_fields(self, tmp_path):
        es = write_street(tmp_path, [street("AAA"), skipped("BBB")])
        for r in name_rows(es, [], NOW):
            for k in r:
                assert "rank" not in k and "estimate" not in k and "score" not in k

    def test_skipped_names_come_last_with_a_reason(self, tmp_path):
        es = write_street(tmp_path, [skipped("AAA", "fewer than 4 known quarters"), street("ZZZ", day="2027-06-01")])
        rows = name_rows(es, [], NOW)
        assert [r["ticker"] for r in rows] == ["ZZZ", "AAA"]
        assert rows[1]["state"] == STATE_SKIPPED and rows[1]["skipped_reason"] == "fewer than 4 known quarters"
        assert "p_beat" not in rows[1]

    def test_states(self, tmp_path):
        es = write_street(
            tmp_path,
            [
                street("UP", day="2027-02-01"),
                street("PAST", day="2027-01-05"),
                street("DONE", day="2027-01-05"),
                street("OUT", day="2027-01-05"),
            ],
        )
        by = {e["ticker"]: e for e in es}
        grades = [grade(by["DONE"]), grade(by["OUT"], status="excluded", reason="x")]
        state = {r["ticker"]: r["state"] for r in name_rows(es, grades, NOW)}
        assert state == {
            "UP": STATE_UPCOMING,
            "PAST": STATE_AWAITING,
            "DONE": STATE_GRADED,
            "OUT": STATE_EXCLUDED,
        }

    def test_days_to_release_and_data_age(self, tmp_path):
        es = write_street(tmp_path, [street("AAA", day="2027-01-20", logged=NOW - timedelta(days=3))])
        r = name_rows(es, [], NOW)[0]
        assert r["days_to_release"] == 10
        assert r["data_age_days"] == 3.0

    def test_latest_entry_wins_and_entries_are_counted(self, tmp_path):
        es = write_street(tmp_path, [street("AAA", p=0.5), street("AAA", p=0.6, est="e2")])
        rows = name_rows(es, [], NOW)
        assert len(rows) == 1 and rows[0]["p_beat"] == 0.6 and rows[0]["entries_logged"] == 2

    def test_a_revision_flag_on_any_entry_is_shown(self, tmp_path):
        es = write_street(tmp_path, [street("AAA"), street("AAA", est="e2", revised_history=True)])
        assert name_rows(es, [], NOW)[0]["revised_history"] is True

    def test_a_name_scored_then_skipped_shows_as_skipped(self, tmp_path):
        es = write_street(tmp_path, [street("AAA"), skipped("AAA")])
        assert name_rows(es, [], NOW)[0]["state"] == STATE_SKIPPED


class TestHistory:
    def test_what_moved(self, tmp_path):
        old = street("AAA", day="2027-02-01", est="e1")
        new = street("AAA", day="2027-02-03", est="e2")
        new["signals"] = {**new["signals"], "last_surprise_pct": 6.0}
        es = write_street(tmp_path, [old, new, street("BBB")])
        h = name_history(es, "AAA")
        assert [r["changed"] for r in h] == [
            "first entry",
            "expected date, estimate (value not stored), signal last_surprise_pct",
        ]
        assert all(r["entry"] and len(r["entry"]) == 12 for r in h)

    def test_an_entry_that_moved_only_an_unscored_field(self, tmp_path):
        es = write_street(tmp_path, [street("AAA"), street("AAA", p=0.71)])
        assert name_history(es, "AAA")[1]["changed"] == "nothing that is scored"

    def test_skip_rows_carry_their_reason(self, tmp_path):
        es = write_street(tmp_path, [street("AAA"), skipped("AAA", "the upcoming row has no estimate")])
        h = name_history(es, "AAA")
        assert h[1]["skipped_reason"] == "the upcoming row has no estimate"
        assert h[1]["changed"] == "scored status changed"
        assert "p_beat" not in h[1]

    def test_history_has_no_estimate_value(self, tmp_path):
        es = write_street(tmp_path, [street("AAA")])
        assert not any(k for k in name_history(es, "AAA")[0] if "sha" in k)


class TestEarlierLog:
    def sue(self, t, skipped=None) -> dict:
        b = {"logged_at": NOW.isoformat(), "ticker": t, "skipped": skipped}
        if not skipped:
            b |= {
                "pred_class": "up",
                "proba": {"up": 0.6, "flat": 0.3, "down": 0.1},
                "rank_sue": 1,
                "rank_return": 2,
                "score_sue": 0.5,
                "baselines": {"majority": "up", "last_class": "flat"},
            }
        return b

    def test_rows_have_no_rank_and_are_alphabetical(self, tmp_path):
        append_entries(tmp_path, [self.sue("ZZZ"), self.sue("AAA"), self.sue("MMM", skipped="no data")], LOG_NAME)
        rows, problems = earlier_log_rows(tmp_path)
        assert problems == []
        assert [r["ticker"] for r in rows] == ["AAA", "MMM", "ZZZ"]
        for r in rows:
            assert not any("rank" in k or "score" in k for k in r)
        assert rows[1]["skipped_reason"] == "no data"

    def test_graded_flag_and_broken_chain(self, tmp_path):
        es = append_entries(tmp_path, [self.sue("AAA"), self.sue("BBB")], LOG_NAME)
        (tmp_path / GRADES_NAME).write_text(json.dumps({"entry_hash": es[0]["hash"]}) + "\n")
        rows, _ = earlier_log_rows(tmp_path)
        assert [r["graded"] for r in rows] == [True, False]
        path = tmp_path / LOG_NAME
        lines = path.read_text().splitlines()
        e = json.loads(lines[0])
        e["pred_class"] = "down"
        path.write_text(json.dumps(e) + "\n" + lines[1] + "\n")
        assert earlier_log_rows(tmp_path)[1]

    def test_missing_files_give_no_rows(self, tmp_path):
        assert earlier_log_rows(tmp_path) == ([], [])


class TestText:
    @pytest.mark.parametrize(
        ("delta", "text"),
        [(timedelta(hours=5), "5 hours ago"), (timedelta(days=4), "4 days ago")],
    )
    def test_data_age(self, delta, text):
        assert data_age_text(NOW - delta, NOW) == text

    def test_data_age_when_empty(self):
        assert data_age_text(None, NOW) == "nothing logged yet"

    def test_the_disclaimer_is_not_advice(self):
        assert "not investment advice" in NOT_ADVICE


def test_grades_file_name_is_the_one_the_workflow_writes():
    assert STREET_GRADES == "street_grades.jsonl"


class TestTopSection:
    def rows(self, tmp_path, *bodies, grades=()):
        return name_rows(write_street(tmp_path, list(bodies)), list(grades), NOW)

    def test_progress_toward_a_first_reading(self):
        p = evidence_progress({"releases_comparable": 125, "quarters_spanned": 1})
        assert p["graded_needed"] == 500 and p["quarters_needed"] == 2
        assert p["graded_share"] == 0.25 and p["quarters_share"] == 0.5 and p["ready"] is False

    def test_progress_is_capped_and_ready_needs_both(self):
        assert evidence_progress({"releases_comparable": 900, "quarters_spanned": 1})["ready"] is False
        done = evidence_progress({"releases_comparable": 900, "quarters_spanned": 3})
        assert done["ready"] is True and done["graded_share"] == 1.0 and done["quarters_share"] == 1.0

    def test_progress_with_nothing_graded(self):
        assert evidence_progress({})["graded_share"] == 0.0

    def test_calendar_counts_upcoming_names_per_monday_week(self, tmp_path):
        rows = self.rows(
            tmp_path,
            street("A", day="2027-01-12"),  # a Tuesday: week of Mon 2027-01-11
            street("B", day="2027-01-15"),  # same week
            street("C", day="2027-01-18"),  # next Monday
            skipped("D"),
            street("PAST", day="2027-01-05"),  # released: not counted
        )
        assert release_calendar(rows) == [
            {"week_starting": "2027-01-11", "releases": 2},
            {"week_starting": "2027-01-18", "releases": 1},
        ]

    def test_calendar_is_empty_with_nothing_ahead(self, tmp_path):
        assert release_calendar(self.rows(tmp_path, street("PAST", day="2027-01-05"))) == []

    def test_next_release_lists_every_name_that_day(self, tmp_path):
        rows = self.rows(
            tmp_path, street("B", day="2027-01-20"), street("A", day="2027-01-20"), street("Z", day="2027-02-01")
        )
        assert next_release(rows) == {"day": "2027-01-20", "days_to_release": 10, "tickers": ["A", "B"]}

    def test_next_release_ignores_released_and_skipped(self, tmp_path):
        rows = self.rows(tmp_path, street("PAST", day="2027-01-05"), skipped("X"))
        assert next_release(rows) is None

    def test_windows(self, tmp_path):
        rows = self.rows(
            tmp_path,
            street("NEAR", day="2027-01-14"),
            street("MID", day="2027-02-05"),
            street("FAR", day="2027-04-01"),
            skipped("NS"),
        )
        names = lambda w: [r["ticker"] for r in in_window(rows, w)]  # noqa: E731
        assert names("Next 7 days") == ["NEAR"]  # 4 days ahead
        assert names("Next 30 days") == ["NEAR", "MID"]
        assert names("Next 60 days") == ["NEAR", "MID"]
        assert names("All") == ["NEAR", "MID", "FAR", "NS"]


def sig(mean, last=5.0, beat=0.75):
    return {"beat_rate_8": beat, "last_surprise_pct": last, "mean_surprise_4": mean}


def spot_rows(bodies, grades=()):
    return name_rows(write_street_entries(bodies), list(grades), NOW)


def write_street_entries(bodies):
    """Hash-stamped entries without touching disk, the way name_rows sees them."""
    out, prev = [], "0" * 64
    for i, b in enumerate(bodies):
        e = {**b, "seq": i + 1, "prev_hash": prev}
        e["hash"] = f"h{i:03d}" + "0" * 20
        prev = e["hash"]
        out.append(e)
    return out


class TestSpotlight:
    def test_picks_by_size_of_the_average_surprise_in_either_direction(self):
        rows = spot_rows(
            [
                street("SMALL", day="2027-01-12", signals=sig(2.0)),
                street("BIGDOWN", day="2027-01-12", signals=sig(-30.0)),
                street("BIGUP", day="2027-01-13", signals=sig(20.0)),
            ]
        )
        assert [c["ticker"] for c in spotlight(rows)["cards"]] == ["BIGDOWN", "BIGUP", "SMALL"]

    def test_ties_break_by_ticker(self):
        rows = spot_rows([street(t, day="2027-01-12", signals=sig(9.0)) for t in ("CCC", "AAA", "BBB")])
        assert [c["ticker"] for c in spotlight(rows)["cards"]] == ["AAA", "BBB", "CCC"]

    def test_the_model_probability_never_changes_who_is_picked_or_in_what_order(self):
        def order(p_for):
            rows = spot_rows(
                [
                    street(t, day="2027-01-12", p=p_for[t], signals=sig(m))
                    for t, m in (("A", 3.0), ("B", 9.0), ("C", 6.0))
                ]
            )
            cards = spotlight(rows)["cards"]
            assert not [k for k in cards[0] if "p_beat" in k or "rank" in k or "score" in k]
            return [c["ticker"] for c in cards]

        assert order({"A": 0.99, "B": 0.01, "C": 0.5}) == order({"A": 0.01, "B": 0.99, "C": 0.5}) == ["B", "C", "A"]

    def test_only_names_inside_the_window_are_shown(self):
        rows = spot_rows(
            [
                street("NEAR", day="2027-01-14", signals=sig(1.0)),
                street("EDGE", day="2027-01-17", signals=sig(2.0)),
                street("FAR", day="2027-01-18", signals=sig(40.0)),
            ]
        )
        s = spotlight(rows)
        assert not s["widened"]
        assert sorted(c["ticker"] for c in s["cards"]) == ["EDGE", "NEAR"]
        assert s["candidates"] == 2

    def test_an_empty_week_moves_to_the_first_week_that_has_releases(self):
        rows = spot_rows(
            [
                street("FIRST", day="2027-01-20", signals=sig(1.0)),
                street("SAMEWEEK", day="2027-01-27", signals=sig(8.0)),
                street("LATER", day="2027-01-28", signals=sig(50.0)),
            ]
        )
        s = spotlight(rows)
        assert s["widened"]
        assert [c["ticker"] for c in s["cards"]] == ["SAMEWEEK", "FIRST"]
        assert (s["first_day"], s["last_day"]) == ("2027-01-20", "2027-01-27")

    def test_it_stops_at_the_limit_but_counts_every_candidate(self):
        rows = spot_rows([street(f"T{i:02d}", day="2027-01-12", signals=sig(float(i))) for i in range(10)])
        s = spotlight(rows, limit=4)
        assert [c["ticker"] for c in s["cards"]] == ["T09", "T08", "T07", "T06"]
        assert s["candidates"] == 10

    def test_nothing_ahead_gives_none(self):
        rows = spot_rows([street("OLD", day="2027-01-05"), skipped("SKIP")])
        assert spotlight(rows) is None
        assert spotlight([]) is None

    def test_released_names_are_not_in_the_upcoming_spotlight(self):
        rows = spot_rows([street("DONE", day="2027-01-09", signals=sig(40.0)), street("NEXT", day="2027-01-12")])
        assert [c["ticker"] for c in spotlight(rows)["cards"]] == ["NEXT"]

    def test_the_card_cites_the_latest_entry_for_the_name(self):
        entries = write_street_entries([street("AAA", day="2027-01-12"), street("AAA", day="2027-01-13", est="e2")])
        card = spotlight(name_rows(entries, [], NOW))["cards"][0]
        assert card["entry_hash"] == entries[1]["hash"]
        assert card["entry"] == entries[1]["hash"][:12]
        assert card["expected_day"] == "2027-01-13"

    def test_the_sentence_states_past_figures_in_plain_words(self):
        up = spotlight(spot_rows([street("UP", day="2027-01-12", signals=sig(4.0, last=6.5, beat=0.75))]))["cards"][0]
        assert up["why"] == (
            "Over its last four reports it came in 4.0% above the analyst estimate on average (last quarter +6.5%). "
            "It beat the estimate in 6 of its last 8 reports; the pooled rate across all names is 73%."
        )
        down = spotlight(spot_rows([street("DN", day="2027-01-12", signals=sig(-7.25, last=-2.0))]))["cards"][0]
        assert "7.2% below" in down["why"] or "7.3% below" in down["why"]
        assert "(last quarter -2.0%)" in down["why"]

    def test_a_short_history_says_how_many_reports_it_really_covers(self):
        body = street("NEW", day="2027-01-12", signals=sig(3.0, beat=0.8))
        body["baselines"]["known_quarters"] = 5
        card = spotlight(spot_rows([body]))["cards"][0]
        assert (card["beats"], card["of"]) == (4, 5)
        assert "4 of its last 5 reports" in card["why"]

    def test_the_wording_never_forecasts_or_recommends(self):
        rows = spot_rows([street(f"T{i}", day="2027-01-12", signals=sig(float(i - 3))) for i in range(6)])
        for c in spotlight(rows)["cards"]:
            for word in ("buy", "sell", "likely", "expect", "will ", "upside", "downside", "pick", "should", "predict"):
                assert word not in c["why"].lower(), (word, c["why"])


def news_doc(generated=NOW - timedelta(days=1), **entries):
    return {"generated_at": generated.isoformat(), "entries": entries}


def news_entry(searched=True, **claim_kw):
    claim = {
        "claim": "Alpha opened a plant.",
        "quote": "Alpha opened a plant",
        "url": "https://news.example.com/a",
        "domain": "news.example.com",
        "title": "Alpha news",
        "published_at": "2027-01-08T10:00:00+00:00",
        "needs_review": False,
        **claim_kw,
    }
    return {"searched": searched, "claims": [claim]}


class TestNews:
    def test_a_missing_or_garbled_file_is_none_not_an_error(self, tmp_path):
        assert load_news(tmp_path / "news.json") is None
        (tmp_path / "news.json").write_text("{not json")
        assert load_news(tmp_path / "news.json") is None
        (tmp_path / "news.json").write_text("[1, 2]")
        assert load_news(tmp_path / "news.json") is None

    def test_a_good_file_loads(self, tmp_path):
        (tmp_path / "news.json").write_text(json.dumps(news_doc(AAA=news_entry())))
        assert load_news(tmp_path / "news.json")["entries"]["AAA"]["claims"]

    def test_fresh_claims_come_back_with_the_day_they_were_gathered(self):
        got = news_for(news_doc(AAA=news_entry()), "AAA", NOW)
        assert got["gathered"] == "2027-01-09" and len(got["claims"]) == 1

    def test_nothing_comes_back_for_an_old_file_an_unlooked_up_name_or_a_failed_search(self):
        assert news_for(news_doc(generated=NOW - timedelta(days=15), AAA=news_entry()), "AAA", NOW) is None
        assert news_for(news_doc(AAA=news_entry()), "BBB", NOW) is None
        assert news_for(news_doc(AAA=news_entry(searched=False)), "AAA", NOW) is None
        assert news_for(None, "AAA", NOW) is None
        assert news_for({"entries": {"AAA": news_entry()}}, "AAA", NOW) is None  # no generated_at

    def test_a_claim_without_a_secure_link_or_a_quote_is_not_shown(self):
        doc = news_doc(AAA=news_entry(url="http://insecure.example.com/a"))
        assert news_for(doc, "AAA", NOW)["claims"] == []
        doc = news_doc(AAA=news_entry(quote=""))
        assert news_for(doc, "AAA", NOW)["claims"] == []
        doc = news_doc(AAA=news_entry(url="javascript:alert(1)"))
        assert news_for(doc, "AAA", NOW)["claims"] == []


class TestMarkdownSafety:
    def test_dollar_amounts_do_not_become_a_formula(self):
        assert md_escape("revenue of $17.6 billion and EPS of $1.72") == r"revenue of \$17.6 billion and EPS of \$1.72"

    def test_a_link_html_or_directive_in_third_party_text_is_inert(self):
        for text in (
            "[click](http://evil.example.com)",
            "<script>alert(1)</script>",
            ":red[alarm]",
            "**bold** _it_ `code`",
        ):
            out = md_escape(text)
            for ch in "[]()<>*_`:":
                if ch in text:
                    assert out.count(ch) == out.count("\\" + ch), (text, out)

    def test_whitespace_and_newlines_collapse_to_single_spaces(self):
        assert md_escape("a\n\n  b\tc") == "a b c"

    def test_a_url_cannot_close_a_markdown_link_early(self):
        u = safe_link("https://example.com/a_(b)/c d[1]")
        assert "(" not in u and ")" not in u and "[" not in u and " " not in u
        assert u.startswith("https://example.com/a_")


# --- the glossary ---------------------------------------------------------------------------------------------------


def test_the_glossary_defines_each_term_once_and_covers_the_words_the_pages_use():
    from equity_agents.dashboard_data import GLOSSARY

    terms = [term for term, _ in GLOSSARY]
    assert len(terms) == len(set(terms)), "a term is defined twice"
    assert all(meaning.strip().endswith(".") for _, meaning in GLOSSARY)
    for needed in (
        "Beat",
        "P(beat)",
        "Consensus estimate",
        "Reported EPS",
        "Log loss",
        "SUE",
        "Baseline",
        "5-day excess return",
    ):
        assert needed in terms, needed


def test_the_glossary_says_p_beat_is_about_the_earnings_number_and_not_the_stock_move():
    from equity_agents.dashboard_data import GLOSSARY

    meaning = dict(GLOSSARY)["P(beat)"]
    assert "not a forecast of the stock move" in meaning and "not a pick" in meaning


def test_the_readme_table_is_the_glossary():
    """The README table is generated from GLOSSARY. Regenerate it with glossary_markdown() if this fails."""
    from pathlib import Path

    from equity_agents.dashboard_data import glossary_markdown

    readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
    start, end = "<!-- glossary:start -->\n", "\n<!-- glossary:end -->"
    assert start in readme and end in readme
    assert readme.split(start)[1].split(end)[0] == glossary_markdown()
