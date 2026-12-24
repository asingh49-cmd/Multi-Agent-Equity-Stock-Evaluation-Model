"""The larger-universe sample: parsing, the removal rules, the seeded order, and the refusal to redo a fixed draw."""

from __future__ import annotations

import io
import json
import random

import pytest

from equity_agents import cli
from equity_agents.sample import (
    CONSTITUENTS_FILE,
    ORDER_FILE,
    SEED,
    Constituent,
    SampleError,
    draw,
    fetch_and_save,
    load_constituents,
    normalise_ticker,
    parse_constituents,
    sample_etfs,
    save_order,
)

SECTORS = ["Information Technology", "Health Care", "Energy", "Financials", "Real Estate", "Industrials"]


def page(rows: list[tuple[str, str, str, str]]) -> bytes:
    body = "".join(
        f"<tr><td><a>{t}</a></td><td>{n}</td><td>{s}</td><td>{sub}</td><td>x</td></tr>" for t, n, s, sub in rows
    )
    return (
        "<html><body><table id='other'><tr><td>noise</td></tr></table>"
        "<table id='constituents'><tr><th>Symbol</th><th>Security</th><th>GICS Sector</th><th>GICS Sub-Industry</th>"
        f"<th>Headquarters</th></tr>{body}</table></body></html>"
    ).encode()


def big_rows(n: int = 450) -> list[tuple[str, str, str, str]]:
    return [(f"T{i:03d}", f"Company {i}", SECTORS[i % len(SECTORS)], "Sub") for i in range(n)]


class TestParsing:
    def test_reads_only_the_constituents_table_and_normalises_tickers(self):
        rows = big_rows() + [("BF.B", "Brown-Forman", "Consumer Staples", "Distillers")]
        got = {c.ticker: c for c in parse_constituents(page(rows).decode())}
        assert got["BF-B"].sector == "Consumer Staples"
        assert "noise" not in got and got["T000"].company == "Company 0"

    def test_a_page_with_far_too_few_rows_is_an_error_not_a_small_universe(self):
        with pytest.raises(SampleError, match="parsed only"):
            parse_constituents(page(big_rows(20)).decode())

    def test_a_page_without_the_table_is_an_error(self):
        with pytest.raises(SampleError, match="no table"):
            parse_constituents("<html><table id='x'></table></html>")

    def test_ticker_spelling(self):
        assert normalise_ticker(" brk.b ") == "BRK-B"


def cons(*items):
    return [Constituent(t, t, s, "sub") for t, s in items]


class TestRemovalRules:
    def setup_method(self):
        self.items = cons(
            ("AAA", "Information Technology"),
            ("BBB", "Financials"),
            ("CCC", "Real Estate"),
            ("DDD", "Energy"),
            ("EEE", "Health Care"),
            ("FOX", "Communication Services"),
            ("FOXA", "Communication Services"),
            ("GOOG", "Communication Services"),
            ("GOOGL", "Communication Services"),
            ("NOCIK", "Industrials"),
            ("WEIRD", "Made Up Sector"),
        )
        self.ciks = {"AAA": 1, "BBB": 2, "CCC": 3, "DDD": 4, "EEE": 5, "FOX": 6, "FOXA": 6}
        self.ciks |= {"GOOG": 7, "GOOGL": 7, "WEIRD": 9}

    def reasons(self, r):
        return {x["ticker"]: x["reason"] for x in r["removed"]}

    def test_each_rule_removes_what_it_should_with_a_reason(self):
        r = draw(self.items, self.ciks, ["FOXA"])
        why = self.reasons(r)
        assert "Financials" in why["BBB"] and "Real Estate" in why["CCC"]
        assert "already studied" in why["FOXA"]
        assert "already studied" in why["FOX"]  # the other class of a studied company
        assert "no CIK" in why["NOCIK"] and "no sector ETF" in why["WEIRD"]
        assert "same company as GOOG" in why["GOOGL"]
        assert sorted(e["ticker"] for e in r["order"]) == ["AAA", "DDD", "EEE", "GOOG"]
        assert r["eligible"] == 4
        assert len(r["removed"]) + r["eligible"] == len(self.items)  # every name is accounted for exactly once

    def test_each_name_carries_its_etf_and_cik(self):
        r = draw(self.items, self.ciks, ["FOXA"])
        by = {e["ticker"]: e for e in r["order"]}
        assert by["AAA"]["etf"] == "XLK" and by["DDD"]["etf"] == "XLE" and by["GOOG"]["etf"] == "XLC"
        assert by["EEE"]["cik"] == 5


class TestOrder:
    def items(self):
        c = [Constituent(f"T{i:03d}", f"C{i}", "Industrials", "s") for i in range(60)]
        return c, {f"T{i:03d}": i for i in range(60)}

    def test_the_order_is_a_seeded_shuffle_of_the_alphabetical_list(self):
        c, ciks = self.items()
        r = draw(c, ciks, [])
        expect = sorted(ciks)
        random.Random(SEED).shuffle(expect)
        assert [e["ticker"] for e in r["order"]] == expect
        assert [e["ticker"] for e in r["order"]] != sorted(ciks)

    def test_it_does_not_depend_on_the_order_the_list_arrives_in(self):
        c, ciks = self.items()
        a = draw(c, ciks, [])["order"]
        b = draw(list(reversed(c)), ciks, [])["order"]
        assert a == b

    def test_a_different_seed_gives_a_different_order(self):
        c, ciks = self.items()
        assert draw(c, ciks, [], seed=1)["order"] != draw(c, ciks, [], seed=2)["order"]


class TestFilesAreFixed:
    def test_the_list_is_fetched_once_and_hashed(self, tmp_path):
        calls = []

        def get(url):
            calls.append(url)
            return page(big_rows())

        m = fetch_and_save(tmp_path, get)
        assert len(m["raw_page_sha256"]) == 64 and len(m["csv_sha256"]) == 64 and m["constituents"] == 450
        assert len(load_constituents(tmp_path)) == 450
        assert (tmp_path / "raw" / "sp500_page.html").is_file()
        with pytest.raises(SampleError, match="already exists"):
            fetch_and_save(tmp_path, get)
        assert len(calls) == 1

    def test_the_client_name_carries_no_personal_detail(self):
        from equity_agents.sample import CLIENT_NAME

        assert "@" not in CLIENT_NAME

    def test_the_draw_is_not_redone(self, tmp_path):
        r = {"order": [], "removed": []}
        save_order(tmp_path, r)
        with pytest.raises(SampleError, match="not redone"):
            save_order(tmp_path, r)

    def test_etf_lookup_reads_the_saved_order(self, tmp_path):
        r = draw(cons(("AAA", "Energy"), ("BBB", "Utilities")), {"AAA": 1, "BBB": 2}, [])
        save_order(tmp_path, r)
        assert sample_etfs(tmp_path) == {"AAA": "XLE", "BBB": "XLU"}


class FakeEdgar:
    def __init__(self, ciks):
        self.ciks = ciks

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def ticker_map(self):
        return self.ciks


class TestCli:
    def run(self, tmp_path, rows=None):
        rows = rows or big_rows()
        ciks = {r[0]: i + 1 for i, r in enumerate(rows)}
        d = cli.Deps(edgar=lambda: FakeEdgar(ciks), page=lambda url: page(rows))
        out = io.StringIO()
        return cli.main(["universe", "draw", "--data-dir", str(tmp_path)], deps=d, out=out), out.getvalue()

    def test_draw_writes_the_list_the_manifest_and_the_order(self, tmp_path):
        code, text = self.run(tmp_path)
        assert code == cli.EXIT_OK
        u = tmp_path / "universe"
        for name in (CONSTITUENTS_FILE, "sp500_manifest.json", ORDER_FILE):
            assert (u / name).is_file()
        assert "fetched the constituent list once" in text and "removed:" in text
        order = json.loads((u / ORDER_FILE).read_text())
        assert order["seed"] == SEED and order["eligible"] == len(order["order"])

    def test_a_second_draw_is_refused(self, tmp_path):
        assert self.run(tmp_path)[0] == cli.EXIT_OK
        code, _ = self.run(tmp_path)
        assert code == cli.EXIT_USAGE
