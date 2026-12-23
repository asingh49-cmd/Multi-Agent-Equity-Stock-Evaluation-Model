"""Immutable, timestamped raw store with a point-in-time read (SPEC.md sections 5 and 7).

Every fetch is written once and never edited. A later fetch of the same key is a new version, so history is
kept. ``get`` takes an ``as_of`` time and returns only what was both published and retrieved by then, which is
how a backtest is kept honest.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _slug(text: str) -> str:
    return _SAFE.sub("_", text).strip("_") or "x"


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware (UTC)")
    return dt.astimezone(UTC)


@dataclass(frozen=True)
class Record:
    kind: str
    key: str
    url: str
    published_at: datetime
    retrieved_at: datetime
    sha256: str
    path: Path

    def read_bytes(self) -> bytes:
        return self.path.read_bytes()

    def read_text(self) -> str:
        return self.path.read_text(encoding="utf-8")


class RawStore:
    def __init__(self, root: Path | str):
        self.root = Path(root)

    def _dir(self, kind: str, key: str) -> Path:
        return self.root / _slug(kind) / _slug(key)

    def put(
        self,
        kind: str,
        key: str,
        content: bytes,
        *,
        url: str,
        published_at: datetime,
        retrieved_at: datetime,
    ) -> Record:
        """Write one version. Re-putting content identical to the latest version is a no-op returning that version."""
        published_at, retrieved_at = _utc(published_at), _utc(retrieved_at)
        if published_at > retrieved_at:
            raise ValueError("published_at is after retrieved_at")
        digest = hashlib.sha256(content).hexdigest()
        d = self._dir(kind, key)
        d.mkdir(parents=True, exist_ok=True)

        # Only a repeat of the LATEST version is a no-op. Content that returns to an earlier state (A, B, A) is a new
        # version, otherwise B would stay "latest" and the store would report a state that no longer holds.
        versions = self._versions(kind, key)
        if versions and versions[-1].sha256 == digest:
            return versions[-1]

        stamp = retrieved_at.strftime("%Y%m%dT%H%M%S%fZ")
        base = d / f"{stamp}_{digest[:12]}"
        data_path = base.with_suffix(".bin")
        meta_path = base.with_suffix(".json")
        if data_path.exists() or meta_path.exists():
            raise FileExistsError(f"refusing to overwrite {data_path}")
        data_path.write_bytes(content)
        meta_path.write_text(
            json.dumps(
                {
                    "kind": kind,
                    "key": key,
                    "url": url,
                    "published_at": published_at.isoformat(),
                    "retrieved_at": retrieved_at.isoformat(),
                    "sha256": digest,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        return Record(kind, key, url, published_at, retrieved_at, digest, data_path)

    def _versions(self, kind: str, key: str) -> list[Record]:
        d = self._dir(kind, key)
        if not d.is_dir():
            return []
        out: list[Record] = []
        for meta_path in sorted(d.glob("*.json")):
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            out.append(
                Record(
                    kind=meta["kind"],
                    key=meta["key"],
                    url=meta["url"],
                    published_at=datetime.fromisoformat(meta["published_at"]),
                    retrieved_at=datetime.fromisoformat(meta["retrieved_at"]),
                    sha256=meta["sha256"],
                    path=meta_path.with_suffix(".bin"),
                )
            )
        return sorted(out, key=lambda r: r.retrieved_at)

    def versions(self, kind: str, key: str) -> list[Record]:
        return self._versions(kind, key)

    def get(self, kind: str, key: str, *, as_of: datetime | None = None) -> Record | None:
        """Latest version visible at ``as_of`` (both published and retrieved by then). None if there is none.

        With no ``as_of`` it returns the latest version outright, which is for live use only. Backtest and
        feature code must always pass ``as_of``.
        """
        versions = self._versions(kind, key)
        if as_of is not None:
            cutoff = _utc(as_of)
            versions = [v for v in versions if v.published_at <= cutoff and v.retrieved_at <= cutoff]
        return versions[-1] if versions else None
