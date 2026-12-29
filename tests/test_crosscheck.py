"""The Alpha Vantage spot check: a seeded draw, a field-by-field comparison, a quota ledger, and no leaked key."""

from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime, timedelta

import pytest

from equity_agents import cli
from equity_agents import crosscheck as xc

NOW = datetime(2026, 12, 28, 15, 0, tzinfo=UTC)
SINCE = date(2024, 1, 1)


def yrow(day: str, estimate, reported):
    return {"at": f"{day}T21:00:00+00:00", "estimate": estimate, "reported": reported, "surprise_pct": None}


def av_payload(*rows):
    """rows: (reportedDate, reportedEPS, estimatedEPS) as Alpha Vantage sends them: strings."""
    return {
        "symbol": "X",
        "annualEarnings": [],
        "quarterlyEarnings": [
            {"fiscalDateEnding": d, "reportedDate": d, "reportedEPS": r, "estimatedEPS": e} for d, r, e in rows
        ],
    }


# two Yahoo versions of the same history: the second differs on one released quarter (like AEE 2026-02-11)
NORMAL = {
    "AAA": [yrow("2027-02-10", 0.66, None), yrow("2026-02-11", 0.77, 0.78), yrow("2025-11-05", 2.1, 2.17)],
    "BBB": [yrow("2026-02-11", 1.0, 1.1)],
    "CCC": [yrow("2026-02-11", 1.0, 1.1)],
}
ALTERNATE = {
    "AAA": [yrow("2027-02-10", 0.66, None), yrow("2026-02-11", 0.69, 0.92), yrow("2025-11-05", 2.1, 2.17)],
    "BBB": [yrow("2026-02-11", 1.0, 1.1)],
    "CCC": [yrow("2026-02-11", 1.0, 1.1)],
}


class TestParse:
    def test_numbers_come_back_as_floats_and_none_is_missing(self):
        rows = xc.parse_earnings(av_payload(("2026-02-11", "0.78", "0.77"), ("2025-11-05", "None", "2.1")))
        assert rows[0] == {"date": date(2026, 2, 11), "reported": 0.78, "estimate": 0.77}
        assert rows[1]["reported"] is None and rows[1]["estimate"] == 2.1

    def test_a_vendor_message_is_a_refusal_and_not_no_data(self):
        with pytest.raises(xc.VendorRefused, match="25 requests"):
            xc.parse_earnings({"Information": "You have reached 25 requests per day"})
        with pytest.raises(xc.VendorRefused):
            xc.parse_earnings({"Note": "slow down"})

    def test_an_unknown_symbol_is_no_data_not_an_error(self):
        assert xc.parse_earnings({}) == []

    def test_an_error_message_is_an_error(self):
        with pytest.raises(xc.CrosscheckError, match="Invalid API call"):
            xc.parse_earnings({"Error Message": "Invalid API call"})


class TestDraw:
    UNIVERSE = [f"T{i:03d}" for i in range(100)]

    def test_the_same_seed_gives_the_same_draw_and_a_different_seed_a_different_one(self):
        changed = self.UNIVERSE[:30]
        a = xc.draw_sample(self.UNIVERSE, changed, n=20, seed=1)
        assert a == xc.draw_sample(self.UNIVERSE, changed, n=20, seed=1)
        assert a["names"] != xc.draw_sample(self.UNIVERSE, changed, n=20, seed=2)["names"]

    def test_about_half_come_from_the_disagreeing_names_with_no_duplicates(self):
        d = xc.draw_sample(self.UNIVERSE, self.UNIVERSE[:30], n=20, seed=1)
        assert len(d["names"]) == len(set(d["names"])) == 20
        assert len(d["from_disagreeing"]) == 10 and set(d["from_disagreeing"]) <= set(self.UNIVERSE[:30])
        assert not set(d["from_rest"]) & set(self.UNIVERSE[:30])

    def test_with_few_disagreeing_names_it_takes_them_all_and_fills_from_the_rest(self):
        d = xc.draw_sample(self.UNIVERSE, self.UNIVERSE[:3], n=20, seed=1)
        assert set(self.UNIVERSE[:3]) == set(d["from_disagreeing"]) and len(d["names"]) == 20

    def test_with_none_disagreeing_it_draws_from_the_universe(self):
        d = xc.draw_sample(self.UNIVERSE, [], n=5, seed=1)
        assert len(d["names"]) == 5 and d["from_disagreeing"] == []

    @pytest.mark.parametrize("n", [0, 26])
    def test_a_sample_outside_the_daily_quota_is_refused(self, n):
        with pytest.raises(xc.CrosscheckError, match="between 1 and 25"):
            xc.draw_sample(self.UNIVERSE, [], n=n)

    def test_changed_names_looks_only_at_released_quarters_since_the_date(self):
        assert xc.changed_names(NORMAL, ALTERNATE, SINCE) == {"AAA"}
        assert xc.changed_names(NORMAL, ALTERNATE, date(2026, 6, 1)) == set()  # the differing quarter is older
        moved_upcoming = {**NORMAL, "BBB": [yrow("2027-03-01", 5.0, None), *NORMAL["BBB"]]}
        assert xc.changed_names(NORMAL, moved_upcoming, SINCE) == set()  # an upcoming row has no reported figure


class TestCompare:
    def test_the_band_is_two_cents_inclusive(self):
        rows = xc.parse_earnings(av_payload(("2026-02-11", "0.80", "0.75")))
        m = xc.match_quarters([yrow("2026-02-11", 0.77, 0.78)], rows, SINCE)
        assert m["pairs"][0]["reported_agrees"] is True and m["pairs"][0]["estimate_agrees"] is True
        far = xc.match_quarters([yrow("2026-02-11", 0.77, 0.83)], rows, SINCE)
        assert far["pairs"][0]["reported_agrees"] is False

    def test_rows_match_on_the_nearest_date_within_three_days_and_otherwise_count_as_unmatched(self):
        rows = xc.parse_earnings(av_payload(("2026-02-13", "0.78", "0.77")))
        assert len(xc.match_quarters([yrow("2026-02-11", 0.77, 0.78)], rows, SINCE)["pairs"]) == 1
        late = xc.parse_earnings(av_payload(("2026-02-20", "0.78", "0.77")))
        m = xc.match_quarters([yrow("2026-02-11", 0.77, 0.78)], late, SINCE)
        assert m["pairs"] == [] and m["unmatched"] == 1

    def test_a_missing_figure_is_not_counted_either_way(self):
        rows = xc.parse_earnings(av_payload(("2026-02-11", "None", "0.77")))
        p = xc.match_quarters([yrow("2026-02-11", 0.77, 0.78)], rows, SINCE)["pairs"][0]
        assert p["reported_agrees"] is None and p["estimate_agrees"] is True

    def test_upcoming_and_old_rows_are_left_out(self):
        rows = xc.parse_earnings(av_payload(("2026-02-11", "0.78", "0.77"), ("2020-02-11", "1.0", "1.0")))
        m = xc.match_quarters([yrow("2027-02-10", 0.66, None), yrow("2020-02-11", 1.0, 1.0)], rows, SINCE)
        assert m["pairs"] == [] and m["unmatched"] == 0

    def test_where_the_pulls_differ_the_one_that_agrees_with_alpha_vantage_is_counted(self):
        av = {"AAA": xc.parse_earnings(av_payload(("2026-02-11", "0.78", "0.77"), ("2025-11-05", "2.17", "2.1")))}
        d = xc.discriminate({"normal": NORMAL, "alternate": ALTERNATE}, av, SINCE)
        assert d == {"quarters_where_pulls_differ": 1, "closer_to": {"normal": 1, "alternate": 0, "neither": 0}}

    def test_when_neither_pull_agrees_the_quarter_goes_to_neither(self):
        av = {"AAA": xc.parse_earnings(av_payload(("2026-02-11", "3.00", "3.00")))}
        d = xc.discriminate({"normal": NORMAL, "alternate": ALTERNATE}, av, SINCE)
        assert d["closer_to"] == {"normal": 0, "alternate": 0, "neither": 1}


class TestRun:
    def sample(self, names):
        return {
            "seed": 1,
            "n": len(names),
            "universe": 3,
            "disagreeing_names": 1,
            "names": names,
            "from_disagreeing": names[:1],
            "from_rest": names[1:],
        }

    def test_it_fetches_each_name_once_and_tallies_each_pull(self):
        calls = []

        def fetch(sym):
            calls.append(sym)
            return av_payload(("2026-02-11", "0.78", "0.77"), ("2025-11-05", "2.17", "2.1")) if sym == "AAA" else {}

        rep = xc.run_crosscheck(
            {"normal": NORMAL, "alternate": ALTERNATE}, self.sample(["AAA", "BBB"]), fetch, SINCE, pause=0
        )
        assert calls == ["AAA", "BBB"] and rep["no_data"] == ["BBB"] and rep["complete"] is True
        assert rep["per_pull"]["normal"]["reported_agree"] == 2 and rep["per_pull"]["alternate"]["reported_agree"] == 1
        assert rep["discrimination"]["closer_to"]["normal"] == 1

    def test_it_stops_at_the_first_refusal_and_keeps_what_it_has(self):
        calls = []

        def fetch(sym):
            calls.append(sym)
            if sym == "BBB":
                return {"Information": "25 requests per day reached"}
            return av_payload(("2026-02-11", "0.78", "0.77"))

        rep = xc.run_crosscheck({"normal": NORMAL}, self.sample(["AAA", "BBB", "CCC"]), fetch, SINCE, pause=0)
        assert calls == ["AAA", "BBB"], "no request is made after a refusal"
        assert rep["complete"] is False and "25 requests" in rep["refused"] and rep["fetched"] == 1
        assert any("STOPPED" in line for line in xc.format_report(rep))

    def test_a_failed_name_is_recorded_and_the_rest_continue(self):
        def fetch(sym):
            if sym == "AAA":
                raise xc.CrosscheckError("the request for AAA failed (ConnectError)")
            return av_payload(("2026-02-11", "1.10", "1.00"))

        rep = xc.run_crosscheck({"normal": NORMAL}, self.sample(["AAA", "BBB"]), fetch, SINCE, pause=0)
        assert "AAA" in rep["errors"] and rep["fetched"] == 1 and rep["complete"] is False

    def test_it_pauses_between_requests_but_not_before_the_first(self):
        slept = []
        xc.run_crosscheck(
            {"normal": NORMAL}, self.sample(["AAA", "BBB", "CCC"]), lambda s: {}, SINCE, pause=1.5, sleep=slept.append
        )
        assert slept == [1.5, 1.5]


class TestKeySafety:
    KEY = "SECRETKEY123456"

    def test_a_failed_request_never_puts_the_key_or_the_url_in_the_message(self):
        def boom(url, params, timeout):
            raise RuntimeError(f"connection to {url}?apikey={params['apikey']} failed")

        with pytest.raises(xc.CrosscheckError) as e:
            xc.http_fetch(self.KEY, get=boom)("AEE")
        assert self.KEY not in str(e.value) and "alphavantage" not in str(e.value) and "RuntimeError" in str(e.value)

    def test_the_key_is_sent_as_a_parameter_and_a_non_200_names_only_the_status(self):
        seen = {}

        class R:
            status_code = 500

        def get(url, params, timeout):
            seen.update(params)
            return R()

        with pytest.raises(xc.CrosscheckError, match="HTTP 500"):
            xc.http_fetch(self.KEY, get=get)("AEE")
        assert seen == {"function": "EARNINGS", "symbol": "AEE", "apikey": self.KEY}


class TestLedger:
    def test_it_counts_the_last_24_hours_not_a_calendar_day(self, tmp_path):
        t0 = datetime(2026, 12, 28, 23, 50, tzinfo=UTC)
        assert xc.ledger_used(tmp_path, t0) == 0
        xc.ledger_add(tmp_path, t0, 3)
        xc.ledger_add(tmp_path, t0 + timedelta(minutes=5), 2)
        assert xc.ledger_used(tmp_path, t0 + timedelta(minutes=20)) == 5  # past UTC midnight, still the same window
        assert xc.ledger_used(tmp_path, t0 + timedelta(hours=23, minutes=55)) == 5
        assert xc.ledger_used(tmp_path, t0 + timedelta(hours=24, minutes=2)) == 2  # the first three have aged out
        assert xc.ledger_used(tmp_path, t0 + timedelta(hours=24, minutes=10)) == 0

    def test_an_old_format_file_is_read_as_empty_rather_than_crashing(self, tmp_path):
        (tmp_path / "ledger.json").write_text('{"2026-12-29": 20}')
        assert xc.ledger_used(tmp_path, NOW) == 0


def write_pull(root, name, data):
    d = root / "consensus" / "live"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(json.dumps(data), encoding="utf-8")
    return d / name


class TestCommand:
    def run(self, tmp_path, *argv, fetch=None):
        out = io.StringIO()
        code = cli.main(
            ["crosscheck", "--data-dir", str(tmp_path), *argv],
            deps=cli.Deps(alphavantage=fetch, now=lambda: NOW),
            out=out,
        )
        return code, out.getvalue()

    def pulls(self, tmp_path):
        a = write_pull(tmp_path, "pull_20261228T033200Z.json", NORMAL)
        b = write_pull(tmp_path, "pull_20261228T032528Z.json", ALTERNATE)
        return ["--pull", str(a), "--pull", str(b)]

    def test_a_dry_run_shows_the_draw_and_makes_no_request(self, tmp_path):
        calls = []
        code, text = self.run(tmp_path, *self.pulls(tmp_path), "--n", "2", "--dry-run", fetch=calls.append)
        assert code == 0 and calls == [] and "dry run: no request was made" in text
        assert "names: " in text and "1 of them drawn" in text
        assert xc.ledger_used(tmp_path / "crosscheck", NOW) == 0

    def test_a_real_run_reports_saves_locally_and_counts_the_requests(self, tmp_path):
        def fetch(sym):
            return av_payload(("2026-02-11", "0.78", "0.77"), ("2025-11-05", "2.17", "2.1"))

        code, text = self.run(tmp_path, *self.pulls(tmp_path), "--n", "3", fetch=fetch)
        assert code == 0
        assert "crosscheck: Alpha Vantage spot check of 3 of 3 sampled names" in text
        assert "pull_20261228T033200Z" in text and "nothing in the forward log was changed" in text
        assert xc.ledger_used(tmp_path / "crosscheck", NOW) == 3
        saved = list((tmp_path / "crosscheck").glob("crosscheck_*.json"))
        assert len(saved) == 1 and len(list((tmp_path / "crosscheck" / "raw").glob("*/*.json"))) == 3

    def test_the_ledger_refuses_a_run_that_would_pass_the_daily_quota(self, tmp_path, capsys):
        xc.ledger_add(tmp_path / "crosscheck", NOW - timedelta(hours=3), 23)
        code, _ = self.run(tmp_path, *self.pulls(tmp_path), "--n", "3", fetch=lambda s: {})
        assert code != 0 and "would pass the 25 a day" in capsys.readouterr().err

    def test_a_refusal_midway_exits_incomplete_and_still_saves_a_report(self, tmp_path):
        def fetch(sym):
            return {"Information": "limit reached"}

        code, text = self.run(tmp_path, *self.pulls(tmp_path), "--n", "3", fetch=fetch)
        assert code == cli.EXIT_INCOMPLETE and "STOPPED" in text
        assert len(list((tmp_path / "crosscheck").glob("crosscheck_*.json"))) == 1

    def test_the_report_never_edits_the_pulls_or_the_log(self, tmp_path):
        args = self.pulls(tmp_path)
        before = {p.name: p.read_bytes() for p in (tmp_path / "consensus" / "live").glob("*.json")}
        self.run(tmp_path, *args, "--n", "3", fetch=lambda s: av_payload(("2026-02-11", "0.78", "0.77")))
        assert before == {p.name: p.read_bytes() for p in (tmp_path / "consensus" / "live").glob("*.json")}
        assert not (tmp_path / "forward_log").exists()

    def test_with_no_saved_pull_it_says_what_to_run(self, tmp_path, capsys):
        code, _ = self.run(tmp_path, "--dry-run")
        assert code != 0 and "no saved Yahoo pull" in capsys.readouterr().err

    def test_a_missing_key_is_named_but_never_a_value(self, tmp_path, capsys, monkeypatch):
        monkeypatch.delenv("ALPHA_VANTAGE_API_KEY", raising=False)
        out = io.StringIO()
        code = cli.main(
            ["crosscheck", "--data-dir", str(tmp_path), *self.pulls(tmp_path), "--n", "2"],
            deps=cli.Deps(now=lambda: NOW),
            out=out,
        )
        assert code != 0 and "ALPHA_VANTAGE_API_KEY is not set" in capsys.readouterr().err

    def test_a_bad_since_date_is_a_usage_error(self, tmp_path, capsys):
        code, _ = self.run(tmp_path, *self.pulls(tmp_path), "--since", "last year", "--dry-run")
        assert code != 0 and "--since must be a date" in capsys.readouterr().err
