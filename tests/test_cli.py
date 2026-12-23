import io
import json
from datetime import UTC, datetime

import pytest
from fakes import FakeClient

from equity_agents import cli
from equity_agents.edgar import Filing

SECRET = "sekret-key-do-not-print-123"
ENV = {
    "GEMINI_API_KEY": SECRET,
    "SEC_USER_AGENT": "Test Person test.person@university.edu",
    "MODEL_ORCHESTRATOR": "gemini-4-carbon",
    "MODEL_SUBAGENT": "gemini-3.8-flash",
    "MODEL_ROUTER": "gemini-3.5-flash-lite",
}
JUDGE_ENV = {"MODEL_JUDGE": "gemini-3.5-flash", "MODEL_JUDGE_BULK": "gemini-helium"}
ALL_NAMES = [*ENV, *JUDGE_ENV, "LLM_COST_CAP_USD", "TRACE_CONTENT", "PHOENIX_TRACES_ENDPOINT"]

QUOTE = "Revenue was approximately $288 million, below guidance."
HTML = f"<html><body><p>{QUOTE}</p></body></html>".encode()
CLAIM = {"kind": "sourced", "claim": "Revenue was about $288 million", "section": "", "quote": QUOTE}


@pytest.fixture
def env(monkeypatch):
    for n in ALL_NAMES:
        monkeypatch.delenv(n, raising=False)

    def setter(**extra):
        for k, v in {**ENV, **extra}.items():
            monkeypatch.setenv(k, v)

    return setter


def filing(acc, form="8-K", items="2.02,9.01", day="2026-12-17"):
    return Filing(
        cik=1,
        accession=acc,
        form=form,
        filing_date=day,
        accepted_at=datetime.fromisoformat(f"{day}T21:06:00+00:00").astimezone(UTC),
        primary_document="doc.htm",
        items=items,
    )


class FakeEdgar:
    def __init__(self, filings, tickers=None, docs=None):
        self._filings = filings
        self._tickers = tickers or {"PRGS": 1}
        self._docs = docs or {}  # accession -> html bytes; anything else gets the default document

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def ticker_map(self):
        return self._tickers

    def filings(self, cik, forms=None):
        return self._filings

    def get_json(self, url):
        return {"directory": {"item": [{"name": "doc.htm"}]}}

    def get_bytes(self, url):
        for acc, html in self._docs.items():
            if acc.replace("-", "") in url:
                return html
        return HTML


def deps(filings, responses=(), tickers=None, docs=None):
    fake = FakeClient(list(responses))
    return cli.Deps(edgar=lambda: FakeEdgar(filings, tickers, docs), llm=lambda models, judge: fake), fake


def run(argv, d, tmp_path):
    out = io.StringIO()
    code = cli.main([*argv, "--data-dir", str(tmp_path)] if argv[0] != "check" else argv, deps=d, out=out)
    return code, out.getvalue()


BRIEF_REPLY = {"claims": [CLAIM], "guidance": {"items": []}}


# --- check --------------------------------------------------------------------------------------------------


def test_check_lists_names_and_never_prints_a_value(env):
    env()
    out = io.StringIO()
    assert cli.main(["check"], deps=cli.Deps(), out=out) == cli.EXIT_OK
    text = out.getvalue()
    assert "GEMINI_API_KEY" in text and SECRET not in text and "test.person@university.edu" not in text


def test_check_reports_every_missing_required_setting(env):
    out = io.StringIO()
    assert cli.main(["check"], deps=cli.Deps(), out=out) == cli.EXIT_USAGE
    assert out.getvalue().count("MISSING") == len(cli.REQUIRED_ENV)


def test_check_rejects_a_placeholder_contact_and_half_a_judge_pair(env):
    env(SEC_USER_AGENT="Your Name you@example.com", MODEL_JUDGE="gemini-3.5-flash")
    out = io.StringIO()
    assert cli.main(["check"], deps=cli.Deps(), out=out) == cli.EXIT_USAGE
    assert "placeholder" in out.getvalue() and "both MODEL_JUDGE and MODEL_JUDGE_BULK" in out.getvalue()


def test_check_live_validates_model_ids_through_the_injected_client(env):
    env(**JUDGE_ENV)
    seen = []
    d = cli.Deps(llm=lambda models, judge: seen.append((models, judge)))
    out = io.StringIO()
    assert cli.main(["check", "--live"], deps=d, out=out) == cli.EXIT_OK
    assert seen[0][1].simple == "gemini-3.5-flash" and "available to this key" in out.getvalue()


# --- selecting filings --------------------------------------------------------------------------------------


def test_latest_means_the_newest_8k_with_item_2_02():
    fs = [filing("A", items="5.02"), filing("B", items="2.02,9.01"), filing("C", items="2.02")]
    assert cli.pick_brief_filing(fs, None).accession == "B"


def test_an_explicit_accession_is_used_and_an_unknown_one_is_refused():
    fs = [filing("A", items="5.02"), filing("B")]
    assert cli.pick_brief_filing(fs, "A").accession == "A"
    with pytest.raises(cli.CliError, match="not among"):
        cli.pick_brief_filing(fs, "ZZZ")


def test_a_foreign_filer_must_pass_an_accession():
    with pytest.raises(cli.CliError, match="pass --accession"):
        cli.pick_brief_filing([filing("A", form="6-K", items="")], None)


def test_the_10k_pair_defaults_to_the_two_newest_and_needs_both_flags_or_neither():
    fs = [filing("N", form="10-K"), filing("O", form="10-K"), filing("X", form="10-K")]
    assert [f.accession for f in cli.pick_10k_pair(fs, None, None)] == ["N", "O"]
    assert [f.accession for f in cli.pick_10k_pair(fs, "X", "O")] == ["X", "O"]
    with pytest.raises(cli.CliError, match="both"):
        cli.pick_10k_pair(fs, "N", None)


# --- brief --------------------------------------------------------------------------------------------------


def test_brief_prints_claims_and_the_cost_against_the_cap(env, tmp_path):
    env()
    d, fake = deps([filing("A")], [BRIEF_REPLY])
    code, text = run(["brief", "--ticker", "prgs", "--runs", "1", "--cap", "2"], d, tmp_path)
    assert code == cli.EXIT_OK
    assert "Revenue was about $288 million" in text and "of the $2.00 cap" in text and "1 model calls" in text
    assert SECRET not in text


def test_brief_writes_the_full_json_when_asked(env, tmp_path):
    env()
    d, _ = deps([filing("A")], [BRIEF_REPLY])
    target = tmp_path / "out" / "brief.json"
    code, _ = run(["brief", "--ticker", "PRGS", "--runs", "1", "--out", str(target)], d, tmp_path)
    saved = json.loads(target.read_text())
    assert code == 0 and saved["accession"] == "A" and saved["claims"][0]["source_id"] == "A"


def test_judge_flag_runs_the_judge_and_reports_its_unverified_price(env, tmp_path):
    env(**JUDGE_ENV)
    verdict = {"verdicts": [{"index": 0, "verdict": "partial", "reason": "drops the word approximately"}]}
    d, fake = deps([filing("A")], [BRIEF_REPLY, verdict])
    code, text = run(["brief", "--ticker", "PRGS", "--runs", "1", "--judge"], d, tmp_path)
    assert code == cli.EXIT_OK and "1 flagged for review" in text and "drops the word approximately" in text
    assert "no confirmed price for gemini-3.5-flash" in text


def test_judge_flag_without_judge_models_is_a_usage_error(env, tmp_path, capsys):
    env()
    d, _ = deps([filing("A")])
    code, _ = run(["brief", "--ticker", "PRGS", "--judge"], d, tmp_path)
    assert code == cli.EXIT_USAGE and "MODEL_JUDGE" in capsys.readouterr().err


def test_a_run_stopped_by_the_cap_exits_with_the_incomplete_code(env, tmp_path):
    env()
    d, _ = deps([filing("A")], [BRIEF_REPLY])
    code, text = run(["brief", "--ticker", "PRGS", "--runs", "1", "--cap", "0.000001"], d, tmp_path)
    assert code == cli.EXIT_INCOMPLETE and "budget" in text


def test_unknown_ticker_and_bad_cap_are_clean_errors(env, tmp_path, capsys):
    env()
    d, _ = deps([filing("A")], tickers={"MSFT": 2})
    assert run(["brief", "--ticker", "PRGS"], d, tmp_path)[0] == cli.EXIT_USAGE
    assert "not in the SEC's ticker list" in capsys.readouterr().err
    assert run(["brief", "--ticker", "MSFT", "--cap", "-1"], d, tmp_path)[0] == cli.EXIT_USAGE


def test_missing_model_settings_are_named(env, tmp_path, capsys):
    env(MODEL_SUBAGENT="")
    d, _ = deps([filing("A")])
    assert run(["brief", "--ticker", "PRGS"], d, tmp_path)[0] == cli.EXIT_USAGE
    assert "MODEL_SUBAGENT" in capsys.readouterr().err


# --- diff ---------------------------------------------------------------------------------------------------


def tenk(*paragraphs):
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    head, tail = "<p>Item 1A. Risk Factors</p>", "<p>Item 1B. Unresolved Staff Comments</p>"
    return f"<html><body>{head}{body}{tail}</body></html>".encode()


KEEP = "We depend on a small number of large customers for most of our revenue and could lose any of them."
NEW_RISK = "A pending acquisition may not close on the expected timeline and could require us to pay a termination fee."


def test_diff_compares_two_10ks_and_reports_every_change_and_the_cost(env, tmp_path):
    env()
    fs = [filing("0000000001-26-000002", form="10-K", items=""), filing("0000000001-26-000001", form="10-K", items="")]
    docs = {fs[0].accession: tenk(KEEP, NEW_RISK), fs[1].accession: tenk(KEEP)}
    claim = {
        "change": "added",
        "claim": "A new risk says a pending acquisition may not close on time.",
        "quote": "may not close on the expected timeline",
        "old_quote": "",
        "significance": "high",
        "changes": [1],
    }
    d, fake = deps(fs, [{"claims": [claim], "skipped": []}], docs=docs)
    target = tmp_path / "diff.json"
    code, text = run(["diff", "--ticker", "PRGS", "--out", str(target)], d, tmp_path)
    assert code == cli.EXIT_OK and "described: 1 of 1" in text and "of the $5.00 cap" in text
    saved = json.loads(target.read_text())
    assert saved["new_accession"] == fs[0].accession and saved["claims"][0]["cites"] == "new"


def test_diff_with_no_item_1a_is_reported_as_a_problem_and_exits_incomplete(env, tmp_path):
    env()
    fs = [filing("NEW", form="10-K", items=""), filing("OLD", form="10-K", items="")]
    d, fake = deps(fs, [])
    code, text = run(["diff", "--ticker", "PRGS"], d, tmp_path)
    assert code == cli.EXIT_INCOMPLETE and "risk factor section not found" in text and fake.calls == []
