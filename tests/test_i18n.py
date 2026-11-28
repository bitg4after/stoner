import pytest

from stoner import i18n, store


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.delenv("STONER_LANG", raising=False)
    c = store.connect()
    yield c
    c.close()


def test_default_korean_and_switch(conn, monkeypatch):
    t = i18n.translator({"세션 {n}개": "{n} sessions"})
    assert i18n.lang() == "ko" and t("세션 {n}개", n=3) == "세션 3개"
    i18n.set_lang(conn, "en")
    assert t("세션 {n}개", n=3) == "3 sessions" and t("사전에 없음") == "사전에 없음"
    monkeypatch.setenv("STONER_LANG", "ko")  # 환경변수가 우선
    assert t("세션 {n}개", n=3) == "세션 3개"


def test_tr_stored_text(conn):
    i18n.patterns([(r"테스트 (\d+)일", r"test \1 days")])
    assert i18n.tr("테스트 3일; 모름") == "테스트 3일; 모름"
    i18n.set_lang(conn, "en")
    assert i18n.tr("테스트 3일; 모름") == "test 3 days; 모름"
