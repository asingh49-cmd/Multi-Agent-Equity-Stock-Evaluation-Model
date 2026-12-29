# Hosting the dashboard on Streamlit Community Cloud

Written 2026-12-29. Facts about the service come from Streamlit's own documentation
(docs.streamlit.io, "Deploy" > "Streamlit Community Cloud", pages: deploy, app-dependencies, file-organization,
manage-your-app, share-your-app, secrets-management, status), read that day. The service can change; check the page
before relying on a number here.

Deployed 2026-12-29 at https://agentic-equity-evaluation.streamlit.app (public). A visitor without cookies is bounced
through Streamlit's sign-in handshake and lands on the app; a plain `curl` that does not keep cookies stops at a
redirect, which is not a login wall.

## What you do (the account steps are yours)

1. Make sure `main` on GitHub has the dashboard (`dashboard/app.py`, `dashboard/requirements.txt`, `.streamlit/config.toml`).
2. Go to share.streamlit.io and sign in with GitHub. You need administrator rights on the repository to deploy from it.
3. Choose "Create app", then "Yup, I have an app", and fill in:
   - Repository: `asingh49-cmd/Multi-Agent-Equity-Stock-Evaluation-Model`
   - Branch: `main`
   - Main file path: `dashboard/app.py`
   - Advanced settings: Python 3.12 (the docs say 3.12 is the default); no secrets (the page reads only committed files).
   - App URL: optional custom subdomain, `<name>.streamlit.app`. It can be changed later in the app's settings.
4. Wait for the first build. If it fails, the build log (visible to people with write access to the repo) says why.
5. Send the URL back so it can go in the README.

## What the repository already does for it

- **Dependencies.** Community Cloud looks for a dependency file in the entrypoint's folder first, then the repository
  root, and uses only one (order: `uv.lock`, `Pipfile`, `environment.yml`, `requirements.txt`, `pyproject.toml`).
  `dashboard/requirements.txt` sits next to the entrypoint, so it should be the one used. It lists only what the page
  imports (Streamlit, pandas, numpy, scipy, scikit-learn, httpx, beautifulsoup4, lxml), pinned to the versions in
  `uv.lock`.
- **The project package.** The docs do not say whether the repo's own package is installed from a `src/` layout. The page
  does not depend on it: `dashboard/shared.py` adds `src/` to the import path when `equity_agents` is not installed. The
  app has two pages (`spotlight_page.py`, `forward_log_page.py`) behind the `app.py` entrypoint.
- **Theme.** `.streamlit/config.toml` holds the colours. The docs say Streamlit is started from the repository root, which
  is where that file is read from.
- **No secrets, no vendor calls.** The page reads `data/forward_log/` from the checkout. Do not add API keys to the hosted
  app; nothing in it needs them.

## Checked here, and not

Checked: the pages ran headless in a fresh Python 3.12 environment holding only `dashboard/requirements.txt` (the project
package not installed), against the real committed log: 392 names, no exceptions. Streamlit read the theme file without
warnings. The full test suite passes.

Not checked: the build on Community Cloud itself; that it picks `dashboard/requirements.txt` rather than `uv.lock`
(either should work, since the root install includes every package the page needs, but the build will be slower);
how the page looks in a browser (no browser was available on the build machine).

## How it behaves once live (from the docs)

- It follows the `main` branch: a push shows up in the app in near real time, rate-limited to five updates a minute. A
  change to the requirements file triggers a reinstall that can take a few minutes.
- Apps with no traffic for 12 hours go to sleep; the next visitor sees a "get this app back up" button.
- Free resources (as of February 2024, may change): up to about 2.7 GB of memory and 2 CPU cores. The page uses far less.
- A public repository gives a public app by default. The log it shows is already public in the repository.
- The data is only as fresh as the last commit to `data/forward_log/`. While the weekly workflow runs in dry-run mode
  nothing new is committed, and the page's "Logged ... ago" badge says so.
