"""여러 승인 대기를 한 번에 승인 (권한 확인 피로를 줄임). 규격: docs/spec/user-run-v1.md#묶음-승인

승인 전용 대화(userrun run_chat)에 열린 승인이 2건 이상이고 그중 낮음·중간이 하나라도 있으면 묶음 글 하나를 올림:
항목마다 위험도와 한 줄, 버튼 [✅ 낮음·중간 N건 모두 승인]. 높음은 목록에만 보이고 늘 따로 승인 (개별 2단계 확인).
대상:
- run: 승인 대화에 올라간 /run 스크립트 실행 요청 (userrun)
- risky: 승인 대화에 올라간 위험 권한 확인 (runask)
- ask: 일반 대화에 버튼으로 올라간 권한 확인 (remote). Bash 명령 원문이 없거나 잘렸으면 높음으로 봄 (내용을 모름)

지키는 것:
- 버튼 검증은 하나씩 승인과 같음 (userrun._press: 허용 사용자·설정 승인·승인 전용 대화·승인 사용자·버튼 켜짐)
  + 1회용 nonce(메모리에만) · 누른 글 = 묶음 글 · 버튼 모양(markup_ok, 바뀌었으면 묶음 무효) · 최근 인원 확인
- 묶음 글은 대화에 봇과 사용자만 있을 때만 올림 (항목 한 줄에 경로·명령 앞부분이 보임)
- 누른 순간 묶음 글에 보인 항목만 처리 (그 뒤 들어온 것은 안 함). 항목이 바뀌면 글을 새로 올리고 옛 버튼은 무효
- 항목마다 처리 때 다시 확인: 아직 열려 있고 안 만료됐는지, 권한 확인은 그 세션이 넘어가지 않았고 화면의 창이
  기록한 명령과 같은지 (remote._answer). 맞지 않으면 건너뛰고 결과에 적음
- /run 스크립트는 한 번에 하나만 돎 → 첫 것을 시작하고 나머지는 줄 세워 앞 실행이 끝나면 차례로
  (그때도 열려 있고 안 만료됐는지 다시 확인. 줄 선 동안 개별 버튼·코드로 따로 승인해도 됨)
- 항목마다 기록: event_log 'approval_batch' 한 줄 (묶음 ID·항목·누가·결과) + 실행 요청은 approved(via=batch)
- 처리한 항목의 개별 글은 다음 관리 회차에 고쳐 버튼을 내림 (위험 확인은 runask 가 원래대로 지움)"""
import hmac
import json
import secrets
import time
from dataclasses import dataclass, field

from stoner import i18n, runsummary
from stoner.channels import ChannelError

_EN = {
    "{n}번만 거부": "Decline item {n} only",
    "사용자가 묶음에서 거부함": "declined by the user in the batch",
    "처음 {when}": "first made {when}",
    "📦 승인 대기 {n}건 · 한 번에 승인": "📦 {n} approvals waiting · approve together",
    "🟢 낮음": "🟢 low", "🟡 중간": "🟡 medium", "🔴 높음": "🔴 high",
    "실행": "run", "위험 확인": "risky prompt", "권한 확인": "permission",
    "높음은 따로 승인 (각 글의 버튼·코드)": "high-risk items are approved one by one (each post's buttons or code)",
    "누르면 항목마다 다시 확인함 (만료·처리됨·화면의 창이 바뀐 것은 건너뜀) · 스크립트는 하나씩 차례로 실행":
        "each item is re-checked when pressed (expired, handled or changed prompts are skipped) · scripts run one at a time",
    "✅ 낮음·중간 {n}건 모두 승인": "✅ Approve all {n} low/medium",
    "묶음이 바뀜 → 아래 새 글": "the batch changed → see the new post below",
    "묶음 정리됨 (남은 승인이 1건 이하)": "batch closed (one or no approvals left)",
    "묶음 승인 꺼짐": "batch approval is off",
    "이미 처리됐거나 바뀐 묶음 버튼": "this batch button was already used or the batch changed",
    "승인 대화 인원을 아직 확인하지 못함 — 잠시 뒤 다시 누름": "approval chat members not confirmed yet — press again shortly",
    "📦 묶음 승인 결과 ({who})": "📦 batch approval result ({who})",
    "⏭ 높음 — 따로 승인": "⏭ high — approve separately",
    "⏭ 이미 처리됐거나 만료됨": "⏭ already handled or expired",
    "▶️ 실행 시작": "▶️ started",
    "⏳ 줄 섬 — 앞 실행이 끝나면 시작": "⏳ queued — starts when the previous run ends",
    "✅ 묶음 {n}건 처리": "✅ batch: {n} handled",
    "📦 묶음 승인으로 처리됨: {result}": "📦 handled by batch approval: {result}",
    "📦 묶음 승인 — 차례를 기다림 (앞 실행이 끝나면 시작)": "📦 batch approved — waiting for its turn (starts when the previous run ends)",
    "📦 묶음 승인 차례 → 실행 시작": "📦 batch turn → started",
    "📦 묶음 승인 차례였지만 실행 안 함: {why}": "📦 batch turn, but not run: {why}",
    "버튼이 바뀜 — 봇 토큰 유출 의심, 묶음 취소": "buttons were altered — possible bot token leak, batch cancelled",
}
t = i18n.translator(_EN)

MIN_ITEMS = 2
_ICON = {runsummary.LOW: "🟢 낮음", runsummary.MID: "🟡 중간", runsummary.HIGH: "🔴 높음"}
_KIND = {"run": "실행", "risky": "위험 확인", "ask": "권한 확인"}


@dataclass
class Item:
    kind: str       # run | risky | ask
    ref: str        # 실행 요청 ID · 권한 확인 token
    level: str
    label: str
    created_at: float
    expires_at: float


@dataclass
class Card:
    id: str
    nonce: str = field(repr=False)
    items: list
    channel: str
    thread_ref: str
    external_id: str | None = None
    shown: str = field(default="", repr=False)
    key: tuple = ()


_card: Card | None = None
_queue: list[tuple[str, str, str | None, str]] = []  # (실행 요청 ID, 승인한 사람, 누른 글, 묶음 ID) — 앞 실행이 끝나면 차례로
_edits: list[tuple[str, str, str]] = []              # (대화, 글, 새 본문) — 다음 flush 에 고침 (버튼 내림)
_state = {"repost": False}


def _lock():
    from stoner import userrun
    return userrun._lock


def reset() -> None:
    global _card
    with _lock():
        _card = None
        _queue.clear()
        _edits.clear()
        _state["repost"] = False


def unqueue(run_id: str) -> bool:
    """줄에 서 있던 실행 요청이면 줄에서 뺌 (만료될 때). 서 있었는지."""
    with _lock():
        before = len(_queue)
        _queue[:] = [q for q in _queue if q[0] != run_id]
        return len(_queue) < before


def queued() -> set[str]:
    with _lock():
        return {q[0] for q in _queue}


def repost() -> None:
    """/pending·/run 목록을 보면 다음 회차에 묶음 글을 맨 아래에 다시 올림."""
    with _lock():
        _state["repost"] = True


def _short(text: str, limit: int = 60) -> str:
    line = " ".join((text or "").split())
    return line if len(line) <= limit else line[:limit - 1] + "…"


def _ask_level(row: dict) -> str:
    if row.get("tool_name") == "Bash":
        return runsummary.analyze(row["command"]).level if row.get("command") else runsummary.HIGH
    return runsummary.MID  # 파일 편집 등: 화면 대조로 그 창에만 키를 넣음


def items(conn, cfg, now: float) -> list[Item]:
    """지금 묶을 수 있는 열린 승인 (줄 선 것·이미 가져간 것 제외)."""
    from stoner import remote, rerun, runask, userrun
    out: list[Item] = []
    with _lock():
        queued = {q[0] for q in _queue}
        pins = [p for p in userrun._pins.values()
                if p.id not in userrun._claimed and p.id not in queued and p.external_id and p.expires_at > now
                and p.channel == cfg.channel and p.thread_ref == cfg.chat]
        asks = [a for a in runask._asks.values()
                if a.external_id and a.expires_at > now and a.channel == cfg.channel and a.thread_ref == cfg.chat]
    created = {r[0]: (r[1], r[2]) for r in conn.execute(
        f"SELECT id, created_at, rowid FROM user_run WHERE id IN ({','.join('?' * len(pins))})", [p.id for p in pins])}
    # 등록 순서 = 실행 순서 (같은 시각이면 넣은 순서 rowid)
    for p in sorted(pins, key=lambda p: created.get(p.id, (float("inf"), 0))):
        if p.id not in created:
            continue
        level = runsummary.HIGH if p.armed else p.level
        first = rerun.made(conn, {"id": p.id, "created_at": created[p.id][0]})  # 다시 받은 요청이면 처음 만든 때도
        age = "" if first >= created[p.id][0] else " · " + t("처음 {when}", when=time.strftime("%m-%d %H:%M", time.localtime(first)))
        out.append(Item("run", p.id, level, f"#{p.id} `{userrun._plain(p.path)}` · {_short(p.summary)}{age}",
                        created[p.id][0], p.expires_at))
    for a in asks:
        rows = remote._rows(conn, "token = ?", (a.token,))
        what = _short(remote.shown(rows[0]), 50) if rows else ""
        out.append(Item("risky", a.token, runsummary.HIGH if a.armed else a.level,
                        f"{remote._name(conn, rows[0]['session_id']) if rows else a.token[:8]} · `{what}`",
                        rows[0]["created_at"] if rows else now, a.expires_at))
    offered = {a.token for a in asks}
    for row in remote._rows(conn, "state = 'sent' AND kind = 'permission' AND danger IS NULL AND external_id IS NOT NULL "
                                  "AND thread_ref IS NOT NULL AND created_at > ? ORDER BY created_at",
                            (now - remote.ttl(conn),)):
        if row["token"] in offered or remote._away_deferred(row) or row.get("mode") not in (None, "away"):
            continue
        if remote.hidden(row).hidden or remote.too_long(row):  # 가린 곳이 있으면 두 번 눌러야 하고, 긴 명령은 여기 다 안 보임 → 개별 글에서만
            continue
        what = remote.shown(row) if row.get("command") else "".join(remote.shown(row).strip().splitlines()[:1])
        out.append(Item("ask", row["token"], _ask_level(row),
                        f"{remote._name(conn, row['session_id'])} · {row['tool_name'] or ''} `{_short(what, 50)}`",
                        row["created_at"], row["created_at"] + remote.ttl(conn)))
    return out


def _text(its: list[Item]) -> str:
    ok = [i for i in its if i.level != runsummary.HIGH]
    lines = [t("📦 승인 대기 {n}건 · 한 번에 승인", n=len(its)), ""]
    lines += [f"{n}. {t(_ICON[i.level])} · {t(_KIND[i.kind])} · {i.label}" for n, i in enumerate(its, 1)]
    lines += [""]
    if len(ok) != len(its):
        lines.append(t("높음은 따로 승인 (각 글의 버튼·코드)"))
    lines.append(t("누르면 항목마다 다시 확인함 (만료·처리됨·화면의 창이 바뀐 것은 건너뜀) · 스크립트는 하나씩 차례로 실행"))
    return "\n".join(lines)


def _retire(ch, card: Card | None, why: str, log) -> None:
    if card is None or not card.external_id:
        return
    edit = getattr(ch, "edit_message", None)
    if edit is None:
        return
    try:
        edit(card.thread_ref, card.external_id, f"📦 {why}")
    except ChannelError as e:
        log(f"batch {card.id}: {e}")


def flush(conn, ch, now: float, log=lambda *_: None) -> None:
    """listen 관리 흐름 한 회차: 줄 선 실행 시작, 처리한 항목 글 고치기, 묶음 글 올리기·고치기·내리기."""
    global _card
    from stoner import userrun
    _advance(conn, ch, now, log)
    with _lock():
        edits, _edits[:] = list(_edits), []
    edit = getattr(ch, "edit_message", None)
    for thread, ext, text in edits:
        if edit is None:
            break
        try:
            edit(thread, ext, text)
        except ChannelError as e:
            log(f"batch edit {ext}: {e}")
    cfg, _ = userrun.load(conn, ch.name)
    usable = cfg is not None and userrun.buttons_on(conn) and bool(getattr(ch, "send_buttons", None))
    its = items(conn, cfg, now) if usable else []
    show = len(its) >= MIN_ITEMS and any(i.level != runsummary.HIGH for i in its)
    window = userrun._num(conn, "run_batch_window_sec", 120, 0, 600)
    key = tuple((i.kind, i.ref, i.level, i.expires_at) for i in its)
    with _lock():
        old, again = _card, _state["repost"]
        _state["repost"] = False
        if show and not again and old is None:
            show = now >= min(i.created_at for i in its if i.level != runsummary.HIGH) + window
        if old is not None and old.key == key and show and not again:
            return
        _card = None
    if not show:
        _retire(ch, old, t("묶음 정리됨 (남은 승인이 1건 이하)") if usable else t("묶음 승인 꺼짐"), log)
        return
    try:
        if userrun.crowd(ch, cfg.chat):  # 다른 사람이 있는 대화에는 올리지 않음
            _retire(ch, old, t("묶음 승인 꺼짐"), log)
            return
    except ChannelError as e:
        log(f"batch: {e}")
        return
    _retire(ch, old, t("묶음이 바뀜 → 아래 새 글"), log)
    card = Card(secrets.token_hex(4), userrun.new_nonce(), its, cfg.channel, cfg.chat, key=key)
    n = sum(1 for i in its if i.level != runsummary.HIGH)
    buttons = [[(t("✅ 낮음·중간 {n}건 모두 승인", n=n), f"{userrun.BUTTON}:b:{card.id}:{card.nonce}:y")]]
    buttons += [[(t("{n}번만 거부", n=index + 1), f"{userrun.BUTTON}:b:{card.id}:{card.nonce}:n{index}")]
                for index, item in enumerate(its) if item.level != runsummary.HIGH]
    card.shown = userrun.markup_of(buttons)
    try:
        card.external_id = userrun.post_code(ch, card.thread_ref, _text(its), buttons)
    except ChannelError as e:
        log(f"batch: {e}")
        return
    if not card.external_id:
        return
    with _lock():
        _card = card
    log(f"batch {card.id}: {len(its)}건 ({n}건 승인 가능) → 승인 전용 대화")


def _audit(conn, now: float, card: Card, item: Item, approver: str, ext: str | None, result: str) -> None:
    payload = {"batch": card.id, "kind": item.kind, "ref": item.ref, "level": item.level, "approved_by": approver,
               "approved_ext": ext, "result": result}
    conn.execute("INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) "
                 "VALUES (?, NULL, 'approval_batch', ?, ?, 'listen')",
                 (now, f"batch {card.id} {item.kind} {item.ref}: {result}"[:200], json.dumps(payload, ensure_ascii=False)))


def press(conn, m, cfg, ref: str, nonce: str, act: str, now: float, tap, data: str = ""):
    """묶음 버튼 (userrun._press 가 사용자·대화·버튼 켜짐 검증을 마친 뒤 부름). userrun.Hit."""
    global _card
    from stoner import remote, runask, userrun
    with _lock():
        card = _card
        if (card is None or min(i.expires_at for i in card.items) <= now or card.id != ref or not hmac.compare_digest(card.nonce, nonce)
                or not m.reply_to_ext or m.reply_to_ext != card.external_id or m.channel != card.channel
                or cfg.chat != card.thread_ref):
            return tap(t("이미 처리됐거나 바뀐 묶음 버튼"), m)
        decline = act != "y"
        if decline:
            index = int(act[1:]) if act.startswith("n") and act[1:].isdigit() else -1
            if not 0 <= index < len(card.items) or card.items[index].level == runsummary.HIGH:
                return tap(t("이미 처리됐거나 바뀐 묶음 버튼"), m)
        selected = [card.items[index]] if decline else card.items
        if not userrun.markup_ok(m, card.shown, data):  # 버튼이 몰래 바뀜 (봇 토큰 유출 의심) → 묶음 무효
            _card = None
            why = t("버튼이 바뀜 — 봇 토큰 유출 의심, 묶음 취소")
            userrun._log(f"batch {card.id} 버튼 바뀜 감지: {m.channel}:{m.author_id} ({m.external_id})")
            return userrun.Hit(None, callback=userrun.t("거부: {why}", why=why), edit=f"📦 {why}")
    if not runask.crowd_fresh(now):
        return tap(t("승인 대화 인원을 아직 확인하지 못함 — 잠시 뒤 다시 누름"), m)
    with _lock():
        if _card is not card:
            return tap(t("이미 처리됐거나 바뀐 묶음 버튼"), m)
        _card = None  # 1회용
    approver = f"{m.channel}:{m.author_id}"
    userrun._log(f"batch {card.id} 승인: {approver} ({m.external_id}) {len(card.items)}건")
    claim, lines, done = None, [], 0
    for item in selected:
        ok = False  # 실제로 시작·줄 세움·허용됨 (결과 글의 '처리' 개수)
        if item.level == runsummary.HIGH:
            result = t("⏭ 높음 — 따로 승인")
        elif item.kind == "run" and decline:
            why = t("사용자가 묶음에서 거부함")
            ok = userrun.cancel(conn, item.ref, now, why, tell=True, refused=True)
            result = why if ok else t("⏭ 이미 처리됐거나 만료됨")
        elif item.kind == "run":
            result = _run(conn, m, cfg, card, item, approver, now)
            if isinstance(result, userrun.Pin):
                claim, result = result, t("▶️ 실행 시작")
            ok = not result.startswith("⏭")
        elif item.kind == "risky":
            with _lock():
                ask = runask._asks.pop(item.ref, None)
            result = (runask.answer(conn, m.channel, cfg.chat, ask, decline, now).partition(": ")[2] or "?") if ask \
                else t("⏭ 이미 처리됐거나 만료됨")
        else:
            rows = remote._rows(conn, "token = ?", (item.ref,))
            row = rows[0] if rows else None
            if row is None or row["state"] != "sent" or row["danger"] or row["kind"] != "permission" \
                    or _ask_level(row) == runsummary.HIGH:
                result = t("⏭ 이미 처리됐거나 만료됨")
            elif why := remote.refused(row, "n" if decline else "y", now):
                result = "⏭ " + why
            elif not decline and remote.hidden(row).hidden:  # 두 번 눌러야 하는 것은 묶어서 허용하지 않음
                result = t("⏭ 높음 — 따로 승인")
            else:
                result, edit = remote._answer(conn, row, "n" if decline else "y", now)
                if edit and row.get("external_id") and row.get("thread_ref"):
                    with _lock():
                        _edits.append((row["thread_ref"], row["external_id"], edit))
        if item.kind in ("risky", "ask") and not result.startswith("⏭"):
            got = conn.execute("SELECT state, answer FROM remote_ask WHERE token = ?", (item.ref,)).fetchone()
            ok = bool(got) and tuple(got) == ("done", "n" if decline else "y")  # 화면에 창 없음·키 입력 실패·만료는 처리로 안 셈
        done += ok
        _audit(conn, now, card, item, approver, m.external_id, result)
        lines.append(f"{t(_ICON[item.level])} · {item.label} — {result}")
    text = "\n".join([t("📦 묶음 승인 결과 ({who})", who=approver), "", *lines])
    return userrun.Hit(None, claim=claim, callback=t("✅ 묶음 {n}건 처리", n=done), edit=text)


def _named(pin, text: str) -> str:
    """결과 글이 이 글에 답장으로 달림 → 어느 스크립트인지 보이게."""
    from stoner import userrun
    return f"{text} · #{pin.id} `{userrun._plain(userrun._clean(pin.path.rsplit('/', 1)[-1], 60))}`"


def _run(conn, m, cfg, card: Card, item: Item, approver: str, now: float):
    """실행 요청 하나: 자리가 비었으면 바로 시작 (Pin 을 돌려줌), 아니면 줄 세움. 못 하면 이유 글."""
    from stoner import userrun
    # 자리 확인과 시작을 한 잠금 안에서 (userrun._lock 은 RLock, begin 도 같은 잠금): 그 사이 다른 실행이 끼어들어
    # '진행 중' 으로 건너뛰는 일 없이, 자리가 차 있으면 늘 줄에 섬
    with _lock():
        pin = userrun._pins.get(item.ref)
        if pin is None or pin.expires_at <= now or pin.armed:
            return t("⏭ 이미 처리됐거나 만료됨")
        if userrun._slot is not None:
            # 상태는 그대로 두고 승인한 때만 남김: 다른 프로세스(Top)가 '승인을 기다리는 중' 으로 보이지 않게. 줄과 실행은 메모리로만 정함
            if conn.execute("UPDATE user_run SET approved_at = ? WHERE id = ? AND state = 'announced'", (now, pin.id)).rowcount != 1:
                return t("⏭ 이미 처리됐거나 만료됨")
            _queue.append((pin.id, approver, m.external_id, card.id))
            if pin.external_id:
                _edits.append((pin.thread_ref, pin.external_id, _named(pin, t("📦 묶음 승인 — 차례를 기다림 (앞 실행이 끝나면 시작)"))))
            pin.nonce = None  # 개별 버튼은 내림 (코드 입력은 그대로 받음)
            return t("⏳ 줄 섬 — 앞 실행이 끝나면 시작")
        if why := userrun.begin(conn, pin, m.channel, cfg.chat, approver, m.external_id, now, via="batch",
                                batch=card.id):
            return f"⏭ {why}"
        if pin.external_id:
            _edits.append((pin.thread_ref, pin.external_id, _named(pin, t("📦 묶음 승인으로 처리됨: {result}", result=t("▶️ 실행 시작")))))
    return pin


def _advance(conn, ch, now: float, log) -> None:
    """앞 실행이 끝났으면 줄의 다음 것을 시작 (그때 다시 확인: 열려 있고 안 만료됐는지)."""
    import threading
    from stoner import userrun
    while True:
        with _lock():
            if userrun._slot is not None or not _queue:
                return
            run_id, approver, ext, batch_id = _queue.pop(0)
            pin = userrun._pins.get(run_id)
        if pin is None:  # 줄 선 동안 따로 승인·취소·만료됨
            continue
        with conn:
            why = userrun.begin(conn, pin, pin.channel, pin.thread_ref, approver, ext, now, via="batch", batch=batch_id)
            if why:  # 줄에서 빠졌는데 아직 열려 있으면 다시 승인을 기다리는 것 → Top 에 '차례 대기' 로 남지 않게
                conn.execute("UPDATE user_run SET approved_at = NULL WHERE id = ? AND state = 'announced'", (run_id,))
            conn.execute("INSERT INTO event_log (ts, work_unit_id, kind, summary, payload, source) "
                         "VALUES (?, NULL, 'approval_batch', ?, ?, 'listen')",
                         (now, f"batch {batch_id} run {run_id}: {why or 'started'}"[:200],
                          json.dumps({"batch": batch_id, "kind": "run", "ref": run_id, "approved_by": approver,
                                      "result": why or "started", "queued": True}, ensure_ascii=False)))
        note = t("📦 묶음 승인 차례였지만 실행 안 함: {why}", why=why) if why else t("📦 묶음 승인 차례 → 실행 시작")
        try:
            if pin.external_id and getattr(ch, "edit_message", None):
                ch.edit_message(pin.thread_ref, pin.external_id, _named(pin, note))
        except ChannelError as e:
            log(f"batch run #{run_id}: {e}")
        log(f"batch {batch_id} run #{run_id}: {why or '시작'}")
        if why:
            continue
        threading.Thread(target=userrun._run_thread, args=(ch.name, pin, pin.external_id, log), daemon=True).start()
        return
