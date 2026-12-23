"""Load the local ``.env`` (gitignored) into the process environment.

Call ``load_env()`` once at an entry point. Library code reads ``os.environ`` and never reads ``.env`` itself.
"""

from __future__ import annotations

from dotenv import find_dotenv, load_dotenv


def load_env() -> bool:
    """Load the nearest ``.env`` above the current directory. Never overrides variables already set."""
    path = find_dotenv(usecwd=True)
    return load_dotenv(path, override=False) if path else False
