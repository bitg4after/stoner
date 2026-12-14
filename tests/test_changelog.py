import pytest

from stoner import changelog, distribution, store, updates

CHANGELOG = """# Changelog

## [Unreleased]

- next thing

## [0.3.0] - 2026-12-20

### Added

- three

## [0.2.5] - 2026-12-10

- two five

## [0.2.4] - 2026-12-01

- two four
"""


@pytest.fixture
def source(tmp_path, monkeypatch):
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG)
    (tmp_path / "CHANGELOG.ko.md").write_text(CHANGELOG.replace("three", "셋"))
    monkeypatch.setattr(distribution, "source_tree", lambda: tmp_path)
    monkeypatch.setattr(updates, "current_version", lambda: "0.3.0")
    monkeypatch.setenv("STONER_LANG", "en")
    return tmp_path


def test_show_versions(source, monkeypatch):
    assert changelog.show() == (True, "## [0.3.0] - 2026-12-20\n\n### Added\n\n- three")
    assert changelog.show("v0.2.5") == (True, "## [0.2.5] - 2026-12-10\n\n- two five")
    assert changelog.show("unreleased")[1] == "## [Unreleased]\n\n- next thing"
    ok, text = changelog.show(since="0.2.4")
    assert ok and "three" in text and "two five" in text and "two four" not in text and "next thing" not in text
    assert changelog.show("9.9.9")[0] is False and changelog.show(since="0.3.0")[0] is False
    monkeypatch.setenv("STONER_LANG", "ko")
    assert "셋" in changelog.show()[1]
    (source / "CHANGELOG.md").unlink()
    (source / "CHANGELOG.ko.md").unlink()
    assert changelog.show() == (False, "CHANGELOG 를 찾지 못함")


def test_whats_new_once_after_upgrade(source, monkeypatch):
    conn = store.connect()
    assert changelog.whats_new(conn) is None  # 처음 설치: 기록만
    assert store.get_setting(conn, changelog.SEEN, "") == "0.3.0"
    with conn:
        store.set_setting(conn, changelog.SEEN, "0.2.4")
    note = changelog.whats_new(conn)
    assert "0.2.4 → 0.3.0" in note and "three" in note and "two five" in note and "two four" not in note
    assert changelog.whats_new(conn) is None  # 한 번만
    monkeypatch.setattr(changelog, "NOTICE_LINES", 2)
    with conn:
        store.set_setting(conn, changelog.SEEN, "0.2.4")
    assert changelog.whats_new(conn).endswith("stoner changelog --since 0.2.4")
