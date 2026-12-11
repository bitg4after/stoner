"""사용자용 메모 (memo.for_user): 에이전트가 대화를 보고 사용자를 위해 남긴 메모 — memo.add · CLI --for-user · MCP for_user."""
import sys
import time

import pytest

from stoner import memo, store

NOW = 1_800_000_000.0


@pytest.fixture
def conn():
    c = store.connect()
    yield c
    c.close()


def test_add_for_user_is_stored_and_shown(conn):
    plain = memo.get(conn, memo.add(conn, "에이전트 자기 기록", NOW, author="sess-1"))
    mine = memo.get(conn, memo.add(conn, "다음 주 월요일 배포 창 확인", NOW, author="sess-1", for_user=True))
    assert not plain.for_user and not plain.special
    assert mine.for_user and mine.special  # Rust MCP 는 줄 모양을 Python 에 넘김
    assert "사용자용" in memo.line(mine, NOW) and "사용자용" not in memo.line(plain, NOW)
    assert "사용자용" in memo.full(mine, NOW).splitlines()[0]


def test_cli_for_user(conn, monkeypatch, capsys):
    from stoner import cli
    monkeypatch.setattr(sys, "argv", ["stoner", "memo", "--for-user", "--session", "sess-1", "--title", "자료", "회의 전 자료 정리"])
    cli.main()
    assert "사용자용" in capsys.readouterr().out
    m = memo.find(conn)[0]
    assert m.for_user and m.author == "sess-1"


def test_mcp_for_user_and_routine(conn):
    from stoner import mcp_server
    got = mcp_server.call("memo", {"title": "마감", "body": "사용자가 말한 마감 정리", "for_user": True, "session": "sess-1"})
    assert "사용자용" in got
    assert memo.find(conn)[0].for_user
    assert "for_user" in mcp_server.ROUTINE_FIELDS["memo"]
    mcp_server.call("memo", {"title": "그냥 기록", "body": "", "for_user": False})
    assert not next(m for m in memo.find(conn) if m.body == "그냥 기록").for_user


def test_english_label(conn, monkeypatch):
    monkeypatch.setenv("STONER_LANG", "en")
    m = memo.get(conn, memo.add(conn, "x", time.time(), for_user=True))
    assert "for the user" in memo.line(m, time.time())
