"""memo.APPROVED_SQL (top 이 승인 메모를 고르는 SQL) 이 Python 판정 (Memo.kind == 'approved') 과 똑같은지."""
import sys

import pytest

from stoner import memo, store

NOW = 1_800_000_000.0
# Python str.lstrip() 이 떼는 공백 문자 전부 (NBSP·전각 공백 포함)
SPACES = "".join(chr(c) for c in range(sys.maxunicode + 1) if chr(c).isspace())

BODIES = [
    "[APPROVED] 배포", "[승인] 옛 배포", "[APPROVED]붙임", " \t\n[APPROVED] 앞 공백",
    "\xa0[승인] NBSP 로 시작한 옛 메모", "　[APPROVED] 전각 공백", " [승인] 줄 구분 문자",
    SPACES + "[APPROVED] 모든 공백",
    "[approved] 일반 메모", "[Approved] 일반", "[승인 ] 아님", "x [APPROVED] 가운데", "[PENDING] 대기",
    "​[APPROVED] 폭 없는 공백은 공백 아님", "",
]


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def test_approved_sql_matches_python_kind(conn):
    with conn:
        for body in BODIES:
            for kind in (None, ""):
                conn.execute("INSERT INTO memo (body, created_at, kind) VALUES (?, ?, ?)", (body, NOW, kind))
        # 종류 칸이 있으면 본문 머리표보다 우선
        conn.execute("INSERT INTO memo (body, created_at, kind) VALUES ('[APPROVED] 종류는 note', ?, 'note')", (NOW,))
        conn.execute("INSERT INTO memo (body, created_at, kind) VALUES ('그냥 본문', ?, 'approved')", (NOW,))
    every = memo.find(conn, include_done=True, limit=1000)
    want = {m.id for m in every if m.kind == "approved"}
    got = {m.id for m in memo.find(conn, include_done=True, limit=1000, where_sql=memo.APPROVED_SQL)}
    assert got == want
    bodies = {m.body for m in every if m.id in got}
    assert "[approved] 일반 메모" not in bodies and "[Approved] 일반" not in bodies
    assert {"\xa0[승인] NBSP 로 시작한 옛 메모", "　[APPROVED] 전각 공백", "그냥 본문"} <= bodies
