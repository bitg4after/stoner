"""위험 권한 확인을 사용자 승인 전용 대화(userrun 의 run_chat)로 (규격: docs/spec/remote-answer-v1.md).

remote.py 는 위험 분류(삭제·push·권한·비밀값 등)에 걸린 권한 확인을 일반 대화에 '내용 가림·버튼 없음' 으로만 알림.
사용자 승인 원격 실행을 쓸 수 있는 상태(userrun.load)이고 승인 전용 대화에 봇과 사용자만 있으면(userrun.crowd),
그 대화에 Bash 명령 원문(비밀값 모양은 가림)과 1회용 코드를 올리고, 사용자가 그 대화에 `/run <코드>`(허용)·`/run no <코드>`(거부)를
직접 입력해야 확인 창에 키를 넣음. 일반 대화·dispatcher 에는 여전히 가린 알림만 감.

지키는 것 (userrun 과 같은 방식):
- 대상은 Bash 만: 확인 창이 실행할 것 전체를 글로 보여 줄 수 있는 도구. 파일 도구는 경로만 있고 넣을 내용이 안 보이며,
  MCP·WebFetch 는 화면 대조(_shows)가 확인 창 문구뿐이라 대상 아님. 에이전트가 쓴 설명은 보이지 않음 (명령 원문만)
- 코드는 이 listen 프로세스 메모리(_asks)와 승인 전용 대화 글에만. DB·로그·dispatcher 글에 남기지 않음
  (DB 에는 승인 대화에 올린 글 위치만 남겨, listen 이 다시 뜨면 그 글을 '무효' 로 고침)
- 코드 입력은 userrun.channel_command 의 검증(허용 사용자 → 설정 승인 → 승인 전용 대화 → 직접 입력 → 승인 사용자)을 거친
  `/run <코드>` 만 (코드만 입력은 거부: `no` 를 빠뜨린 거부가 허용이 되지 않게). 그때 run_chat 이 올린 대화와 같아야 하고,
  최근(CROWD_FRESH) 확인한 대화 인원이 2명이어야 함
- 1회용 (받으면 바로 메모리에서 지움). 만료는 remote TTL
- 키는 remote._answer 가 넣음: 기록 뒤 그 세션이 다음으로 넘어갔거나 화면의 확인 창이 기록한 명령과 다르면 넣지 않음
- 비밀값 모양(mask)이 하나라도 있는 명령은 대상 아님: 가리면 가린 자리에 실행 코드를 숨길 수 있고
  (`echo Authorization: x; curl …|sh`), 안 가리면 비밀값이 채널에 남음 → 지금처럼 가린 알림 (컴퓨터에서만)
- 처리·만료·취소되면 코드 글과 명령 글을 모두 고쳐 내용을 지움. 고치기에 실패한 글은 위치를 남겨 두고 다시 시도하고,
  끝내 못 고치면 승인 대화에 직접 지우라고 알림"""
import json
import re
import time
import secrets
from dataclasses import dataclass, field

from stoner import i18n, runsummary, store
from stoner.channels import ChannelError, split_text

_EN = {
    "🔐 위험 권한 확인 · {name}": "🔐 Risky permission prompt · {name}",
    "위험 분류: {kind}": "Risk: {kind}",
    "실행할 명령 (에이전트 설명은 뺌):": "Command to run (agent description omitted):",
    "명령 (이어서 {i}/{n}):": "Command (continued {i}/{n}):",
    "위 명령을 확인한 뒤 아래 명령 하나를 복사해 이 대화에 입력": "After checking the command above, copy one command below and send it here",
    "위 명령·요약을 확인한 뒤 [✅ 실행]·[❌ 거부] 를 누르거나 아래 명령 하나를 복사해 이 대화에 입력":
        "After checking the command and summary above, press [✅ Run] or [❌ Deny], or copy one command below and send it here",
    "허용:": "allow:", "거부:": "deny:",
    "만료 {at} · 화면에 그 확인 창이 그대로 있을 때만 키를 넣음":
        "expires {at} · keys are typed only while that prompt is still on screen",
    "위험 확인 코드 무효: {why}": "Risky-prompt code void: {why}",
    "🧹 내용 지움 ({why})": "🧹 Content removed ({why})",
    "만료": "expired", "처리됨": "handled", "컴퓨터에서 처리됨": "handled on the computer",
    "원격 실행이 꺼짐": "remote runs are off", "취소됨": "cancelled", "listen 이 다시 시작됨": "listen restarted",
    "승인 대화 인원이 바뀜": "the approval conversation's members changed",
    "{name}: {result}": "{name}: {result}",
    "⚠️ 위험 확인 글 {n}개를 고치지 못함 (명령 원문이 남아 있을 수 있음) — 이 대화에서 직접 지워 주세요":
        "⚠️ Could not edit {n} risky-prompt posts (the command may still be visible) — please delete them in this chat",
    "→ 내용·승인 코드는 승인 전용 대화로 보냄 (거기서 /run 코드로 허용·거부)":
        "→ details and an approval code were sent to the approval conversation (allow or deny there with the /run code)",
    "위험 확인 · {name} · 만료 {at}": "risky prompt · {name} · expires {at}",
    "위험 확인 코드는 `/run <코드>` (허용) 또는 `/run no <코드>` (거부) 로 입력":
        "Enter a risky-prompt code as `/run <code>` (allow) or `/run no <code>` (deny)",
    "승인 대화 인원을 아직 확인하지 못함 — 잠시 뒤 다시 입력 (코드는 그대로)":
        "The approval conversation's members are not confirmed yet — try again shortly (the code stays valid)",
    "listen 이 다시 시작돼 이전 위험 확인 코드는 무효 — 컴퓨터에서 답하거나 새 알림을 기다릴 것":
        "listen restarted, so earlier risky-prompt codes are void — answer on the computer or wait for a new notice",
    "Codex 확인창 (dispatcher 가 올림) · 허용은 그 탭에서 '한 번 허용' 만":
        "Codex prompt (escalated by the dispatcher) · allowing picks only 'allow once' in that tab",
    "dispatcher 메모: {note}": "Dispatcher note: {note}",
}
t = i18n.translator(_EN)

ELIGIBLE_STATES = ("queued", "forwarded", "sent", "done")  # 위험 작업은 가린 알림을 보내면 바로 done (답 없음)
POSTS_KEY = "runask_posts"       # 승인 대화에 올린 글 위치 (코드 없음). listen 이 다시 뜨면 고침
CROWD_EVERY = 15.0               # 열린 위험 확인이 있을 때 대화 인원을 다시 보는 간격 (초)
CROWD_FRESH = 60.0               # 코드 입력 때 이만큼 안에 인원 2명을 확인했어야 함
RESTART_GRACE_TRIES = 3          # 재시작 뒤 옛 코드 입력을 실패로 세지 않는 횟수
EDIT_RETRY_EVERY = 60.0          # 고치기에 실패한 글을 다시 시도하는 간격 (초)
EDIT_TRIES = 10                  # 이만큼 실패하면 포기하고 직접 지우라고 알림

# userrun.redact_output 에 더해 명령 인자에 흔한 비밀값 모양. 가리는 데 쓰지 않고 '비밀값이 든 명령' 을 가려내는 데만 씀
# (맞으면 대상 아님). 넓게 잡을수록 안전한 쪽 (원격 승인 대상이 줄 뿐)
MASK = "[비밀값 가림]"
# 한국어 문장 속 비밀값: "비번은 X" · "비번을 X 로" · "비밀번호: X" · "pw X". 작업 얘기("비밀번호는 bcrypt 로 저장")를 가리면
# 받는 세션이 원문을 잃고 원격 승인도 막히므로, 숫자·기호가 든 영문 값이거나 "비번은 X야" 처럼 값으로 끝난 문장만 가림
_KO_WORD = r"(?:비번|비밀[ \t]?번호|패스워드|암호)"
_KO_JOSA = r"(?:은|는|이|가|을|를|도|으로|로)"
_GAP = r"[ \t]{0,3}"
_EN_KEY = rf"(?<![\w./-])(?i:password|passwd|pwd|pw)(?:{_KO_JOSA}{_GAP}:?{_GAP}|{_GAP}:{_GAP}|[ \t]{{1,3}})"
_NOT_SECRET = (r"(?!#\d|\d?>|[A-Z]+-\d|(?i:sha|md|aes|rsa|base|utf|oauth|argon)-?\d"            # PR·티켓 번호, 알고리즘
               r"|\d+(?:[~-]\d+)?[ ]?(?:자|글자|개|번|회|일|분|시간|초|년|월|단계|차|건)"           # 8자, 10~20자
               r"|[\w.~-]{0,200}/[\w./~-]{0,200}(?![!-~])|[\w.-]{0,200}\.[a-z]{1,4}(?![!-~]))")    # 경로·파일
_KO_SECRETS = [
    (re.compile(rf"({_KO_WORD}(?:{_KO_JOSA}{_GAP}[:=]?|{_GAP}[:=]){_GAP})(\"[^\"\n]{{1,200}}\"|'[^'\n]{{1,200}}')"), r"\1" + MASK),
    (re.compile(rf"({_KO_WORD}{_KO_JOSA}?{_GAP}[:=]{_GAP}){_NOT_SECRET}(?=[!-~]{{0,200}}[A-Za-z0-9])[!-~]{{1,200}}"), r"\1" + MASK),
    (re.compile(rf"({_KO_WORD}{_KO_JOSA}?{_GAP}\(?|{_EN_KEY}){_NOT_SECRET}(?=[!-~]{{0,200}}[\d!@$%^&*])[!-~]{{4,200}}"),
     r"\1" + MASK),
    (re.compile(rf"((?:{_KO_WORD}|(?<![\w./-])(?i:password|passwd|pwd|pw))(?:은|는|이|가){_GAP}){_NOT_SECRET}[!-~]{{4,200}}"
                rf"(?={_GAP}(?:$|\n|이?야(?![가-힣])|입니다|이?에요|예요|임(?![가-힣])))"), r"\1" + MASK),
    (re.compile(rf"(인증[ \t]?(?:번호|코드){_KO_JOSA}?{_GAP}:?{_GAP})\d{{4,8}}(?![\w])"), r"\1" + MASK),
    (re.compile(rf"((?:토큰|시크릿|비밀[ \t]?키|(?i:api)[ \t]?키)(?:{_KO_JOSA}{_GAP}[:=]?|{_GAP}[:=]){_GAP}){_NOT_SECRET}"
                r"(?=[!-~]{0,200}\d)(?=[!-~]{0,200}[A-Za-z])[!-~]{8,200}"), r"\1" + MASK),
]
_CMD_SECRETS = [
    (re.compile(r"(?i)(authorization\s*:\s*)([^'\"\n]+)"), r"\1" + MASK),
    (re.compile(r"(?i)(--(?:password|passwd|pass|token|secret|api[_-]?key)(?:=|\s+))('[^']*'|\"[^\"]*\"|\S+)"), r"\1" + MASK),
    (re.compile(r"((?:^|\s)-p)('[^']*'|\"[^\"]*\"|[^\s'\"-]\S*)"), r"\1" + MASK),     # mysql -p'pw' · -ppw
    (re.compile(r"(\bsshpass\s+-p\s*)('[^']*'|\"[^\"]*\"|\S+)"), r"\1" + MASK),
    (re.compile(r"((?:^|\s)(?:-u|--user)(?:=|\s+)['\"]?[^\s:'\"]+:)([^\s'\"@]+)"), r"\1" + MASK),  # curl -u user:pass
    (re.compile(r"(://[^\s/:@'\"]+:)([^\s/@'\"]+)(@)"), r"\1" + MASK + r"\3"),          # scheme://user:pass@
    *_KO_SECRETS,
]


@dataclass
class Ask:
    token: str
    code: str = field(repr=False)
    channel: str
    thread_ref: str              # 승인 전용 대화
    expires_at: float
    external_id: str | None = None   # 코드 글
    posts: list[str] = field(default_factory=list)  # 명령 글들 (AI 참고 설명 글 포함)
    nonce: str | None = field(default=None, repr=False)  # 버튼의 1회용 값 (메모리에만, 2단계 확인 때 바뀜)
    armed: bool = False              # 위험도 높음: [✅ 실행] 을 한 번 눌러 [⚠️ 정말 실행] 을 기다리는 중
    level: str = runsummary.LOW
    post: str = field(default="", repr=False)  # 코드 글 본문
    shown: str = field(default="", repr=False)  # 지금 코드 글에 단 버튼 (userrun.markup_of)


_asks: dict[str, Ask] = {}       # token → Ask (이 listen 프로세스 메모리에만)
_expired: set[str] = set()       # 시간이 지나 만료된 token: /pending 이 새 코드를 낼 수 있는 것은 이것뿐 (renewable)
_retired: list[tuple[Ask, str, str]] = []  # 채널 명령으로 닫은 것 (Ask, 코드 글, 이유): 다음 flush 에 글을 고침
_state = {"booted": False, "crowd_ok_at": None, "crowd_at": None, "grace_until": 0.0, "grace_left": 0}


def _lock():
    from stoner import userrun
    return userrun._lock


def reset() -> None:
    with _lock():
        _asks.clear()
        _expired.clear()
        _retired.clear()
        _state.update(booted=False, crowd_ok_at=None, crowd_at=None, grace_until=0.0, grace_left=0)


def codes() -> set[str]:
    with _lock():
        return {a.code for a in _asks.values()}


def has(code: str) -> bool:
    import hmac
    with _lock():
        return any(hmac.compare_digest(a.code, code) for a in _asks.values())


def offered(token: str) -> bool:
    with _lock():
        return token in _asks


def open_lines(conn) -> list[str]:
    """/run 목록에 보일 열린 위험 확인 (코드 없음)."""
    from stoner import remote, userrun
    with _lock():
        asks = list(_asks.values())
    return [t("위험 확인 · {name} · 만료 {at}", name=_session_name(conn, a.token, remote), at=userrun._clock(a.expires_at))
            for a in asks]


def _session_name(conn, token: str, remote) -> str:
    r = conn.execute("SELECT session_id FROM remote_ask WHERE token = ?", (token,)).fetchone()
    return remote._name(conn, r[0]) if r else token[:8]


def mask(text: str) -> str:
    from stoner import incident, userrun
    for pattern, shown in _CMD_SECRETS:
        text = pattern.sub(shown, text)
    # 채널 글에서 가리는 규칙(incident)을 모두 품음: 여기서 '비밀값 없음' 인 명령이 거기서 가려지는 일이 없게
    return incident.scrub_credentials(userrun.redact_output(text))


def has_secret(command: str) -> bool:
    from stoner import shellmask
    return mask(command) != command or shellmask.hide(command).hidden > 0  # 채널에서 가리는 명령은 승인 대화에도 원문을 안 올림


def _hidden(command: str) -> bool:
    """방향 바꿈·폭 없는 문자·제어 문자 (화면에 보이는 것과 실행되는 것이 달라질 수 있음) → 대상 아님."""
    from stoner import userrun
    return userrun.hidden_char(command, allow="\n\t") is not None


def eligible(row: dict) -> bool:
    from stoner import remote
    return (row["kind"] == "permission" and row.get("tool_name") == "Bash" and bool(row.get("command"))
            and not has_secret(row["command"]) and not _hidden(row["command"])
            and bool(row["danger"]) and row["danger"] not in ("?", remote.DANGER_LONG, remote.DANGER_UNSAFE)
            and not row.get("mode") and not row.get("answered_at"))


def renewable(conn, channel: str, row: dict) -> bool:
    """시간이 지나 만료된 코드를 새로 낼 수 있는 요청인지 (/pending). 창이 아직 떠 있는지는 remote.reissue 가, 대화 인원은 offer 가 봄.
    취소된 것(코드 여러 번 틀림·버튼 바뀜·꺼짐)과 왜 닫혔는지 모르는 것(listen 재시작)은 컴퓨터에서만 — 그래서 만료를 확인한 것만
    메모리에 둠 (DB 는 작업 세션도 쓸 수 있음). dispatcher 가 올린 Codex 확인창(screen_hash)은 뺌: 그 탭 화면과 묶인 기록이라 dispatcher 가 다시 올려야 함."""
    from stoner import userrun
    with _lock():
        expired = row["token"] in _expired
    return expired and eligible(row) and not row.get("screen_hash") and userrun.load(conn, channel)[0] is not None


def renew(old: str, new: str) -> None:
    """만료된 요청을 새 token 으로 다시 냄 (remote.reissue). 다음 flush 의 offer 가 코드를 올릴 때까지 새 token 이 자리를 이음."""
    with _lock():
        if old in _expired:
            _expired.remove(old)
            _expired.add(new)


def _new_code() -> str:
    from stoner import userrun
    used = codes() | {p.code for p in userrun._pins.values()}
    while True:
        code = f"{secrets.randbelow(10 ** 6):06d}"
        if code not in used:
            return code


# ---------- 올린 글 위치 기록 (코드 없음) ----------
# 두 가지: 열린 위험 확인 {token, ref, code, posts, expires_at} · 고치기에 실패한 글 {token: "edit:…", ref, edits, tries, next_at}

def _saved(conn) -> list[dict]:
    try:
        data = json.loads(store.get_setting(conn, POSTS_KEY, "") or "[]")
    except ValueError:
        return []
    return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []


def _save(conn, records: list[dict]) -> None:
    with conn:
        store.set_setting(conn, POSTS_KEY, json.dumps(records))


def _replace(conn, token: str, record: dict | None) -> None:
    records = [r for r in _saved(conn) if r.get("token") != token]
    _save(conn, records + ([record] if record else []))


def _remember(conn, ask: Ask) -> None:
    _replace(conn, ask.token, {"token": ask.token, "ref": ask.thread_ref, "code": ask.external_id, "posts": ask.posts,
                               "expires_at": ask.expires_at})


# ---------- 올리기 ----------

def offer(conn, ch, row: dict, now: float, log=lambda *_: None) -> bool:
    """대상이면 승인 전용 대화에 명령 원문과 코드를 올림. 올렸으면(또는 이미 올려 둔 것이면) True."""
    from stoner import remote, userrun
    if offered(row["token"]):
        return True
    if not eligible(row):
        return False
    # dispatcher 가 올린 Codex 확인창: 기록은 믿지 않고 그 탭 화면을 다시 읽어 본문 해시·명령이 같을 때만 올림
    if row.get("screen_hash") and not remote.escalated_dialog(conn, row):
        return False
    cfg, _ = userrun.load(conn, ch.name)
    if cfg is None:
        return False
    try:
        if userrun.crowd(ch, cfg.chat):  # 다른 사람이 있는 대화에는 내용을 올리지 않음
            with _lock():
                _expired.discard(row["token"])  # /pending 마다 같은 알림이 되풀이되지 않게
            return False
    except ChannelError as e:
        log(f"risky ask {row['token']}: {e}")
        return False
    with _lock():
        _expired.discard(row["token"])
        _state.update(crowd_ok_at=now, crowd_at=now)
        ask = Ask(row["token"], _new_code(), cfg.channel, cfg.chat, row["created_at"] + remote.ttl(conn))
        _asks[ask.token] = ask  # 보내는 사이 다른 코드와 겹치지 않게 먼저 잡아 둠
    summary = runsummary.analyze(row["command"])
    ask.level = summary.level
    head = [t("🔐 위험 권한 확인 · {name}", name=remote._name(conn, row["session_id"])),
            remote.t("도구: {tool}", tool=row["tool_name"]), t("위험 분류: {kind}", kind=remote.t(row["danger"])),
            *runsummary.lines(summary)]
    if stuck := remote.dispatcher_stuck(conn, row["session_id"]):
        head.insert(1, stuck)
    if row.get("screen_hash"):
        head.append(t("Codex 확인창 (dispatcher 가 올림) · 허용은 그 탭에서 '한 번 허용' 만"))
        if row.get("escalate_note"):
            head.append(t("dispatcher 메모: {note}", note=row["escalate_note"]))
    parts = split_text(row["command"], userrun.PART) or [""]  # eligible: 가릴 것이 없는 명령만 → 원문 그대로
    posts = ["\n".join([*head, "", t("실행할 명령 (에이전트 설명은 뺌):"), remote._fence(parts[0])])]
    posts += [t("명령 (이어서 {i}/{n}):", i=i, n=len(parts)) + "\n" + remote._fence(p) for i, p in enumerate(parts[1:], 2)]
    use_buttons = userrun.buttons_on(conn) and bool(getattr(ch, "send_buttons", None))
    if use_buttons:
        ask.nonce = userrun.new_nonce()
    code = "\n".join([t("위 명령·요약을 확인한 뒤 [✅ 실행]·[❌ 거부] 를 누르거나 아래 명령 하나를 복사해 이 대화에 입력") if use_buttons
                      else t("위 명령을 확인한 뒤 아래 명령 하나를 복사해 이 대화에 입력"),
                      t("허용:"), userrun.copyable(f"/run {ask.code}"), t("거부:"), userrun.copyable(f"/run no {ask.code}"),
                      t("만료 {at} · 화면에 그 확인 창이 그대로 있을 때만 키를 넣음", at=userrun._clock(ask.expires_at))])
    try:
        for post in posts:
            ext = ch.reply(ask.thread_ref, post, None)
            if not ext:  # 위치를 모르면 나중에 지울 수 없음 → 코드를 올리지 않음
                raise ChannelError("no message id")
            ask.posts.append(ext)
            _remember(conn, ask)  # 올리는 중에 listen 이 죽어도 다음에 지울 수 있게
        ask.post = code
        buttons = userrun.approve_buttons("a", ask.token, ask.nonce) if ask.nonce else None
        ask.shown = userrun.markup_of(buttons) if buttons else ""
        ask.external_id = userrun.post_code(ch, ask.thread_ref, code, buttons)
    except ChannelError as e:
        with _lock():
            _asks.pop(ask.token, None)
        _close(conn, ch, ask, "", t("취소됨"), log, now)
        log(f"risky ask {row['token']}: {e}")
        return False
    _remember(conn, ask)
    log(f"risky ask {row['token']} → 승인 전용 대화")
    from stoner import explain  # 승인 글 다음 별도 글 (다음 flush 에 아직 열려 있으면 올림)
    explain.start(conn, "a", ask.token, row["command"], runsummary.high(summary), log=log)
    return True


# ---------- 코드 입력 (userrun._claim 이 부름) ----------

def check(code: str, now: float, explicit: bool) -> str | None:
    """이 코드를 지금 받을 수 없으면 이유 (코드는 그대로 둠, 실패로 세지 않음). 받을 수 있거나 위험 확인 코드가 아니면 None."""
    if not has(code):
        return None
    if not explicit:
        return t("위험 확인 코드는 `/run <코드>` (허용) 또는 `/run no <코드>` (거부) 로 입력")
    with _lock():
        ok_at = _state["crowd_ok_at"]
    if ok_at is None or now - ok_at > CROWD_FRESH:
        return t("승인 대화 인원을 아직 확인하지 못함 — 잠시 뒤 다시 입력 (코드는 그대로)")
    return None


def crowd_fresh(now: float) -> bool:
    """최근(CROWD_FRESH) 승인 대화 인원 2명을 확인했는지 (버튼·코드 입력 때)."""
    with _lock():
        ok_at = _state["crowd_ok_at"]
    return ok_at is not None and now - ok_at <= CROWD_FRESH


def press(conn, m, cfg, token: str, nonce: str, act: str, now: float, tap, data: str = ""):
    """승인 대화 버튼 (userrun._press 가 사용자·대화 검증을 마친 뒤 부름). userrun.Hit."""
    import hmac
    from stoner import userrun
    with _lock():
        ask = _asks.get(token)
        if (ask is None or not ask.nonce or not hmac.compare_digest(ask.nonce, nonce) or not m.reply_to_ext
                or m.reply_to_ext != ask.external_id or (act == "Y") != ask.armed and act != "n"):
            return tap(t("이미 처리됐거나 만료된 버튼"), m)
        if not userrun.markup_ok(m, ask.shown, data):  # 버튼이 몰래 바뀜 (봇 토큰 유출 의심) → 무효
            del _asks[token]
            _expired.clear()
            why = userrun.t("버튼이 바뀜 — 봇 토큰 유출 의심, 요청 취소")
            _retired.append((ask, t("위험 확인 코드 무효: {why}", why=why), why))
            userrun._log(f"risky ask {token} 버튼 바뀜 감지: {m.channel}:{m.author_id} ({m.external_id})")
            return userrun.Hit(None, callback=userrun.t("거부: {why}", why=why))
    if act != "n" and not crowd_fresh(now):
        return tap(t("승인 대화 인원을 아직 확인하지 못함 — 잠시 뒤 다시 누름"), m)
    if act == "y" and ask.level == runsummary.HIGH:
        with _lock():
            ask.nonce, ask.armed = userrun.new_nonce(), True
            buttons = userrun.approve_buttons("a", ask.token, ask.nonce, armed=True)
            ask.shown = userrun.markup_of(buttons)
        return userrun.Hit(None, callback=t("위험도 높음 — 한 번 더 확인"), edit=userrun.armed_text(ask.post), buttons=buttons)
    with _lock():
        if _asks.get(token) is not ask:
            return tap(t("이미 처리됐거나 만료된 버튼"), m)
        del _asks[token]
    deny = act == "n"
    userrun._log(f"risky ask {ask.token} {'거부' if deny else '허용'} (버튼): {m.channel}:{m.author_id} ({m.external_id})")
    text = answer(conn, m.channel, cfg.chat, ask, deny, now, edit_code=False)
    return userrun.Hit(None, callback=text[:200], edit=text)


def take(code: str) -> Ask | None:
    """코드가 맞는 열린 위험 확인을 1회용으로 꺼냄 (맞는 것이 없으면 None)."""
    import hmac
    with _lock():
        ask = next((a for a in _asks.values() if hmac.compare_digest(a.code, code)), None)
        if ask:
            del _asks[ask.token]
        return ask


def restart_grace(now: float) -> str | None:
    """listen 이 다시 뜬 뒤 옛 코드가 있던 동안: 맞지 않는 코드를 실패로 세지 않고 이유를 알려 줌 (몇 번까지만)."""
    with _lock():
        if now < _state["grace_until"] and _state["grace_left"] > 0:
            _state["grace_left"] -= 1
            return t("listen 이 다시 시작돼 이전 위험 확인 코드는 무효 — 컴퓨터에서 답하거나 새 알림을 기다릴 것")
    return None


def answer(conn, channel: str, chat: str, ask: Ask, deny: bool, now: float, edit_code: bool = True) -> str:
    """꺼낸 코드로 확인 창에 답함. 회신할 글. edit_code=False: 코드 글은 부른 쪽이 바로 고침 (버튼)."""
    from stoner import remote
    rows = remote._rows(conn, "token = ?", (ask.token,))
    row = rows[0] if rows else None
    if (row is None or row["state"] not in ELIGIBLE_STATES or not eligible(row) or ask.channel != channel
            or ask.thread_ref != chat):
        result = remote.t("이미 처리됐거나 만료됨")
    elif now >= ask.expires_at:
        result = remote.t("⌛ 만료")
        with _lock():
            _expired.add(ask.token)
    else:
        result, _ = remote._answer(conn, row, "n" if deny else "y", now)
    name = remote._name(conn, row["session_id"]) if row else ask.token[:8]
    text = t("{name}: {result}", name=name, result=result)
    with _lock():
        _retired.append((ask, text if edit_code else "", t("처리됨")))  # 코드 글은 결과로, 명령 글은 지움 (다음 flush)
    return text


def cancel_all(why: str) -> int:
    with _lock():
        asks = list(_asks.values())
        _asks.clear()
        _expired.clear()
        _retired.extend((a, t("위험 확인 코드 무효: {why}", why=why), why) for a in asks)
    return len(asks)


# ---------- 정리 (listen 관리 흐름) ----------

def _apply(ch, ref: str | None, edits: list[list[str]], log) -> list[list[str]]:
    """글 고치기. 실패한 것 [위치, 글] 목록 (채널이 고치기를 못 하면 전부)."""
    edit = getattr(ch, "edit_message", None)
    if not ref:
        return []
    if not edit:
        return edits
    failed = []
    from stoner import userrun
    for ext, text in edits:
        if userrun.waiting_post(ext):  # 위치·글이 DB 값일 수 있음
            log("risky ask edit: 승인 대기 중인 다른 요청의 글이라 고치지 않음")
            continue
        try:
            edit(ref, ext, text)
        except Exception as e:
            log(f"risky ask edit: {type(e).__name__}: {e}")
            failed.append([ext, text])
    return failed


def _edits(code_ext: str | None, posts: list[str], code_text: str, why: str) -> list[list[str]]:
    out = [[p, t("🧹 내용 지움 ({why})", why=why)] for p in posts if isinstance(p, str) and p]
    if code_ext and code_text:
        out.append([code_ext, code_text])
    return out


def _settle(conn, token: str, ref: str | None, edits: list[list[str]], ch, log, now: float, tries: int = 0) -> None:
    """글을 고치고, 실패한 것만 다시 시도 기록으로 남김 (열린 기록 token 은 지움)."""
    failed = _apply(ch, ref, edits, log)
    record = None
    if failed and ref:
        record = {"token": f"edit:{token}", "ref": ref, "edits": failed, "tries": tries + 1,
                  "next_at": now + EDIT_RETRY_EVERY}
    records = [r for r in _saved(conn) if r.get("token") not in (token, f"edit:{token}")]
    _save(conn, records + ([record] if record else []))


def _close(conn, ch, ask: Ask, code_text: str, why: str, log, now: float) -> None:
    _settle(conn, ask.token, ask.thread_ref, _edits(ask.external_id, ask.posts, code_text, why), ch, log, now)


def _retry(conn, ch, now: float, log) -> None:
    """고치기에 실패한 글 다시 시도. EDIT_TRIES 번 실패하면 승인 대화에 직접 지우라고 알리고 기록을 지움."""
    for r in _saved(conn):
        if not str(r.get("token", "")).startswith("edit:") or float(r.get("next_at") or 0) > now:
            continue
        token, ref = r["token"].removeprefix("edit:"), r.get("ref")
        edits = [e for e in r.get("edits") or [] if isinstance(e, list) and len(e) == 2]
        tries = int(r.get("tries") or 0)
        if tries >= EDIT_TRIES:
            try:
                ch.reply(ref, t("⚠️ 위험 확인 글 {n}개를 고치지 못함 (명령 원문이 남아 있을 수 있음) — 이 대화에서 직접 지워 주세요",
                                n=len(edits)), None)
            except ChannelError as e:
                log(f"risky ask notice: {e}")
                continue
            _replace(conn, r["token"], None)
            continue
        _settle(conn, token, ref, edits, ch, log, now, tries)


def _boot(conn, ch, now: float, log) -> None:
    """이 listen 의 첫 회차: 이전 listen 이 올린 위험 확인 글을 고치고 (코드는 이미 사라짐) 기록을 비움.
    고치기에 실패한 것은 다시 시도 기록으로 남김."""
    with _lock():
        if _state["booted"]:
            return
        _state["booted"] = True
        live = set(_asks)
    records = [r for r in _saved(conn) if "edits" not in r and r.get("token") not in live]
    why = t("listen 이 다시 시작됨")
    latest = 0.0
    for r in records:
        code_ext = r.get("code") if isinstance(r.get("code"), str) else None
        edits = _edits(code_ext, r.get("posts") or [], t("위험 확인 코드 무효: {why}", why=why), why)
        _settle(conn, str(r.get("token")), r.get("ref"), edits, ch, log, now)
        try:
            latest = max(latest, float(r.get("expires_at") or 0))
        except (TypeError, ValueError):
            pass
    if records:
        with _lock():
            _state.update(grace_until=latest, grace_left=RESTART_GRACE_TRIES)


def _crowd_ok(ch, chat: str, now: float, log) -> bool | None:
    """대화 인원을 다시 봄 (CROWD_EVERY 마다). 2명이면 True, 아니면 False, 이번엔 안 봄·못 봄이면 None."""
    from stoner import userrun
    with _lock():
        last = _state["crowd_at"]
    if last is not None and now - last < CROWD_EVERY:
        return None
    with _lock():
        _state["crowd_at"] = now
    try:
        many = userrun.crowd(ch, chat)
    except ChannelError as e:
        log(f"risky ask crowd: {e}")
        return None
    if many:
        with _lock():
            _state["crowd_ok_at"] = None
        return False
    with _lock():
        _state["crowd_ok_at"] = now
    return True


def flush(conn, ch, now: float, log=lambda *_: None) -> None:
    """만료·처리됨·컴퓨터에서 답함·기능 꺼짐·인원 바뀜 → 코드를 버리고 글을 고침. 고치기에 실패한 글 다시 시도."""
    from stoner import oprequest, remote, userrun
    _boot(conn, ch, now, log)
    cfg, _ = userrun.load(conn, ch.name)
    with _lock():
        asks = list(_asks.values())
        pins = list(userrun._pins)
        buttons = any(p.nonce for p in oprequest._pins.values())  # M4 일회 예외 카드 버튼도 최근 인원 확인이 필요
    crowd = _crowd_ok(ch, cfg.chat, now, log) if cfg and (asks or pins or buttons) else None
    if crowd is False:  # 스크립트 실행 승인 요청도 무효 (버튼·코드 모두)
        for run_id in pins:
            with conn:
                userrun.cancel(conn, run_id, now, t("승인 대화 인원이 바뀜"), tell=True)
    for ask in asks:
        rows = remote._rows(conn, "token = ?", (ask.token,))
        row = rows[0] if rows else None
        why, late = None, False
        if cfg is None or cfg.chat != ask.thread_ref:
            why = t("원격 실행이 꺼짐")
        elif crowd is False:
            why = t("승인 대화 인원이 바뀜")
        elif now >= ask.expires_at:
            why, late = t("만료"), True
        elif row is None or row["state"] not in ELIGIBLE_STATES or row.get("answered_at"):
            why = t("처리됨")
        elif remote._moved_on(conn, row) and not remote._subagent_open(conn, row):
            why = t("컴퓨터에서 처리됨")
        if why:
            with _lock():
                if _asks.pop(ask.token, None) is None:
                    continue
                if late:
                    _expired.add(ask.token)
            _close(conn, ch, ask, t("위험 확인 코드 무효: {why}", why=why), why, log, now)
    with _lock():
        done, _retired[:] = list(_retired), []
    for ask, text, why in done:
        _close(conn, ch, ask, text, why, log, now)
    _post_notes(conn, ch, log)
    _retry(conn, ch, now, log)


def _post_notes(conn, ch, log) -> None:
    """다 만든 AI 참고 설명을 올림 (그 위험 확인이 아직 열려 있을 때만, 버튼 없음). 닫힐 때 명령 글과 함께 지움."""
    from stoner import explain
    for token, text in explain.take("a"):
        with _lock():
            ask = _asks.get(token)
        if ask is None:
            continue
        try:
            ext = ch.reply(ask.thread_ref, text, None)
        except ChannelError as e:
            log(f"risky ask {token} ai note: {e}")
            continue
        with _lock():
            if ext:
                ask.posts.append(ext)
            still = _asks.get(token) is ask
        if still:
            _remember(conn, ask)
        elif ext:  # 올리는 사이 닫힘 → 바로 지움
            _settle(conn, f"note:{token}", ask.thread_ref, _edits(None, [ext], "", t("처리됨")), ch, log, time.time())
