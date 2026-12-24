r"""표시 언어(ko/en). 기본은 한국어, DB setting 'lang' 또는 STONER_LANG 환경변수(우선)로 영어 전환.

쓰는 법 (모듈마다 자기 영문 사전을 둠 — 여러 파일이 한 사전을 같이 고치지 않도록):
    _EN = {"세션 {n}개": "{n} sessions"}
    t = i18n.translator(_EN)
    t("세션 {n}개", n=3)  # ko: "세션 3개", en: "3 sessions"

DB 에 한국어로 이미 저장된 문구(정리 판정 사유·이벤트 요약 등)는 표시할 때 tr() 로 바꿈.
    i18n.patterns([(r"(\d+)일간 활동 없음", r"idle for \1 days")])
"""
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar

from stoner import store

LANGS = ("ko", "en")
_cache: dict[str, str] = {}  # DB 경로 → 언어 (프로세스마다 한 번만 읽음)
_language: ContextVar[str | None] = ContextVar("language", default=None)
_patterns: list[tuple[re.Pattern, str]] = []


@contextmanager
def using_language(value: str):
    token = _language.set(value)
    try:
        yield
    finally:
        _language.reset(token)


def lang(timeout: float = 3) -> str:
    """timeout: 설정을 읽을 때 DB 잠금을 기다리는 상한(초). 마감에 쫓기는 hook 은 짧게 줌."""
    if (value := _language.get()) is not None:
        return value
    env = os.environ.get("STONER_LANG")
    if env in LANGS:
        return env
    path = str(store.db_path())
    if path not in _cache:
        # 모든 CLI·hook 호출이 여기를 지나므로, DB 를 못 읽어도 실패하지 않고 한국어로 계속함.
        # 읽기만 함: DB 를 만들거나 스키마를 맞추지 않음 (읽기 전용 명령 stoner log --file 도 여기를 지남, #176 리뷰 1)
        if not os.path.exists(path):
            return "ko"  # 아직 없음: 나중에 만들어질 수 있으니 기억하지 않음
        try:
            import sqlite3
            from urllib.parse import quote
            store.refuse_real_db_in_tests(store.db_path())
            # mode=rw: 없는 파일은 만들지 않음. mode=ro 는 마지막 연결이 닫혀 -wal·-shm 이 지워진 WAL DB 를 못 열어
            # 영어 DB 에서도 한국어로 답했음 (Rust MCP 가 넘긴 한 번짜리 Python, test_native_compare en DB)
            conn = sqlite3.connect(f"file:{quote(path)}?mode=rw", uri=True, timeout=timeout)
            try:
                row = conn.execute("SELECT value FROM setting WHERE key = 'lang'").fetchone()
            finally:
                conn.close()
            _cache[path] = row[0] if row and row[0] in LANGS else "ko"
        except Exception:
            return "ko"
    return _cache[path]


def set_lang(conn, value: str) -> None:
    if value not in LANGS:
        raise ValueError(value)
    with conn:
        store.set_setting(conn, "lang", value)
    _cache[str(store.db_path())] = value


def translator(en: dict[str, str]):
    """ko 문구(=키)를 받아 현재 언어로 바꾸고 format(**kw). 사전에 없으면 ko 그대로."""
    def t(ko: str, **kw) -> str:
        text = en.get(ko, ko) if lang() == "en" else ko
        return text.format(**kw) if kw else text
    return t


def patterns(pairs: list[tuple[str, str]]) -> None:
    """저장된 한국어 문구 → 영어 변환 규칙 등록. 정규식 전체 일치, 치환은 re.sub 형식(\\1)."""
    _patterns.extend((re.compile(rx), en) for rx, en in pairs)


def tr(text: str | None) -> str | None:
    """DB 에 저장된 한국어 문구를 현재 언어로. 영어일 때 규칙에 맞는 부분만 바꿈(여러 개면 '; ' 로 나눠서)."""
    if not text or lang() != "en":
        return text
    parts = []
    for part in text.split("; "):
        for rx, en in _patterns:
            if rx.fullmatch(part):
                part = rx.sub(en, part)
                break
        parts.append(part)
    return "; ".join(parts)
