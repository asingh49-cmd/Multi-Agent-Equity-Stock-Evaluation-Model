# Spotlight news: the weekly step and its review gate

`python -m equity_agents spotlightnews` writes `data/spotlight/news.json`, the notes under each card on the dashboard's
spotlight page. The `spotlight-news` workflow runs it weekly. This page says how the workflow behaves, what you set up,
and what has and has not been checked.

## What the workflow does

1. Takes the names the spotlight page is showing from the committed forward log (the same code the page uses).
2. Searches Tavily for each (two searches, 2 credits per name: the allowlisted sites, then investor-relations pages).
3. One model call per name writes up to three claims, each with a verbatim quote. Code checks each one: the quote is in
   the stored snippet, the numbers are in the quote, no price-move, rating or advice wording. A second model flags
   claims that may say more than their quote. See `docs/eval_log.md` (2026-12-29) for what was tested.
4. **Never commits to `main`.** It pushes `data/spotlight/news.json` to the branch `spotlight-news` and opens, or
   updates, a pull request whose body is a review sheet: every claim with its quote and link, the flags, and what
   code dropped. **Merging the pull request publishes the notes**; the hosted app redeploys on the push to `main`.
   Closing it publishes nothing. Edit the file on the branch to remove a claim before merging.
5. The page hides notes older than 14 days, so if reviews stop, the notes disappear by themselves.

A run costs up to 12 Tavily credits a week (6 names) of the free 1,000 a month, and a few cents of model calls (capped
at $1 a run).

## It is off until you switch it on

- A manual run is a **dry run** unless you untick the box: it prints the names and the request count and calls nothing.
- A scheduled run (Mondays 14:47 UTC) is a dry run unless the repository variable `SPOTLIGHT_NEWS_LIVE` is `true`.

## What you set up (I cannot do these)

Repository settings, `Settings > Secrets and variables > Actions`:

| Kind | Name | Value |
|---|---|---|
| Secret | `TAVILY_API_KEY` | your Tavily key |
| Secret | `GEMINI_API_KEY` | your Gemini key |
| Variable | `MODEL_SUBAGENT` | the writer model id (`gemini-3.8-flash` in the live runs) |
| Variable | `MODEL_JUDGE`, `MODEL_JUDGE_BULK` | the judge ids (`gemini-3.6-flash` for both) |
| Variable | `MODEL_ORCHESTRATOR`, `MODEL_ROUTER` | the same ids as your local `.env`; the command requires them to exist |
| Variable | `SPOTLIGHT_NEWS_LIVE` | `true`, only when you want the schedule to run live |

Also `Settings > Actions > General > Workflow permissions`: tick **Allow GitHub Actions to create and approve pull
requests**. It is off now. Without it the run still pushes the branch and prints a link to open the pull request by hand.

If a live run starts without a key or model id, it stops before calling anything and names what is missing (names only).

## First run

1. Push the workflow to `main` (a workflow only appears in the Actions tab once it is on the default branch).
2. Actions > spotlight-news > Run workflow, **dry run ticked**: it should list the names and say "no search and no model
   call was made".
3. Run it again with the box **unticked**. Open the pull request and read every claim against its quote.
4. Merge when you are satisfied. Set `SPOTLIGHT_NEWS_LIVE` only after you have done this by hand a few times.

## Checked, and not

Checked: the YAML parses; tests fail if the workflow could push to `main`, could run on a pull request or fork, puts a
secret in a script body, runs live without the variable or the unticked box, or is missing its dry-run default and
timeout; the command, the review sheet and its escaping are tested; the same command ran live locally against Tavily
and Gemini many times.

**Not checked:** the workflow has never run on GitHub. The `gh pr create` and `gh pr edit` steps, the branch force-push,
the artifact upload and the repository permissions are untested until the first run, and `actionlint` was not run
(it is not installed here). Expect to fix something on the first run.

## Known limits of the notes themselves

- Output varies between runs on the same sources, and a name can end up with no note.
- The source filters are heuristics. A weak source can pass, so each claim shows its domain.
- The judge is a flag, can be wrong either way, and was wrong-or-right on only a handful of live claims.
- Two names have been tested live. The company-name match is least tested on names that are common words.

## Flagged claims are repaired once

When the second check flags a claim (it says more than its quote supports), the writer model gets one chance to fix
it. It receives the claim, its quote, the reviewer's reason and the source text, and must rewrite the claim so that
everything in it follows from the quote, usually by saying less. The rewrite then goes through the same code check as
any claim (quote found in the stored snippet, numbers in the quote, length, no price-move or rating wording) and is
judged again. **Only a rewrite that passes both replaces the original.** Otherwise the original stays, still flagged,
and the review sheet says a rewrite was tried and why it did not clear. A repair can improve a note, never publish
something the checks would not. It costs one extra writer call and one judge call per run that has a flag.

In the review sheet a repaired claim shows what it first said and why it was flagged, so you can see what changed.
The record in `news.json` keeps `repair.original_claim`, `original_quote` and `original_reason`.

## How CI runs on the news pull request

GitHub holds the `pull_request` CI run for a pull request opened by the Actions bot until a person approves it, and marks
it failed if you merge without approving. So `ci` skips pull requests that touch only `data/spotlight/**`, and this
workflow starts `ci` itself on the `spotlight-news` branch (`gh workflow run ci.yml --ref spotlight-news`, which needs
the `actions: write` permission). A manual start made with the workflow token is allowed and is not held, and its check
attaches to the branch's latest commit, but GitHub leaves a manually started run out of the status-check rollup that the
merge box reads (seen on PR #4). So `ci` also posts a commit status, "ci (manual run)", pending when it starts and
success or failure at the end (permission `statuses: write`, workflow token only), and that is what the pull request shows.
If the start fails, the run only warns and the pull request has no checks. The notes themselves are checked at generation time;
see the review sheet.
