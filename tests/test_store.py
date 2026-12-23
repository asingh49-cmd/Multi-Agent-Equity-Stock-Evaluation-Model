from datetime import UTC, datetime, timedelta

import pytest

from equity_agents.store import RawStore

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def put(store, content=b"v1", *, pub=T0, ret=None, key="0001-26-000001"):
    return store.put(
        "filing",
        key,
        content,
        url="https://www.sec.gov/x",
        published_at=pub,
        retrieved_at=ret or pub + timedelta(hours=1),
    )


def test_roundtrip(tmp_path):
    s = RawStore(tmp_path)
    rec = put(s, b"hello")
    got = s.get("filing", "0001-26-000001")
    assert got.read_bytes() == b"hello"
    assert got.sha256 == rec.sha256
    assert got.published_at == T0


def test_identical_content_is_a_noop(tmp_path):
    s = RawStore(tmp_path)
    put(s, b"same")
    put(s, b"same", ret=T0 + timedelta(days=3))
    assert len(s.versions("filing", "0001-26-000001")) == 1


def test_changed_content_adds_a_version_and_keeps_the_old_one(tmp_path):
    s = RawStore(tmp_path)
    put(s, b"v1", ret=T0 + timedelta(hours=1))
    put(s, b"v2", ret=T0 + timedelta(days=2))
    versions = s.versions("filing", "0001-26-000001")
    assert [v.read_bytes() for v in versions] == [b"v1", b"v2"]


def test_as_of_hides_versions_retrieved_later(tmp_path):
    s = RawStore(tmp_path)
    put(s, b"v1", ret=T0 + timedelta(hours=1))
    put(s, b"v2", ret=T0 + timedelta(days=2))
    seen = s.get("filing", "0001-26-000001", as_of=T0 + timedelta(days=1))
    assert seen.read_bytes() == b"v1"


def test_as_of_hides_things_not_yet_published(tmp_path):
    s = RawStore(tmp_path)
    put(s, b"v1", pub=T0, ret=T0 + timedelta(days=30))
    assert s.get("filing", "0001-26-000001", as_of=T0 + timedelta(days=1)) is None


def test_missing_key_returns_none(tmp_path):
    assert RawStore(tmp_path).get("filing", "nope") is None


def test_naive_timestamps_are_rejected(tmp_path):
    with pytest.raises(ValueError):
        RawStore(tmp_path).put(
            "filing", "k", b"x", url="u", published_at=datetime(2026, 1, 1), retrieved_at=datetime(2026, 1, 2)
        )


def test_published_after_retrieved_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        put(RawStore(tmp_path), pub=T0, ret=T0 - timedelta(hours=1))


def test_keys_with_path_characters_stay_inside_the_store(tmp_path):
    s = RawStore(tmp_path / "raw")
    put(s, b"x", key="../../escape")
    assert not (tmp_path / "escape").exists()
    assert list((tmp_path / "raw").rglob("*.bin"))


def test_content_that_reverts_to_an_earlier_state_is_a_new_latest_version(tmp_path):
    s = RawStore(tmp_path)
    put(s, b"A", ret=T0 + timedelta(hours=1))
    put(s, b"B", ret=T0 + timedelta(hours=2))
    put(s, b"A", ret=T0 + timedelta(hours=3))
    versions = s.versions("filing", "0001-26-000001")
    assert [v.read_bytes() for v in versions] == [b"A", b"B", b"A"]
    assert s.get("filing", "0001-26-000001").read_bytes() == b"A"
