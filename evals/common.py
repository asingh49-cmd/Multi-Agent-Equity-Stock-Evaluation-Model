"""Shared pieces for the eval drivers: pinned fixtures, gold files, and a budgeted run setup.

The drivers read only the committed fixtures, so the filing text never depends on EDGAR or on the cleaner's current
output. They do call Gemini, so they need ``GEMINI_API_KEY`` and the ``MODEL_*`` ids in ``.env`` and they spend money
(every driver prints its cost and stops at ``--cap``).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from equity_agents.citations import numbers_in
from equity_agents.config import load_env
from equity_agents.llm import BudgetedClient, GeminiClient, JudgeModels, LLMClient, Models
from equity_agents.pricing import BudgetGuard, price_is_unverified

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
GOLD = HERE / "gold"
RESULTS = Path("data") / "evals"  # gitignored; every driver writes its raw output here


@dataclass(frozen=True)
class Fixture:
    name: str
    ticker: str
    form: str
    accession: str
    url: str
    text: str
    published_at: datetime
    retrieved_at: datetime

    def filing_meta(self) -> dict:
        return {
            "accession": self.accession,
            "form": self.form,
            "url": self.url,
            "text": self.text,
            "published_at": self.published_at,
            "retrieved_at": self.retrieved_at,
        }

    def brief_state(self) -> dict:
        return {
            "ticker": self.ticker,
            "accession": self.accession,
            "form": self.form,
            "source_url": self.url,
            "text": self.text,
            "published_at": self.published_at,
            "retrieved_at": self.retrieved_at,
        }


def fixture(name: str) -> Fixture:
    """Load a pinned fixture and check it against its recorded hash, so a silently edited file cannot score."""
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    m = manifest[name]
    raw = (FIXTURES / m["file"]).read_bytes()
    data = gzip.decompress(raw) if m["file"].endswith(".gz") else raw
    if hashlib.sha256(data).hexdigest() != m["text_sha256"]:
        raise SystemExit(f"fixture {name} does not match its recorded hash; run evals/pin_fixtures.py --refresh")
    return Fixture(
        name=name,
        ticker=m["ticker"],
        form=m["form"],
        accession=m["accession"],
        url=m["url"],
        text=data.decode("utf-8"),
        published_at=datetime.fromisoformat(m["published_at"]),
        retrieved_at=datetime.fromisoformat(m["retrieved_at"]),
    )


def gold(name: str) -> dict:
    return json.loads((GOLD / f"{name}.json").read_text(encoding="utf-8"))


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def require_quotes_present(label: str, text: str, quotes: list[str]) -> None:
    """Stop if a gold quote is not in the fixture, so a stale label cannot quietly score as a miss."""
    flat = squash(text)
    missing = [q for q in quotes if squash(q) not in flat]
    if missing:
        raise SystemExit(f"{label}: {len(missing)} gold quote(s) are not in the pinned text, e.g. {missing[0][:80]!r}")


@dataclass
class Run:
    models: Models
    judge: JudgeModels | None
    guard: BudgetGuard
    client: BudgetedClient

    def cost_line(self, used: list[str]) -> str:
        tokens_in = sum(r.input_tokens for r in self.client.log)
        tokens_out = sum(r.output_tokens for r in self.client.log)
        note = " (some prices unverified: an estimate)" if any(price_is_unverified(m) for m in used if m) else ""
        routed = sorted(
            {f"{r.model}->{r.served_model}" for r in self.client.log if r.served_model and r.served_model != r.model}
        )
        extra = f"; routed: {', '.join(routed)}" if routed else ""
        return (
            f"cost ${self.guard.spent_usd:.4f} of ${self.guard.cap_usd:.2f} cap, {self.guard.calls} calls, "
            f"{tokens_in:,} in / {tokens_out:,} out tokens{note}{extra}"
        )


def start(cap: float, *, need_judge: bool = False, raw: LLMClient | None = None) -> Run:
    """Load ``.env``, validate the model ids against the key, and return a budgeted client."""
    load_env()
    models = Models.from_env()
    judge = JudgeModels.from_env()
    if need_judge and judge is None:
        raise SystemExit("this eval needs MODEL_JUDGE and MODEL_JUDGE_BULK in .env")
    gem = raw or GeminiClient()
    if isinstance(gem, GeminiClient):
        gem.validate(models, judge)
    guard = BudgetGuard(cap)
    return Run(models, judge, guard, BudgetedClient(gem, guard))


def fact_covered(fact: dict, claims: list[dict]) -> bool:
    """True when one claim's text plus quote holds every listed number and keyword of a gold fact."""
    need_nums, need_words = set(fact["numbers"]), fact["keywords"]
    for c in claims:
        blob = f"{c['claim']} {c['quote']}"
        if need_nums <= numbers_in(blob) and all(w in blob.lower() for w in need_words):
            return True
    return False


def figures_present(figures: dict[str, str], claims: list[dict]) -> dict[str, bool]:
    """For each named headline figure, whether its digits appear in any verified claim's text or quote."""
    seen: set[str] = set()
    for c in claims:
        seen |= numbers_in(f"{c['claim']} {c['quote']}")
    return {name: digits in seen for name, digits in figures.items()}


def judge_scores(items: list[dict], verdicts: dict[int, dict]) -> dict:
    """Caught flaws, false alarms and unjudged items for one judge run. ``verdicts`` is keyed by item position."""
    flawed = {i for i, it in enumerate(items) if it["truth"] == "flawed"}
    flagged = {i for i, v in verdicts.items() if v["verdict"] != "supported"}
    return {
        "flawed": len(flawed),
        "caught": len(flagged & flawed),
        "faithful": len(items) - len(flawed),
        "false_alarms": len(flagged - flawed),
        "not_judged": len(items) - len(verdicts),
        "missed": [items[i]["name"] for i in sorted(flawed - flagged)],
        "false_alarm_names": [items[i]["name"] for i in sorted(flagged - flawed)],
    }


def save_result(name: str, payload: dict) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{name}.json"
    path.write_text(json.dumps(payload, indent=2, default=str, ensure_ascii=False), encoding="utf-8")
    return path


def argv_cap(argv: list[str], default: float) -> float:
    """Tiny flag parser so each driver stays a plain script: ``--cap 2``."""
    if "--cap" in argv:
        return float(argv[argv.index("--cap") + 1])
    return default


if __name__ == "__main__":  # pragma: no cover
    sys.exit("import this module from a driver")
