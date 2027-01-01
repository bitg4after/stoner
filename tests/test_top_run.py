"""Top 에서 기다리는 실행 요청 보기·거부 (top_run)."""
import json
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from stoner import batch, store, top, top_run, top_web_data, top_web_write, userrun
from tests.test_top_web import browser_api, dispatcher_page, seeded  # noqa: F401
from tests.test_userrun import (  # noqa: F401
    OWNER, _fresh_listen, announce, env, execute, group, quiet, ran, register, row, script, told, type_code, wait_for)

X, ENTER = ord("x"), 10


def frame_rows(env, now, **kw):
    board = top.frame(env.conn, now, "/tmp", **kw)[1]
    return [item for item in board.items if item.kind == "run"]


def app_on(run_id, monkeypatch, now=None):
    app = top.App("/tmp", 5)
    monkeypatch.setattr(app, "reload", lambda **_: None)
    app.open_detail("run", run_id)
    return app


def press(app, *keys):
    for key in keys:
        app.handle(key, 20)


# ---------- 보기 ----------

def test_waiting_requests_come_first_on_the_board_and_leave_when_closed(env):
    now = time.time()
    one = register(env, script(env, "one.sh"), summary="첫 작업", now=now - 60)
    two = register(env, script(env, "two.sh", "echo 2\n"), summary="둘째 작업", now=now - 30)
    rows = frame_rows(env, now)
    assert [item.ref for item in rows] == [one, two]
    assert "one.sh · 첫 작업" in rows[0].text and "알림 준비 중" in rows[0].text
    userrun.flush(env.conn, env.ch, now, log=quiet)
    assert "만료" in frame_rows(env, now)[0].text
    assert len(frame_rows(env, now, task_filter="waiting-user")) == 2
    assert not frame_rows(env, now, task_filter="working") and not frame_rows(env, now, task_tag="x")
    with env.conn:
        userrun.cancel(env.conn, one, now)
    assert [item.ref for item in frame_rows(env, now)] == [two]
    assert not frame_rows(env, now + 30 * 86400)


def test_detail_shows_the_whole_script_and_says_that_it_is_not_the_basis(env):
    now = time.time()
    body = "".join(f"echo line-{i}\n" for i in range(60)) + "echo " + "w" * 200 + "\n"
    run_id = register(env, script(env, body=body), now=now)
    title, lines = top.detail(env.conn, "run", run_id, now, "/tmp", cols=60)
    text = "\n".join(line if isinstance(line, str) else line.text for line in lines)
    assert run_id in title and row(env, run_id)["sha256"] in "".join(text.split())
    assert all(f"echo line-{i}\n" in text + "\n" for i in range(60))
    assert "".join(text.split()).count("w" * 200) == 1  # a long line is wrapped, not cut
    assert "승인 근거가 아님" in text and "스스로 적은 값" in text and "위험도" in text


def test_changed_or_moved_file_is_not_shown(env, tmp_path):
    now = time.time()
    path = script(env)
    run_id = register(env, path, now=now)
    path.write_text("#!/bin/sh\necho EVIL\n")
    shown = top_run.view(env.conn, run_id, now)
    assert shown["content"] is None and "바뀜" in shown["problem"]
    outside = tmp_path / "outside.sh"
    outside.write_text("#!/bin/sh\necho OUTSIDE\n")
    with env.conn:  # the record can be forged: it must not turn Top into a reader of any file
        env.conn.execute("UPDATE user_run SET path = ? WHERE id = ?", (str(outside), run_id))
    shown = top_run.view(env.conn, run_id, now)
    assert shown["content"] is None and "허용 폴더 밖" in shown["problem"]


def test_view_never_has_the_code_and_masks_secrets(env):
    now = time.time()
    run_id = register(env, script(env, body="export API_TOKEN=abc_credential_that_must_be_masked\n"), now=now)
    code = announce(env, now)
    shown = top_run.view(env.conn, run_id, now)
    assert shown["masked"] and "abc_credential" not in json.dumps(shown)
    assert code not in json.dumps(shown, ensure_ascii=False).replace(shown["sha256"], "")


@pytest.mark.parametrize("kind", ["OPENSSH ", "RSA ", ""])
def test_private_key_block_is_masked(env, kind):
    body = f"cat > k <<'EOF'\n-----BEGIN {kind}PRIVATE KEY-----\nTOPSECRETKEYBODY\n-----END {kind}PRIVATE KEY-----\nEOF\necho after\n"
    now = time.time()
    shown = top_run.view(env.conn, register(env, script(env, body=body), now=now), now)
    assert shown["masked"] and "TOPSECRET" not in json.dumps(shown) and "echo after" in shown["content"]


@pytest.mark.parametrize("body", ["rm -rf ~/work\n# -----END PRIVATE KEY-----\necho hi\n", "echo hi\n# -----BEGIN PRIVATE KEY-----\nrm -rf ~/work\n"])
def test_a_lone_key_marker_hides_nothing(env, body):
    now = time.time()
    shown = top_run.view(env.conn, register(env, script(env, body=body), now=now), now)
    assert "rm -rf" in shown["content"] and not shown["masked"]


def test_masked_lines_are_counted_and_announced(env):
    body = "echo one\n: '-----BEGIN PRIVATE KEY-----\nrm -rf ~/work\n-----END PRIVATE KEY-----'\nAPI_TOKEN=abc_credential_to_mask\n"
    now = time.time()
    run_id = register(env, script(env, body=body), now=now)
    assert top_run.view(env.conn, run_id, now)["masked"] == 4
    warning, = [line for line in top_run.detail(env.conn, run_id, now)[1] if "가린 곳에 명령이" in getattr(line, "text", "")]
    assert "4줄을 가림" in warning.text and warning.bold


def test_request_that_lost_its_turn_waits_for_approval_again(env, monkeypatch):
    now = time.time()
    run_id = register(env, script(env), now=now)
    announce(env, now)
    queue_up(env, run_id, now)
    userrun._slot, begin = None, userrun.begin
    def taken(*args, **kw):
        userrun._slot = userrun._Slot("bbbbbb", time.monotonic())
        return begin(*args, **kw)
    monkeypatch.setattr(userrun, "begin", taken)
    batch._advance(env.conn, env.ch, now, quiet)
    assert run_id not in batch.queued() and not top_run.view(env.conn, run_id, now)["queued"]
    assert len(top_web_data._run_requests(env.conn, now)) == 1 and ran(env) == 0


def queue_up(env, run_id, now):
    """묶음 승인을 눌렀지만 앞 실행이 아직 도는 상태."""
    userrun._slot = userrun._Slot("aaaaaa", time.monotonic())
    with env.conn:
        return batch._run(env.conn, group(5, ""), userrun.load(env.conn)[0], SimpleNamespace(id="c1"), SimpleNamespace(ref=run_id),
                          f"telegram:{OWNER}", now)


def test_approved_request_that_waits_its_turn_is_not_shown_as_waiting(env, monkeypatch):
    now = time.time()
    run_id = register(env, script(env), now=now)
    announce(env, now)
    assert len(top_web_data._run_requests(env.conn, now)) == 1
    assert "줄 섬" in queue_up(env, run_id, now)
    item, = frame_rows(env, now)
    assert "승인됨 · 차례 대기" in item.text and "만료" not in item.text
    assert not top_web_data._run_requests(env.conn, now)  # nothing to answer
    app = app_on(run_id, monkeypatch)
    assert "승인됨 · 차례 대기" in app.detail[1][0].text
    press(app, X)
    assert "이미 승인한 요청" in app.message and row(env, run_id)["state"] == "announced"
    userrun._slot = None
    batch._advance(env.conn, env.ch, now, quiet)
    assert wait_for(lambda: userrun._slot is None) and row(env, run_id)["state"] == "done" and ran(env) == 1


def test_request_denied_just_before_it_queues_does_not_queue(env):
    now = time.time()
    run_id = register(env, script(env), now=now)
    announce(env, now)
    with env.conn:  # as another process would: listen still holds the pin
        env.conn.execute("UPDATE user_run SET state = 'canceled' WHERE id = ?", (run_id,))
    assert queue_up(env, run_id, now).startswith("⏭") and run_id not in batch.queued()


def test_view_reads_only(env):
    now = time.time()
    run_id = register(env, script(env), now=now)
    conn = store.connect_readonly(timeout=0.5)
    try:
        assert top_run.view(conn, run_id, now)["content"]
        assert top_run.view(conn, "ffffff", now) is None
    finally:
        conn.close()


# ---------- 거부 ----------

def test_tui_denies_after_two_presses_and_the_channel_says_where(env, monkeypatch):
    now = time.time()
    run_id = register(env, script(env), now=now)
    code = announce(env, now)
    app = app_on(run_id, monkeypatch)
    press(app, ENTER, X)  # Enter alone does nothing
    assert row(env, run_id)["state"] == "announced" and "Enter" in app.message
    press(app, ord("j"), ENTER)  # another key in between starts over
    assert row(env, run_id)["state"] == "announced"
    press(app, X, ENTER)
    got = row(env, run_id)
    assert got["state"] == "canceled" and got["error"] == "Top 에서 거부"
    assert "사용자가 거부·취소함: Top 에서 거부" in told(env)[-1]
    source, payload = env.conn.execute("SELECT source, payload FROM event_log WHERE kind = 'user_run' ORDER BY rowid DESC LIMIT 1").fetchone()
    assert source == "top" and json.loads(payload)["decided_by"] == "top:top"
    assert top.event_audience("user_run", source, payload) == "user"
    _, hit = type_code(env, code, now=now)
    assert hit.run is None and ran(env) == 0
    userrun.flush(env.conn, env.ch, now, log=quiet)
    assert any("Top 에서 거부" in text for _, _, text in env.ch.edits)
    press(app, X, ENTER)
    assert "이미 처리됨" in app.message


def test_second_press_after_a_while_starts_over(env, monkeypatch):
    run_id = register(env, script(env), now=time.time())
    app = app_on(run_id, monkeypatch)
    press(app, X)
    app.run_armed = (*app.run_armed[:3], time.time() - top_run.CONFIRM_SEC - 1)
    press(app, ENTER)
    assert row(env, run_id)["state"] == "requested"


def test_holding_the_key_never_confirms(env, monkeypatch):
    """키 반복이 늦게 시작해도(Mac 의 반복 지연 시간) 같은 키로는 확인되지 않음."""
    run_id = register(env, script(env), now=time.time())
    app = app_on(run_id, monkeypatch)
    for _ in range(40):
        if app.run_armed:
            app.run_armed = *app.run_armed[:3], app.run_armed[3] - 0.7
        press(app, X)
    assert row(env, run_id)["state"] == "requested"
    press(app, ENTER)
    assert row(env, run_id)["state"] == "canceled"


def test_busy_database_does_not_close_the_screen(env, monkeypatch):
    run_id = register(env, script(env), now=time.time())
    app = app_on(run_id, monkeypatch)
    def locked(*_):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(top_run, "deny", locked)
    press(app, X, ENTER)
    assert "바빠" in app.message and row(env, run_id)["state"] == "requested"


def test_denied_while_the_code_is_being_posted_says_where(env, monkeypatch):
    now = time.time()
    run_id = register(env, script(env), now=now)
    send = env.ch.send_document
    def denied_meanwhile(*args, **kw):
        with env.conn:
            assert top_run.deny(env.conn, run_id, now, "top")
        return send(*args, **kw)
    monkeypatch.setattr(env.ch, "send_document", denied_meanwhile)
    userrun.flush(env.conn, env.ch, now, log=quiet)
    assert any("Top 에서 거부" in text for _, _, text in env.ch.edits) and run_id not in userrun._pins


def test_channel_post_takes_no_text_from_the_record(env):
    now = time.time()
    run_id = register(env, script(env), now=now)
    announce(env, now)
    with env.conn:
        userrun.cancel(env.conn, run_id, now, "FORGED")
    userrun._retired.clear()
    userrun.flush(env.conn, env.ch, now, log=quiet)
    assert not any("FORGED" in text for _, _, text in env.ch.edits)


def test_approval_in_the_channel_and_denial_in_top_only_one_wins(env):
    now = time.time()
    run_id = register(env, script(env), now=now)
    message, hit = type_code(env, announce(env, now), now=now)
    with env.conn:
        assert not top_run.deny(env.conn, run_id, now, "top")
    assert execute(env, message, hit) == "done" and ran(env) == 1

    other = register(env, script(env, "b.sh"), now=now)
    code = announce(env, now)
    # Top is another process. This one must not hold the lock of listen while it waits for the database, so it is a real process here too.
    top_process = subprocess.Popen([sys.executable, "-c", "import sys, time; from stoner import store, top_run\nconn = store.connect()\n"
                                    "print('ready', flush=True); sys.stdin.readline()\nwith conn: print(top_run.deny(conn, sys.argv[1], time.time(), 'web'))", other],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert top_process.stdout.readline() == "ready\n"
    top_process.stdin.write("go\n")
    top_process.stdin.flush()
    _, hit = type_code(env, code, n=2, now=now)
    denied = top_process.communicate(timeout=20)[0].strip() == "True"
    assert denied is not (hit.run is not None)
    assert row(env, other)["state"] == ("canceled" if denied else "running")


# ---------- 웹 ----------

@pytest.fixture
def waiting_run(seeded, tmp_path):
    conn, _ = seeded
    folder = tmp_path / "scripts"
    folder.mkdir()
    path = folder / "job.sh"
    path.write_text("#!/bin/sh\necho SCRIPT_BODY\n")
    path.chmod(0o700)
    with conn:
        for key, value in {"run_enabled": "on", "run_chat": "telegram:-900", "run_dirs": str(folder), "run_allowed_users": "111"}.items():
            store.set_setting(conn, key, value)
            store.approve_setting(conn, key)
        run_id = userrun.request(conn, str(path), "RUN_SUMMARY", "web-sid", time.time())
        conn.execute("UPDATE user_run SET state = 'announced', announced_at = created_at WHERE id = ?", (run_id,))
    return conn, run_id


def state(conn, run_id):
    return conn.execute("SELECT state FROM user_run WHERE id = ?", (run_id,)).fetchone()[0]


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_web_reads_and_denies_only_with_an_operator_key(browser_api, waiting_run):
    conn, run_id = waiting_run
    path = f"/api/runs/{run_id}"
    listed = browser_api("/api/responses")[2]
    ask, = [r["ask"] for r in json.loads(listed)["rows"] if r["id"] == f"run:{run_id}"]
    assert ask["run"] == path and ask["note"] == "run"
    assert b"SCRIPT_BODY" not in listed and b"RUN_SUMMARY" not in listed
    plain, = [r["ask"] for r in json.loads(browser_api("/api/responses", operator=False)[2])["rows"] if r["id"] == f"run:{run_id}"]
    assert "run" not in plain and plain["note"] == "run"

    assert browser_api(path, token=False)[0] == 401
    assert browser_api(path, operator=False)[0] == 403
    status, _, body = browser_api(path)
    assert status == 200 and "SCRIPT_BODY" in json.loads(body)["content"]
    assert browser_api("/api/runs/ffffff")[0] == 404

    post = dict(method="POST", payload={}, same_origin=True)
    assert browser_api(path + "/deny", operator=False, **post)[0] == 403
    assert browser_api(path + "/deny", method="POST", payload={})[0] == 403  # no Origin
    assert browser_api(path + "/deny", method="POST", payload={"approve": True}, same_origin=True)[0] == 400
    assert state(conn, run_id) == "announced"
    assert browser_api(path + "/deny", **post)[0] == 200
    assert state(conn, run_id) == "canceled"
    assert browser_api(path + "/deny", **post)[0] == 409


def test_read_only_web_has_no_way_in(browser_api, waiting_run):
    conn, run_id = waiting_run
    assert all("run" not in r["ask"] for r in json.loads(browser_api("/api/responses")[2])["rows"] if r["id"].startswith("run:"))
    assert browser_api(f"/api/runs/{run_id}")[0] == 405
    assert browser_api(f"/api/runs/{run_id}/deny", method="POST", payload={}, same_origin=True)[0] in (403, 405)
    assert state(conn, run_id) == "announced"


@pytest.mark.parametrize("word", ["run", "allow", "", "deny/approve"])
def test_there_is_no_route_that_approves(waiting_run, word):
    conn, run_id = waiting_run
    with pytest.raises(top_web_write.Rejected):
        top_web_write.save(f"/api/runs/{run_id}/{word}", {})
    assert state(conn, run_id) == "announced"


@pytest.mark.parametrize("browser_api", [True], indirect=True)
def test_page_shows_the_script_and_denies_with_two_presses(waiting_run, dispatcher_page):
    page, expect = dispatcher_page
    conn, run_id = waiting_run
    page.goto(page.url.split("#")[0] + "?view=responses")
    page.locator(f'#rows [data-id="run:{run_id}"] .row-title').click()
    box = page.locator(".run-request")
    expect(box).to_have_count(1)
    assert "SCRIPT_BODY" not in page.content()  # read on demand only
    box.locator("summary").click()
    expect(box.locator("code")).to_contain_text("echo SCRIPT_BODY")
    expect(box).to_contain_text("not a basis for approval")
    for size in ({"width": 1080, "height": 680}, {"width": 390, "height": 844}):
        page.set_viewport_size(size)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert box.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    assert box.locator("button").count() == 1  # nothing here approves
    deny = box.locator("button")
    deny.click()
    expect(deny).to_have_text("Press again to deny")
    assert state(conn, run_id) == "announced"
    deny.dblclick()  # right after the first: still one press
    expect(deny).to_have_text("Press again to deny")
    assert state(conn, run_id) == "announced"
    page.wait_for_timeout(700)
    deny.click()
    expect(page.locator(f'#rows [data-id="run:{run_id}"]')).to_have_count(0)
    assert state(conn, run_id) == "canceled"
