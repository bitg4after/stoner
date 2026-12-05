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


def test_reads_lang_from_closed_wal_db(tmp_path, monkeypatch):
    """마지막 연결이 닫혀 -wal·-shm 이 지워진 WAL DB 에서도 lang 을 읽음 (mode=ro 는 못 열어 ko 로 떨어졌음 —
    Rust MCP 가 넘긴 한 번짜리 Python 이 영어 DB 에서 한국어로 답함, test_native_compare en DB)"""
    db = tmp_path / "data" / "db.sqlite"
    db.parent.mkdir()
    monkeypatch.setenv("STONER_DB", str(db))
    monkeypatch.delenv("STONER_LANG", raising=False)
    c = store.connect()
    store.set_setting(c, "lang", "en")
    c.commit()
    assert c.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.close()
    for side in ("db.sqlite-wal", "db.sqlite-shm"):  # 다른 프로세스(Rust)의 마지막 연결이 닫힌 상태처럼
        (db.parent / side).unlink(missing_ok=True)
    i18n._cache.clear()
    assert i18n.lang() == "en"
