"""The spotlight-news workflow's safety properties, read from the YAML so a later edit cannot quietly remove them."""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"


def load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def wf() -> dict:
    return load("spotlight-news.yml")


def steps(wf: dict) -> list[dict]:
    (job,) = wf["jobs"].values()
    return job["steps"]


def triggers(wf: dict) -> dict:
    return wf.get("on") or wf[True]  # YAML 1.1 reads a bare `on` as the boolean True


def test_a_manual_run_is_a_dry_run_unless_the_box_is_unticked(wf):
    dispatch = triggers(wf)["workflow_dispatch"]["inputs"]["dry_run"]
    assert dispatch["type"] == "boolean" and dispatch["default"] is True


def test_a_scheduled_run_is_live_only_when_the_repository_variable_says_so(wf):
    live = wf["jobs"]["run"]["env"]["LIVE"]
    assert "vars.SPOTLIGHT_NEWS_LIVE == 'true'" in live and "github.event_name == 'schedule'" in live
    assert "inputs.dry_run == false" in live and "github.event_name == 'workflow_dispatch'" in live
    assert "schedule" in triggers(wf)


def test_nothing_runs_on_a_pull_request_or_from_a_fork(wf):
    assert set(triggers(wf)) == {"schedule", "workflow_dispatch"}


def test_it_asks_for_no_more_permission_than_a_branch_a_pull_request_and_starting_ci(wf):
    # actions: write is only for starting ci on the review branch (see the test below)
    assert wf["permissions"] == {"contents": "write", "pull-requests": "write", "actions": "write"}


def test_it_never_pushes_to_main(wf):
    for s in steps(wf):
        run = s.get("run", "")
        assert "HEAD:main" not in run and "origin main" not in run and "refs/heads/main" not in run, s.get("name")
    publish = next(s for s in steps(wf) if s.get("name") == "Open a pull request for review")
    assert 'git push --force origin "HEAD:refs/heads/$BRANCH"' in publish["run"]
    assert wf["jobs"]["run"]["env"]["BRANCH"] == "spotlight-news"
    assert "gh pr create" in publish["run"] and "--base main" in publish["run"]


def test_secrets_are_only_in_live_steps_and_never_in_a_script_body(wf):
    for s in steps(wf):
        assert "secrets." not in s.get("run", ""), s.get("name")
        env_text = str(s.get("env", {}))
        if "secrets." in env_text:
            assert s.get("if") == "env.LIVE == 'true'", s.get("name")


def test_a_dry_run_step_needs_no_keys_and_calls_nothing(wf):
    dry = next(s for s in steps(wf) if s.get("name") == "Dry run")
    assert dry["if"] == "env.LIVE != 'true'" and "--dry-run" in dry["run"]
    assert "env" not in dry


def test_a_live_run_stops_and_names_what_is_missing_before_calling_anything(wf):
    check = next(s for s in steps(wf) if s.get("name") == "Check the settings a live run needs")
    for name in ("TAVILY_API_KEY", "GEMINI_API_KEY", "MODEL_SUBAGENT", "MODEL_JUDGE", "MODEL_JUDGE_BULK"):
        assert name in check["run"]
    assert "exit 1" in check["run"]
    order = [s.get("name") for s in steps(wf)]
    assert order.index("Check the settings a live run needs") < order.index("Look up the news")


def test_the_live_run_is_capped_judged_and_writes_a_review_sheet(wf):
    live = next(s for s in steps(wf) if s.get("name") == "Look up the news")
    assert "--judge" in live["run"] and "--cap 1.00" in live["run"] and "--review-md" in live["run"]


def test_a_run_cut_short_still_produces_a_review_but_a_setup_error_stops_it(wf):
    live = next(s for s in steps(wf) if s.get("name") == "Look up the news")["run"]
    assert '-ne 0 ] && [ "$status" -ne 3 ]' in live and 'exit "$status"' in live


def test_a_failed_pull_request_still_leaves_the_branch_and_says_how_to_open_it(wf):
    publish = next(s for s in steps(wf) if s.get("name") == "Open a pull request for review")["run"]
    assert (
        "compare/main...${BRANCH}" in publish and "Allow GitHub Actions to create and approve pull requests" in publish
    )


def test_the_job_is_bounded_and_serialised(wf):
    assert wf["jobs"]["run"]["timeout-minutes"] <= 30
    assert wf["concurrency"] == {"group": "spotlight-news", "cancel-in-progress": False}


def test_it_uses_the_same_action_versions_as_the_other_workflow(wf):
    other = load("street-forward.yml")
    used = lambda w: {s["uses"] for s in steps(w) if "uses" in s}  # noqa: E731
    shared = {u.split("@")[0]: u for u in used(other)}
    for u in used(wf):
        name = u.split("@")[0]
        if name in shared:
            assert u == shared[name], (u, shared[name])


# --- every workflow: action versions that run on Node 24, and a CI that really tests the dashboard ------------------

NODE24_MINIMUM = {"actions/checkout": 5, "actions/upload-artifact": 6, "astral-sh/setup-uv": 7}
WORKFLOW_FILES = ("ci.yml", "street-forward.yml", "spotlight-news.yml")


@pytest.mark.parametrize("name", WORKFLOW_FILES)
def test_no_workflow_uses_an_action_version_that_still_runs_on_node_20(name):
    for s in steps(load(name)):
        if "uses" not in s:
            continue
        action, _, version = s["uses"].partition("@")
        if action in NODE24_MINIMUM:
            assert int(version.lstrip("v")) >= NODE24_MINIMUM[action], (name, s["uses"])


def test_ci_installs_the_dashboard_group_so_the_page_tests_run():
    ci = load("ci.yml")
    runs = [s.get("run", "") for s in steps(ci)]
    assert any(r.startswith("uv sync") and "--locked" in r and "--group dashboard" in r for r in runs)
    pytest_step = next(s for s in steps(ci) if "pytest" in s.get("run", ""))
    assert "--group dashboard" in pytest_step["run"]
    assert pytest_step["env"]["REQUIRE_DASHBOARD_TESTS"] == "1"  # a missing Streamlit install fails instead of skipping


def test_ci_lints_and_tests_on_push_to_main_and_on_every_pull_request():
    ci = load("ci.yml")
    assert triggers(ci)["push"]["branches"] == ["main"] and "pull_request" in triggers(ci)
    runs = " ".join(s.get("run", "") for s in steps(ci))
    assert "ruff check ." in runs and "pytest" in runs


def test_ci_skips_pull_requests_that_only_change_the_spotlight_news_file_but_never_pushes_to_main():
    on = triggers(load("ci.yml"))
    assert on["pull_request"]["paths-ignore"] == ["data/spotlight/**"]
    assert on["push"] == {"branches": ["main"]} and "paths-ignore" not in on["push"]


def test_the_news_workflow_starts_ci_on_the_review_branch_after_the_pull_request_step(wf):
    publish = next(s for s in steps(wf) if s.get("name") == "Open a pull request for review")
    run = publish["run"]
    assert publish["if"] == "env.LIVE == 'true'" and publish["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert 'gh workflow run ci.yml --ref "$BRANCH"' in run
    assert run.index("gh pr create") < run.index("gh workflow run")
    # starting ci must not be able to fail the run or publish anything
    assert "::warning::Could not start ci" in run


def test_ci_can_be_started_by_hand_which_is_how_the_news_workflow_starts_it():
    assert "workflow_dispatch" in triggers(load("ci.yml"))


def test_a_manual_ci_run_posts_a_commit_status_so_the_pull_request_shows_it():
    ci = load("ci.yml")
    job = ci["jobs"]["test"]
    assert job["permissions"] == {"contents": "read", "statuses": "write"}
    first, last = steps(ci)[0], steps(ci)[-1]
    assert first["name"] == "Mark the commit pending" and "state=pending" in first["run"]
    assert last["name"] == "Report the result on the commit" and "statuses/$GITHUB_SHA" in last["run"]
    assert "always()" in last["if"]  # a failed test run must still report failure, not stay pending
    assert "job.status == 'success'" in last["env"]["STATE"]
    for s in (first, last):
        assert "github.event_name == 'workflow_dispatch'" in s["if"]  # pushes and pull requests report themselves
        assert s["env"]["GH_TOKEN"] == "${{ github.token }}"  # the workflow token, no stored secret
    assert "secrets." not in (WORKFLOWS / "ci.yml").read_text()
