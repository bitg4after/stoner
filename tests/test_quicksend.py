"""회차 사이에 새 글·승인 요청을 바로 보내기 (quicksend.py). 다시 보내기·순서·감시 회차는 전과 같아야 함."""
import threading
import time

import pytest
from tests.test_userrun import RUN_CHAT, benv, env, opened_runs, register, script  # noqa: F401

from stoner import agents, channels, ingress, mailbox, quicksend, store, userrun
from stoner.channels import ChannelError

REST = 0.8


def quiet(*_):
    pass


def later(delay, fn):
    """다른 프로세스처럼 다른 연결로, delay 초 뒤에 fn(conn)."""
    def run():
        time.sleep(delay)
        conn = store.connect()
        with conn:
            fn(conn)
        conn.close()
    th = threading.Thread(target=run)
    th.start()
    return th


def mail(conn, body):
    return mailbox.send(conn, kind="reply", sender="agent-1", to_type="channel", to_value="telegram", body=body, now=time.time())


def texts(env):  # noqa: F811
    return [t for ref, t, _ in env.ch.sent if ref != RUN_CHAT]


@pytest.fixture
def quick(env):  # noqa: F811
    """첫 확인까지 끝난 상태. calls: 보내기를 시도한 (시각, 글)."""
    env.calls = []
    reply = env.ch.reply

    def counted(ref, text, *a, **kw):
        env.calls.append((time.monotonic(), text))
        return reply(ref, text, *a, **kw)

    env.ch.reply = counted
    q = quicksend.QuickSend(env.conn, env.ch, quiet)
    q.rest(threading.Event(), 0.01)
    return q


def rest(q, seconds=REST) -> float:
    start = time.monotonic()
    q.rest(threading.Event(), seconds)
    return time.monotonic() - start


def test_mail_stored_while_the_listener_rests_goes_out_at_once_and_only_once(env, quick):  # noqa: F811
    start = time.monotonic()
    th = later(0.1, lambda c: (mail(c, "먼저"), mail(c, "다음")))
    took = rest(quick)
    th.join()
    assert texts(env) == ["먼저", "다음"]
    assert env.calls[0][0] - start < 0.1 + 2 * quicksend.CHECK_SEC + 0.2 and took >= REST  # 쉬는 시간은 그대로
    ingress.flush_outbound(env.conn, env.ch, time.time(), quiet)
    rest(quick, 0.3)
    assert texts(env) == ["먼저", "다음"]


def test_mail_that_the_round_itself_stored_does_not_wait_for_another_commit(env, quick):  # noqa: F811
    with env.conn:  # 같은 연결의 커밋은 data_version 을 바꾸지 않음
        mail(env.conn, "회차가 쓴 글")
    rest(quick, 0.05)
    assert texts(env) == ["회차가 쓴 글"]


def test_a_blocked_channel_is_called_once_and_then_left_to_the_round(env, quick):  # noqa: F811
    env.ch.fail = True
    ths = [later(0.05 + i * 0.1, lambda c, i=i: mail(c, f"글 {i}")) for i in range(6)]
    start = time.monotonic()
    rest(quick)
    for th in ths:
        th.join()
    assert [t for _, t in env.calls] == ["글 0"]                       # 새 글이 계속 와도 다시 부르지 않음
    assert time.monotonic() - env.calls[0][0] >= REST - 0.05           # 회차가 곧바로 다시 부르지도 않음
    assert time.monotonic() - start < 2 * REST + 0.5
    rest(quick)                                                        # 실패한 글이 남아 있는 동안은 나서지 않음
    assert len(env.calls) == 1
    env.ch.fail = False
    ingress.flush_outbound(env.conn, env.ch, time.time(), quiet)
    assert texts(env) == [f"글 {i}" for i in range(6)]                 # 실패했던 글부터, 순서 그대로, 한 번씩
    assert env.conn.execute("SELECT max(attempts) FROM outbound").fetchone()[0] == 2


def test_the_rest_of_the_mail_waits_behind_one_that_failed(env, quick):  # noqa: F811
    with env.conn:
        mail(env.conn, "실패")
        mail(env.conn, "뒤")
    env.ch.fail = True
    rest(quick, 0.3)
    assert [t for _, t in env.calls] == ["실패"]
    assert env.conn.execute("SELECT COUNT(*) FROM outbound").fetchone()[0] == 1


def test_mail_that_expired_after_a_failure_does_not_switch_it_off(env, quick):  # noqa: F811
    env.ch.fail = True
    with env.conn:
        gone = mail(env.conn, "만료될 글")
    rest(quick, 0.05)
    with env.conn:
        env.conn.execute("UPDATE message SET expires_at = 1 WHERE id = ?", (gone,))
    env.ch.fail = False
    later(0, lambda c: mail(c, "새 글")).join()
    rest(quick, 0.3)
    assert texts(env) == ["새 글"]


def test_a_stream_of_mail_does_not_put_off_the_round(env, quick):  # noqa: F811
    env.ch.on_reply = lambda *_: time.sleep(0.15)
    with env.conn:
        for i in range(30):
            mail(env.conn, f"{i}")
    assert rest(quick, 0.5) < 0.5 + 0.15 + 0.3
    sent = len(texts(env))
    assert 0 < sent < 30
    env.ch.on_reply = None
    ingress.flush_outbound(env.conn, env.ch, time.time(), quiet)
    assert texts(env) == [str(i) for i in range(30)]


def test_an_error_leaves_the_mail_to_the_round_without_a_tight_loop(env, quick, monkeypatch):  # noqa: F811
    tries = []

    def broken(*_a, **_k):
        tries.append(1)
        raise RuntimeError("boom")

    with env.conn:
        mail(env.conn, "글")
    monkeypatch.setattr(ingress, "outbound_due", broken)
    ths = [later(0.1 * i, lambda c: mail(c, "또")) for i in range(1, 4)]  # 다른 커밋이 이어져도
    assert rest(quick) >= REST and len(tries) == 1
    for th in ths:
        th.join()


def test_an_incoming_message_ends_the_rest(env, quick):  # noqa: F811
    wake = threading.Event()
    threading.Timer(0.1, wake.set).start()
    start = time.monotonic()
    quick.rest(wake, 5)
    assert time.monotonic() - start < 1


def test_a_run_request_is_posted_at_once_and_only_once(env, quick):  # noqa: F811
    p = script(env)
    start = time.monotonic()
    th = later(0.1, lambda c: userrun.request(c, str(p), "서버 작업", "agent-1", time.time()))
    rest(quick)
    th.join()
    posts = [t for ref, t, _ in env.ch.sent if ref == RUN_CHAT]
    assert env.calls[0][0] - start < 0.1 + 2 * quicksend.CHECK_SEC + 0.3
    assert sum("/run " in t for t in posts) == 1 and opened_runs(env)[0]["state"] == "announced"
    ingress.run_flush(env.conn, env.ch, time.time(), quiet)
    rest(quick, 0.3)
    assert [t for ref, t, _ in env.ch.sent if ref == RUN_CHAT] == posts


def test_a_run_request_that_cannot_be_posted_is_not_tried_again_before_the_round(env, quick):  # noqa: F811
    env.ch.fail = env.ch.crowd_fail = True
    register(env, script(env, "a.sh"), now=time.time())
    ths = [later(0.1, lambda c: userrun.request(c, str(script(env, "b.sh")), "다음", "agent-1", time.time())),
           later(0.3, lambda c: mail(c, "글"))]
    rest(quick)
    for th in ths:
        th.join()
    assert sorted(r["attempts"] for r in opened_runs(env)) == [0, 1]


def test_after_a_restart_a_waiting_request_and_new_mail_each_go_out_once(benv, env, quick):  # noqa: F811
    """#430: 코드가 사라진 요청은 새 ID 로 한 번 다시 올라가고, 그사이 온 답장·새 요청도 한 번씩."""
    old = register(env, script(env, "a.sh"), now=time.time())
    ingress.run_flush(env.conn, env.ch, time.time(), quiet)
    assert opened_runs(env)[0]["id"] == old and opened_runs(env)[0]["state"] == "announced"
    userrun.reset()                                                    # listen 이 다시 뜸
    env.ch.sent.clear()
    q = quicksend.QuickSend(env.conn, env.ch, quiet)
    fresh = script(env, "b.sh", "echo other\n")
    ths = [later(0.2, lambda c: mail(c, "답장")),
           later(0.4, lambda c: userrun.request(c, str(fresh), "새 요청", "agent-1", time.time()))]
    for _ in range(3):
        ingress.run_flush(env.conn, env.ch, time.time(), quiet)
        ingress.flush_outbound(env.conn, env.ch, time.time(), quiet)
        rest(q)
    for th in ths:
        th.join()
    runs = opened_runs(env)
    assert len(runs) == 2 and old not in {r["id"] for r in runs} and {r["state"] for r in runs} == {"announced"}
    posts = [t for ref, t, _ in env.ch.sent if ref == RUN_CHAT]
    for r in runs:
        assert sum("🔐" in t and r["id"] in t for t in posts) == 1
    assert texts(env) == ["답장"]


@pytest.mark.parametrize("blocked", [False, True])
def test_the_watch_and_permission_prompts_keep_their_rounds_while_mail_flows(env, monkeypatch, blocked):  # noqa: F811
    monkeypatch.setattr(channels, "get", lambda *_: env.ch)
    monkeypatch.setattr(ingress, "MANAGE_INTERVAL", 0.3)
    monkeypatch.setattr(agents, "LiveSessionSnapshot", lambda: None)
    monkeypatch.setattr(ingress, "_log", quiet)
    env.ch.fail = blocked
    rounds = {"watch": [], "remote_flush": []}
    monkeypatch.setattr(ingress, "manage", lambda *_a, **_k: None)
    monkeypatch.setattr(ingress, "account_watch", lambda *_a, **_k: None)
    for name in rounds:
        monkeypatch.setattr(ingress, name, lambda *_a, _n=name, **_k: rounds[_n].append(time.monotonic()))
    stop, wake = threading.Event(), threading.Event()
    th = threading.Thread(target=ingress._manage_loop, args=("telegram", stop, wake))
    th.start()
    conn = store.connect()
    end = time.monotonic() + 3
    n = 0
    while time.monotonic() < end:
        with conn:
            mail(conn, f"{n}")
        n += 1
        time.sleep(0.05)
    stop.set()
    wake.set()
    th.join(5)
    assert not th.is_alive()
    for at in rounds.values():
        assert len(at) >= 4 and max(b - a for a, b in zip(at, at[1:])) < 1.2
    if not blocked:
        assert texts(env) == [str(i) for i in range(len(texts(env)))] and len(texts(env)) > 10


def test_a_failing_channel_error_is_not_raised_into_the_rest(env, quick):  # noqa: F811
    def down(*_a, **_k):
        raise ChannelError("HTTP 429 Too Many Requests")

    env.ch.reply = down
    with env.conn:
        mail(env.conn, "글")
    assert rest(quick, 0.3) >= 0.3
    assert env.conn.execute("SELECT status, attempts FROM outbound").fetchone() == ("failed", 1)
