"""Top(TUI·웹)에서 기다리는 실행 요청(stoner run request) 보기·거부 (규격: docs/spec/user-run-v1.md).

여기서는 승인할 수 없음. 승인은 지금처럼 승인 전용 대화의 코드·버튼으로만: 코드와 실행할 내용은 listen 메모리에만 있음.
거부는 줄이는 쪽이라 `stoner run cancel` 과 같은 길(userrun.cancel)을 씀 → 채널에서 동시에 승인해도 DB 갱신 하나만 이김.

보이는 것은 DB 의 기록과 지금 디스크의 파일임. 같은 사용자 권한의 프로세스가 고칠 수 있으므로 승인 근거로 쓰지 않음
(승인은 listen 이 고정한 내용을 올린 승인 대화의 글을 보고 함)."""
import re
import sqlite3
import time
from pathlib import Path

from stoner import i18n, incident, memo, report, runsummary, store, userrun

_EN = {
    "실행 승인 {n}": "Run approval {n}",
    "알림 준비 중": "being announced",
    "{when} 만료": "expires {when}",
    "실행 요청 #{id}": "Run request #{id}",
    "기록 없음": "No record",
    "승인됨 · 차례 대기": "approved · waiting its turn",
    "승인됨 · 차례 대기 (앞 실행이 끝나면 시작) · 거두려면 x": "Approved · waiting its turn (starts when the run before it ends) · x withdraws it",
    "#{id} 는 이미 승인한 요청. 거두려면 x 를 한 번 더": "#{id} is already approved. Press x again to withdraw it",
    "저장소가 바빠 #{id} 를 거부하지 못함 → 다시 누를 것": "The database is busy, so #{id} was not denied → try again",
    "이미 끝난 요청 (상태: {state})": "This request is already closed (state: {state})",
    "승인은 승인 전용 대화에서 · 여기서는 x 로 거부": "Approve in the run approval chat · x denies it here",
    "아래는 DB 기록과 지금 파일이라 승인 근거가 아님. 승인할 때는 승인 대화의 글을 볼 것":
        "What follows is the stored record and the file as it is now, not a basis for approval. To approve, read the post in the approval chat",
    "등록한 쪽    {who} (스스로 적은 값)": "Registered by  {who} (self-declared)",
    "주장         {text}": "Claim          {text}",
    "파일         {path}": "File           {path}",
    "크기 {size} · sha256 {sha}": "Size {size} · sha256 {sha}",
    "등록 {made} · 만료 {until}": "Registered {made} · expires {until}",
    "파일 내용 ({n}줄, 등록 때와 같음)": "File content ({n} lines, same as registered)",
    "비밀값 모양은 가림": "values that look like secrets are masked",
    "파일 내용을 보일 수 없음: {why}": "Cannot show the file: {why}",
    "등록 뒤 파일이 바뀜 → 승인해도 실행되지 않음": "The file changed after it was registered → it will not run even if approved",
    "#{id} 를 거부하려면 x 를 한 번 더": "Press x again to deny #{id}",
    "#{id} 거부함 · 등록한 세션에 알림": "Denied #{id} · the session that registered it was told",
    "#{id} 는 이미 처리됨": "#{id} was already handled",
}
t = i18n.translator(_EN)

CONFIRM_SEC = 10.0  # TUI 에서 x 를 두 번째로 누를 때까지
QUEUED = "run_queued"  # 상세 화면 첫 줄의 종류: 이미 승인한 요청
HOLD_SEC = 0.6      # 이보다 빨리 다시 온 키는 누르고 있는 것(키 반복)이라 두 번째로 치지 않음


def waiting(conn, now: float) -> list[dict]:
    marks = ",".join("?" * len(userrun.OPEN))
    return userrun._rows(conn, f"state IN ({marks}) AND expires_at > ? ORDER BY created_at, id", (*userrun.OPEN, now))


def mask(text: str) -> str:
    """화면에 내보내기 전에 비밀값 모양을 가림 (개인 키 블록은 실행 출력의 규칙에만 있어 둘을 함께 씀)."""
    return userrun.redact_output(incident.scrub_credentials(text))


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
             "content": None, "masked": False, "lines": 0, "brief": [], "problem": None}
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
    shown["content"] = mask(text)
    shown["masked"] = shown["content"] != text
    shown["lines"] = len(text.splitlines())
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
    lines += ["", *body(t("아래는 DB 기록과 지금 파일이라 승인 근거가 아님. 승인할 때는 승인 대화의 글을 볼 것"))]
    if shown["problem"]:
        return title, [*lines, "", *body("⚠ " + shown["problem"])]
    lines += ["", *(part for line in shown["brief"] for part in body(line)), ""]
    head = t("파일 내용 ({n}줄, 등록 때와 같음)", n=shown["lines"]) + (" · " + t("비밀값 모양은 가림") if shown["masked"] else "")
    return title, [*lines, top.heading(head), *body(shown["content"].rstrip("\n").expandtabs(4), "  ")]


def tui_key(app, key: int) -> bool:
    """상세 화면의 x: 두 번 눌러 거부. 다른 키를 누르면 처음부터."""
    run_id, now = app.detail[3], time.time()
    armed, app.run_deny = app.run_deny, None
    if key != ord("x"):
        return False
    if armed is None or armed[0] != run_id or not HOLD_SEC <= now - armed[1] <= CONFIRM_SEC:
        app.run_deny = run_id, now
        approved = any(getattr(line, "kind", None) == QUEUED for line in app.detail[1])
        app.message = t("#{id} 는 이미 승인한 요청. 거두려면 x 를 한 번 더", id=run_id) if approved else t("#{id} 를 거부하려면 x 를 한 번 더", id=run_id)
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
