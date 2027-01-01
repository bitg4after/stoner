"""Top(TUI·웹)에서 기다리는 실행 요청(stoner run request) 보기·거부 (규격: docs/spec/user-run-v1.md).

승인은 켜 두었을 때만(`run_top_approve`) listen 에 청함: 판정과 실행은 listen 이 메모리에 고정한 내용으로 함 (top_approve).
거부는 줄이는 쪽이라 `stoner run cancel` 과 같은 길(userrun.cancel)을 씀 → 채널에서 동시에 승인해도 DB 갱신 하나만 이김.

보이는 것은 DB 의 기록과 지금 디스크의 파일임. 같은 사용자 권한의 프로세스가 고칠 수 있으므로 그것만으로는 승인 근거가 아님
→ 승인할 때 화면에 보인 내용의 sha256 을 listen 이 고정한 것과 대조함."""
import curses
import re
import sqlite3
import time
from pathlib import Path

from stoner import i18n, incident, memo, report, runsummary, store, top_approve, userrun

_EN = {
    "실행 승인 {n}": "Run approval {n}",
    "알림 준비 중": "being announced",
    "{when} 만료": "expires {when}",
    "실행 요청 #{id}": "Run request #{id}",
    "기록 없음": "No record",
    "[비밀값 {n}줄 가림]": "[{n} lines of a secret masked]",
    "⚠ 아래 내용에서 {n}줄을 가림 · 가린 곳에 명령이 있을 수 있음 → 원문은 승인 전용 대화에서 보고 승인":
        "⚠ {n} lines below are masked · they may hold commands → read the original and approve in the run approval chat",
    "승인됨 · 차례 대기": "approved · waiting its turn",
    "승인됨 · 차례 대기 (앞 실행이 끝나면 시작) · 거두려면 x": "Approved · waiting its turn (starts when the run before it ends) · x withdraws it",
    "#{id} 는 이미 승인한 요청. 거두려면 Enter": "#{id} is already approved. Press Enter to withdraw it",
    "저장소가 바빠 #{id} 를 거부하지 못함 → 다시 누를 것": "The database is busy, so #{id} was not denied → try again",
    "이미 끝난 요청 (상태: {state})": "This request is already closed (state: {state})",
    "승인은 승인 전용 대화에서 · 여기서는 x 로 거부": "Approve in the run approval chat · x denies it here",
    "a 승인 · x 거부 (누른 뒤 Enter) · 승인 전용 대화에서도 됨": "a approves · x denies (then Enter) · the run approval chat works too",
    "여기서는 승인할 수 없음 → 승인 전용 대화에서": "It cannot be approved here → use the run approval chat",
    "#{id} 를 승인하려면 Enter": "Press Enter to approve #{id}",
    "확인 시간이 지났거나 내용이 바뀜 → 처음부터 다시": "Too late, or the content changed → start again",
    "설명과 등록한 쪽은 확인되지 않은 글. 실행되는 것은 아래 파일 내용":
        "The claim and the sender are unverified. What runs is the file content below",
    "아래는 DB 기록과 지금 파일이라 승인 근거가 아님. 승인할 때는 승인 대화의 글을 볼 것":
        "What follows is the stored record and the file as it is now, not a basis for approval. To approve, read the post in the approval chat",
    "등록한 쪽    {who} (스스로 적은 값)": "Registered by  {who} (self-declared)",
    "주장         {text}": "Claim          {text}",
    "파일         {path}": "File           {path}",
    "크기 {size} · sha256 {sha}": "Size {size} · sha256 {sha}",
    "등록 {made} · 만료 {until}": "Registered {made} · expires {until}",
    "파일 내용 ({n}줄, 등록 때와 같음)": "File content ({n} lines, same as registered)",
    "파일 내용을 보일 수 없음: {why}": "Cannot show the file: {why}",
    "등록 뒤 파일이 바뀜 → 승인해도 실행되지 않음": "The file changed after it was registered → it will not run even if approved",
    "#{id} 를 거부하려면 Enter": "Press Enter to deny #{id}",
    "#{id} 거부함 · 등록한 세션에 알림": "Denied #{id} · the session that registered it was told",
    "#{id} 는 이미 처리됨": "#{id} was already handled",
}
t = i18n.translator(_EN)

CONFIRM_SEC = 10.0  # TUI 에서 Enter 로 확인할 때까지
CONTENT = "run_content"  # 상세 화면의 파일 내용 머리줄 (ref = 보인 내용의 sha256)
QUEUED = "run_queued"  # 상세 화면 첫 줄의 종류: 이미 승인한 요청
ENTER = (10, 13, curses.KEY_ENTER)  # 확인 키. 같은 키 두 번이 아닌 것은, 터미널에서는 길게 누른 것과 두 번 누른 것을 구분할 수 없어서


def waiting(conn, now: float) -> list[dict]:
    marks = ",".join("?" * len(userrun.OPEN))
    return userrun._rows(conn, f"state IN ({marks}) AND expires_at > ? ORDER BY created_at, id", (*userrun.OPEN, now))


_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S)


def masked(text: str) -> tuple[str, int]:
    """화면에 내보낼 글과 가린 줄 수. 개인 키는 시작과 끝이 다 있는 블록만 가림: 표시 한 줄만 적어 나머지 명령을 숨기지 못하게."""
    blocks = [m.group().count("\n") + 1 for m in _KEY_BLOCK.finditer(text)]
    text = _KEY_BLOCK.sub(lambda m: t("[비밀값 {n}줄 가림]", n=m.group().count("\n") + 1), text)
    shown = userrun.redact_output(incident.scrub_credentials(text), cut=False)
    before, after = text.split("\n"), shown.split("\n")
    changed = sum(a != b for a, b in zip(before, after)) + abs(len(before) - len(after))
    return shown, sum(blocks) + changed


def mask(text: str) -> str:
    return masked(text)[0]


def _line(text: str | None, limit: int = userrun.SUMMARY_MAX) -> str:
    return mask(userrun._clean(text or "", limit))


def queued(row: dict) -> bool:
    """이미 승인했고 앞 실행이 끝나기를 기다리는 요청 (batch._run 이 남긴 표시. 보기용이고 실행 여부와 무관)."""
    return row["state"] == "announced" and row["approved_at"] is not None


def view(conn, run_id: str, now: float) -> dict | None:
    """요청 한 건. 파일은 허용 폴더 안의 것만 읽고(userrun.inspect), 등록 때와 sha256 이 같을 때만 내용을 보임. DB 에 쓰지 않음."""
    from stoner import ingress
    rows = userrun._rows(conn, "id = ?", (run_id,))
    if not rows:
        return None
    row = rows[0]
    shown = {"id": row["id"], "open": row["state"] in userrun.OPEN and row["expires_at"] > now, "state": row["state"], "queued": queued(row),
             "summary": _line(row["summary"]), "path": _line(row["path"], 1000), "sha256": row["sha256"], "size": row["size"],
             "who": _line(ingress._sender_label(conn, row["requester"])), "created": row["created_at"], "expires": row["expires_at"],
             "approve": None, "content": None, "masked": 0, "lines": 0, "brief": [], "problem": None}
    if not shown["open"]:
        return shown
    cfg, why = userrun.load(conn, approved=store.command_approved_view)
    try:
        if cfg is None:
            raise ValueError(why)
        path, data, sha = userrun.inspect(cfg, row["path"])
        if str(path) != row["path"] or sha != row["sha256"]:
            raise ValueError(t("등록 뒤 파일이 바뀜 → 승인해도 실행되지 않음"))
    except (ValueError, OSError) as e:
        shown["problem"] = t("파일 내용을 보일 수 없음: {why}", why=_line(str(e), 600))
        return shown
    text = data.decode("utf-8")
    shown["content"], shown["masked"] = masked(text)
    shown["lines"] = len(text.splitlines())
    if row["state"] == "announced" and not shown["queued"] and not shown["masked"]:  # 가린 자리에 명령을 숨길 수 있음 → 원문이 보이는 승인 대화에서만
        shown["approve"] = top_approve.method(conn)
    shown["brief"] = [mask(line) for line in runsummary.lines(userrun.summarize(data))]
    return shown


def deny(conn, run_id: str, now: float, where: str) -> bool:
    """사용자가 Top 에서 거부 (where: userrun.DENIED_AT 의 키). 이미 승인·취소됐으면 False. 커밋은 부른 쪽.
    채널의 코드 글은 listen 이 다음 회차에 고침 (userrun.flush)."""
    return userrun.cancel(conn, run_id, now, userrun.t(userrun.DENIED_AT[where]), tell=True, source=where, refused=True,
                          decided_by=f"top:{where}")


# ---------- TUI ----------

def items(conn, now: float) -> list:
    """할 일 탭 맨 위에 붙는 줄 (top.task_section 과 같은 열)."""
    from stoner import ingress, top
    rows = waiting(conn, now)
    out = []
    for i, row in enumerate(rows):
        label = t("실행 승인 {n}", n=len(rows))
        item = top.cell_item([
            (label if i == 0 else "", "warn"), (f"#{row['id']}", "id"),
            (f"{_line(Path(row['path']).name, 60)} · {_line(row['summary'])}", ""),
            (top.fit(_line(ingress._sender_label(conn, row["requester"])), 24), "muted"),
            (report.ago(row["created_at"], now), "time"),
            (t("승인됨 · 차례 대기"), "muted") if queued(row) else
            (t("알림 준비 중") if row["state"] == "requested" else t("{when} 만료", when=userrun._clock(row["expires_at"])), "warn"),
        ], "run", row["id"], bold=True)
        item.group = (label, "warn")
        out.append(item)
    return out


def detail(conn, run_id: str, now: float, cols: int = 0) -> tuple[str, list]:
    from stoner import top
    shown, title = view(conn, run_id, now), t("실행 요청 #{id}", id=run_id)
    if shown is None:
        return title, [t("기록 없음")]

    def body(text: str, indent: str = "") -> list[str]:
        return [part for raw in text.split("\n") for part in (memo.wrap(indent + raw, cols, indent + "  ") if cols else [indent + raw])]

    lines = body(t("승인됨 · 차례 대기 (앞 실행이 끝나면 시작) · 거두려면 x") if shown["open"] and shown["queued"]
                 else t("a 승인 · x 거부 (누른 뒤 Enter) · 승인 전용 대화에서도 됨") if shown["open"] and shown["approve"]
                 else t("승인은 승인 전용 대화에서 · 여기서는 x 로 거부") if shown["open"]
                 else t("이미 끝난 요청 (상태: {state})", state=shown["state"]))
    if shown["open"] and shown["queued"]:
        lines[0] = top.Item(lines[0], QUEUED)
    lines += ["", *body(t("주장         {text}", text=shown["summary"])), *body(t("파일         {path}", path=shown["path"])),
              *body(t("크기 {size} · sha256 {sha}", size=userrun._size(shown["size"]), sha=shown["sha256"])),
              *body(t("등록한 쪽    {who} (스스로 적은 값)", who=shown["who"])),
              t("등록 {made} · 만료 {until}", made=report.ago(shown["created"], now), until=userrun._clock(shown["expires"]))]
    if not shown["open"]:
        return title, lines
    lines += ["", *body(t("설명과 등록한 쪽은 확인되지 않은 글. 실행되는 것은 아래 파일 내용") if shown["approve"]
                         else t("아래는 DB 기록과 지금 파일이라 승인 근거가 아님. 승인할 때는 승인 대화의 글을 볼 것"))]
    if shown["problem"]:
        return title, [*lines, "", *body("⚠ " + shown["problem"])]
    warning = body(t("⚠ 아래 내용에서 {n}줄을 가림 · 가린 곳에 명령이 있을 수 있음 → 원문은 승인 전용 대화에서 보고 승인", n=shown["masked"])) if shown["masked"] else []
    lines += ["", *(part for line in shown["brief"] for part in body(line)), ""]
    lines += [*(top.heading(line) for line in warning), *([""] if warning else [])]
    head = t("파일 내용 ({n}줄, 등록 때와 같음)", n=shown["lines"])
    title_line = top.heading(head, CONTENT, shown["sha256"]) if shown["approve"] else top.heading(head)
    return title, [*lines, title_line, *body(shown["content"].rstrip("\n").expandtabs(4), "  ")]


def tui_key(app, key: int) -> bool:
    """상세 화면의 a(승인)·x(거부): 누른 뒤 Enter. 다른 키를 누르거나 그 사이 보이는 파일이 바뀌면 처음부터."""
    run_id, now = app.detail[3], time.time()
    armed, app.run_armed = app.run_armed, None
    sha = next((line.ref for line in app.detail[1] if getattr(line, "kind", None) == CONTENT), None)
    if key in ENTER:
        if armed is None:
            return False
        key, asked = armed[0], armed[1:3]
        if asked != (run_id, sha) or now - armed[3] > CONFIRM_SEC:
            app.message = t("확인 시간이 지났거나 내용이 바뀜 → 처음부터 다시")
            return True
    elif key not in (ord("a"), ord("x")):
        return False
    elif key == ord("a") and sha is None:
        app.message = t("여기서는 승인할 수 없음 → 승인 전용 대화에서")
        return True
    else:
        app.run_armed = key, run_id, sha, now
        approved = any(getattr(line, "kind", None) == QUEUED for line in app.detail[1])
        app.message = t("#{id} 를 승인하려면 Enter", id=run_id) if key == ord("a") \
            else t("#{id} 는 이미 승인한 요청. 거두려면 Enter", id=run_id) if approved \
            else t("#{id} 를 거부하려면 Enter", id=run_id)
        return True
    if key == ord("a"):
        app.message = top_approve.request(run_id, sha, "tui")[1]
        app.reload()
        return True
    try:
        conn = store.connect()
        try:
            with conn:
                done = deny(conn, run_id, now, "top")
        finally:
            conn.close()
    except sqlite3.OperationalError:  # 다른 프로세스가 오래 쓰는 중: 화면을 끄지 않음
        app.message = t("저장소가 바빠 #{id} 를 거부하지 못함 → 다시 누를 것", id=run_id)
        return True
    app.message = t("#{id} 거부함 · 등록한 세션에 알림", id=run_id) if done else t("#{id} 는 이미 처리됨", id=run_id)
    app.reload()
    return True


# ---------- 웹 ----------

def web_path(run_id: str) -> str | None:
    return f"/api/runs/{run_id}" if re.fullmatch(r"[0-9a-f]{6}", run_id) else None
