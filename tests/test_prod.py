import curses

import pytest

from stoner import prod, store


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    c = store.connect()
    with c:
        for repo in ("infra", "app", "lib"):
            c.execute("INSERT INTO worktree (path, repo, work_unit_id, is_base, first_seen_at, last_seen_at) VALUES (?, ?, 'u', 1, 1, 1)",
                      (f"/r/{repo}", repo))
        for n, (repo, title) in enumerate([
                ("infra", "feat: prod 시크릿 추가 [DP-1]"), ("infra", "fix: allow prod topic reads"),
                ("infra", "feat: dev 시크릿 추가"), ("infra", "fix: dev tfvars 정렬"),
                ("lib", "feat(skill): dev/prod 분기 검증"), ("lib", "fix: 풀스캔 제거")]):
            c.execute("INSERT INTO pull_request (url, repo, number, head, base, state, work_unit_id, first_seen_at, "
                      "updated_at, title) VALUES (?, ?, ?, 'h', 'main', 'MERGED', 'u', 1, 1, ?)",
                      (f"https://gh/{repo}/{n}", repo, n, title))
    branches = {"/r/infra": ["main"], "/r/app": ["prod", "main"], "/r/lib": ["main"]}
    monkeypatch.setattr(prod, "remote_bases", lambda path: branches[path])
    return c


def test_is_prod_rules():
    assert prod.is_prod("prod", "prod", "x") and not prod.is_prod("prod", "main", "x")
    assert prod.is_prod(prod.TITLE, "main", "[DP-1_PROD] feat: x") and prod.is_prod(prod.TITLE, "main", "prod 전환")
    assert not prod.is_prod(prod.TITLE, "main", "[DP-1_DEV] product 화면")
    assert not prod.is_prod(prod.NONE, "main", "prod")
    assert prod.is_prod(None, "main", "x")  # 기준이 아직 없으면 예전처럼 prod·main·master


def test_guess_then_human_choice_wins(conn):
    with conn:
        assert sorted(prod.guess_new(conn)) == ["app", "infra", "lib"]
    # prod 브랜치 → prod / main 하나로 dev·prod 를 다 바꾸는 레포 → 제목 / 'dev/prod' 같이 나온 제목만 있으면 main
    assert prod.rules(conn) == {"app": "prod", "infra": prod.TITLE, "lib": "main"}
    prod.save(conn, {"lib": prod.NONE})
    assert prod.rules(conn)["lib"] == prod.NONE and prod.confirmed(conn) == {"lib"}
    with conn:
        assert prod.guess_new(conn) == []


def test_edit_with_arrows(conn, monkeypatch):
    with conn:
        prod.guess_new(conn)
    keys = iter([curses.KEY_DOWN, curses.KEY_RIGHT, 10])  # 두 번째 레포(infra)의 값을 다음 것으로 → 저장

    class Screen:
        def erase(self): pass
        def addstr(self, *a): pass
        def refresh(self): pass
        def getch(self): return next(keys)

    monkeypatch.setattr(curses, "curs_set", lambda n: None)
    monkeypatch.setattr(curses, "wrapper", lambda fn: fn(Screen()))
    assert prod.edit(conn)
    # infra 의 고를 수 있는 값: main, 제목, 운영 없음 → 제목 다음은 운영 없음
    assert prod.rules(conn)["infra"] == prod.NONE and prod.confirmed(conn) == {"app", "infra", "lib"}
