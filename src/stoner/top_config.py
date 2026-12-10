"""Stoner config values exposed by the terminal and web dashboards."""
import hashlib

from stoner import guard, guard_exception, i18n, incident, store

WORKER_BYPASS = "worker_permission_bypass_dirs"  # ingress.WORKER_BYPASS (ingress 는 늦게 읽음)

SETTINGS = {
    guard.FAST_READ: ("allow", guard.FAST_READ_MODES, "읽기 전용 명령 판정"),
    guard.EVALUATOR: ("legacy", ("legacy", "table"), "Bash 권한 판정기"),
    guard_exception.SETTING: ("off", ("off", "on"), "표 판정기의 일회 예외"),
    "attach_dirs": ("", (), "채널 첨부 허용 폴더 (콜론으로 구분)"),
    WORKER_BYPASS: ("", (), "권한 확인 생략 작업 폴더 (JSON 목록이나 쉼표, 터미널 승인 필요)"),
}
TEXT_LIMIT = 4096

t = i18n.translator({
    "읽기 전용 명령 판정": "Read-only command policy",
    "Bash 권한 판정기": "Bash permission evaluator",
    "표 판정기의 일회 예외": "One-time exceptions for the table evaluator",
    "채널 첨부 허용 폴더 (콜론으로 구분)": "Directories allowed for channel attachments (colon-separated)",
    "권한 확인 생략 작업 폴더 (JSON 목록이나 쉼표, 터미널 승인 필요)":
        "Worker folders that skip permission prompts (JSON list or commas; needs terminal approval)",
    "터미널에서 실행: {command}": "Run in a terminal: {command}",
    "guard_evaluator=table 승인 필요": "Requires approval of guard_evaluator=table",
    "가려진 값": "Hidden value",
})


def valid(key: str, value: str) -> bool:
    choices = SETTINGS[key][1]
    if choices:
        return value in choices
    if key == WORKER_BYPASS:
        from stoner import ingress
        try:
            ingress.parse_bypass_dirs(value)
        except (ValueError, OSError):
            return False
    return (len(value) <= TEXT_LIMIT and (not value or value.isprintable())
            and incident.scrub_credentials(value) == value)


def current(conn, key: str) -> tuple[str, str | None]:
    default, _, _ = SETTINGS[key]
    raw = store.get_setting(conn, key, default)
    if key == guard.FAST_READ:
        return raw, guard.fast_read_mode(conn)
    value = raw.strip() if key in guard_exception.APPROVED or key == WORKER_BYPASS else raw
    return raw, value if valid(key, value) else None


def version(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def needs_number(key: str, value: str | None) -> bool:
    if key == WORKER_BYPASS:  # 빈 목록(= 끔)만 승인 없이 됨
        return bool(value and value.strip())
    return value is not None and guard_exception.ENABLING.get(key) == value


def approval_note(conn, key: str, value: str | None, raw: str) -> str:
    if not needs_number(key, value) or value is None:
        return ""
    if not store.command_approved_view(conn, key, value) or raw != value:
        return t("터미널에서 실행: {command}", command=f"stoner config approve {key}")
    if key == guard_exception.SETTING:
        evaluator = store.get_setting(conn, guard.EVALUATOR, "legacy").strip()
        if evaluator != "table" or not store.command_approved_view(conn, guard.EVALUATOR, evaluator):
            return t("guard_evaluator=table 승인 필요")
    return ""


def stage(conn, key: str, value: str) -> None:
    if key in guard_exception.APPROVED or key == WORKER_BYPASS:  # 값이 바뀌면 이전 승인을 지움
        guard_exception.stage_numbered_setting(conn, key, value)
    else:
        store.set_setting(conn, key, value)
