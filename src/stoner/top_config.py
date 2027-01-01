"""Stoner config values exposed by the terminal and web dashboards."""
import hashlib
import os
import re

from stoner import guard, guard_exception, i18n, incident, model_policy, nudge, palettes, store

WORKER_BYPASS = "worker_permission_bypass_dirs"  # ingress.WORKER_BYPASS (ingress 는 늦게 읽음)

ON_OFF = ("on", "off")
# 화면에서 고칠 수 있는 설정: (기본값, 고를 값 — 비면 글자 입력, 설명 — None 이면 config 설명).
# 셸 명령·승인 키·권한을 넓히는 키·비밀값은 넣지 않음 (화면에선 읽기만, 터미널의 stoner config set 으로)
# 예외: WORKER_BYPASS 는 화면에서 바꾸면 이전 승인을 지우고(stage) 터미널 숫자 승인 전까지 쓰지 않음
SETTINGS = {
    guard.FAST_READ: ("allow", guard.FAST_READ_MODES, "읽기 전용 명령 판정"),
    guard.EVALUATOR: ("legacy", ("legacy", "table"), "Bash 권한 판정기"),
    guard_exception.SETTING: ("off", ("off", "on"), "표 판정기의 일회 예외"),
    "attach_dirs": ("", (), "채널 첨부 허용 폴더 (콜론으로 구분)"),
    WORKER_BYPASS: ("", (), "권한 확인 생략 작업 폴더 (JSON 목록이나 쉼표, 터미널 승인 필요)"),
    "report_palette": ("random", ("random", *palettes.NAMES), None),
    nudge.ENABLED: ("on", ON_OFF, None),
    nudge.DAY: ("mon", nudge.DAYS, None),
    nudge.AT: ("00:00", (), None),
    "jira_url": ("", (), None),
    "reminders_list": ("stoner", (), None),
    "reminders_title": ("body", ("body", "id"), None),
    "wake_terminal": ("on", ON_OFF, None),
    "wait_tab": ("on", ON_OFF, None),
    "wait_workspace": ("stoner-wait", (), None),
    "wait_tab_after": ("next", ("next", "follow"), None),
    "lane_tabs": ("on", ON_OFF, None),
    "lane_running_workspace": ("stoner-running", (), None),
    "lane_idle_workspace": ("stoner-idle", (), None),
    "lane_ask_text": ("on", ON_OFF, None),
    "dispatcher_journal": ("on", ON_OFF, None),
    "root": ("", (), None),
}
# 설정 화면 맨 위에 바로 보이는 핵심 설정 (나머지는 주제별로 접어 둠). 표시 언어·리포트 색상은 웹이 따로 둠
CORE = ("root",)
# 숫자만 받는 설정 (기본값). 초·분·밀리초 등 단위는 설명에
NUMBERS = {
    "lane_idle_after_sec": "30", "lane_running_after_sec": "10", "lane_stuck_sec": "600", "lane_move_max": "8",
    "task_stale_min": "30", "message_warn_chars": "600", "work_close_sec": "1800",
    "watchdog_wake_sec": "5", "watchdog_alert_sec": "10", "watchdog_stall_sec": "1800", "watchdog_busy_sec": "60",
    "watchdog_app_wake_sec": "300",
    "failover_alert_sec": "300", "failover_dialog_sec": "300", "failover_grace_sec": "0",
    "failover_cooldown_sec": "1800", "failover_realert_sec": "3600", "failover_deny_sec": "600",
    "failover_ping_sec": "30", "failover_sleep_gap_sec": "180", "failover_close_sec": "600",
    "account_status_sec": "300", "login_warn_hours": "24",
    "incident_slow_hook_ms": "800", "incident_slow_mcp_ms": "3000", "incident_slow_listen_ms": "5000",
}
SETTINGS.update({key: (default, (), None) for key, default in NUMBERS.items()})
_NUMBER = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,3})?")

# 설정 화면의 주제. 여기 없는 config 키는 '기타' 로 (새 키가 생겨도 화면에서 빠지지 않게)
GROUPS = (
    ("report", "리포트", ("report_palette", nudge.ENABLED, nudge.DAY, nudge.AT, "summarizer", "jira_url", "slack_webhook")),
    ("worker", "작업 세션", ("worker_engine", "worker_model", "worker_light_engine", "worker_light_model",
                          *model_policy.SETTINGS, "task_stale_min", "work_close_sec", "message_warn_chars", "wake_terminal", WORKER_BYPASS)),
    ("tabs", "탭 정리", ("wait_tab", "wait_workspace", "wait_tab_after", "lane_tabs", "lane_running_workspace",
                       "lane_idle_workspace", "lane_idle_after_sec", "lane_running_after_sec", "lane_stuck_sec",
                       "lane_ask_text", "lane_move_max")),
    ("dispatcher", "dispatcher·감시", ("dispatcher_command", "dispatcher_cwd", "dispatcher_principles", "dispatcher_journal",
                                      "route_via_dispatcher", "watchdog_wake_sec", "watchdog_alert_sec",
                                      "watchdog_stall_sec", "watchdog_busy_sec", "watchdog_app_wake_sec", "failover_alert_sec",
                                      "failover_dialog_sec", "failover_grace_sec", "failover_cooldown_sec",
                                      "failover_realert_sec", "failover_deny_sec", "failover_ping_sec",
                                      "failover_sleep_gap_sec", "failover_close_sec", "assignment_lease_sec",
                                      "assignment_failover", "assignment_resume_sec", "account_status_sec",
                                      "login_warn_hours")),
    ("channel", "채널·알림", ("telegram_allowed_users", "slack_allowed_users", "slack_mode", "slack_relay_url",
                          "relay_link", "relay_allowed_users",
                          "slack_relay_remote", "slack_codex_approval_notices", "slack_relay_guard", "attach_dirs",
                          "incident_notify", "slack_memos", "reminders_list", "reminders_title")),
    ("remote", "원격 응답·실행", ("remote_answer", "remote_remind_sec", "remote_answer_ttl_sec", "remote_approval_hours", "remote_hook_wait_sec", "remote_away",
                              "remote_away_policy", "remote_safe_commands", "remote_safe_mcp", "remote_via_dispatcher", "remote_relay_max_sec",
                              "remote_dispatcher_danger_detail",
                              "run_enabled", "run_chat", "run_dirs", "run_allowed_users", "run_batch_window_sec",
                              "run_ttl_sec", "run_timeout_sec", "run_buttons", "run_top_approve", "run_ai_explain", "run_explain_command")),
    ("guard", "권한 판정", (guard.FAST_READ, guard.EVALUATOR, guard_exception.SETTING, "scope_matching",
                         "guard.push_merge", "guard.release", "guard.stoner_query_read", "capability_routing",
                         "capability_routing_explicit", "approval_gate_window_days")),
    ("doctor", "doctor 진단", ("doctor_command", "incident_slow_hook_ms", "incident_slow_mcp_ms",
                              "incident_slow_listen_ms")),
    ("diagnose", "업데이트·버그 제보", ("bug_repo", "bug_mask_words", "update_channel", "root")),
)
OTHER = ("other", "기타")
HIDDEN = ("lang",)  # 설정 탭 첫 화면에서 바꿈
SECRETS = ("slack_webhook", *store.APPROVED_COMMANDS)  # 값을 화면에 안 보임 (비밀값·셸 명령)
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
    "리포트": "Report", "작업 세션": "Work sessions", "탭 정리": "Tab lanes", "dispatcher·감시": "Dispatcher & watchdog",
    "채널·알림": "Channels & notices", "원격 응답·실행": "Remote answers & runs", "권한 판정": "Permission checks",
    "doctor 진단": "Doctor", "업데이트·버그 제보": "Updates & bug reports", "기타": "Other",
    "읽기만 · 터미널에서: {command}": "Read-only · in a terminal: {command}",
    "셸 명령이라 바꾼 뒤 터미널 승인(stoner config approve)이 있어야 실행됨":
        "A shell command: after a change it runs only once approved in a terminal (stoner config approve)",
    "비밀값이라 화면에 보이지 않고 화면에서 바꾸지 않음": "A secret: not shown or changed here",
    "켜면 터미널에서 승인(숫자 확인)이 필요한 설정": "Turning it on needs approval in a terminal (number check)",
    "권한·연결·실행 범위를 바꾸는 설정이라 에이전트가 못 바꾸게 터미널에서만":
        "Changes permissions, connections or what may run, so only a terminal can change it (agents cannot)",
})


# 일반 설정(승인·비밀값이 아닌 config 키)도 화면에서 고침: 쓰기 모드 웹은 터미널을 잡은 사용자와 같음 (#027bc299).
# 따로 값 검사가 있는 키(엔진·모델 고르기·업데이트 채널)는 터미널에서만. 승인이 필요한 키·비밀값·셸 명령은 그대로 읽기만
_TERMINAL_ONLY = ("worker_engine", "worker_light_engine", "worker_model", "worker_light_model", "worker_permission_mode", "update_channel",
                  "slack_memos", *model_policy.SETTINGS)


def _plain(key: str) -> bool:
    from stoner import cli
    return key in cli.CONFIG_KEYS and key not in SECRETS and key not in HIDDEN and key not in _TERMINAL_ONLY \
        and key not in cli.APPROVED_KEYS and key not in cli.NUMBER_APPROVED


def editable(key: str) -> bool:
    """화면에서 고칠 수 있는 설정인지 (SETTINGS 이거나 일반 설정)."""
    return key in SETTINGS or _plain(key)


def spec(key: str) -> tuple:
    """(기본값, 고를 값, 설명). 일반 설정은 빈 기본값·글자 입력·config 설명."""
    return SETTINGS.get(key) or ("", (), None)


def valid(key: str, value: str) -> bool:
    choices = spec(key)[1]
    if choices:
        return value in choices
    if key == WORKER_BYPASS:
        from stoner import ingress
        try:
            ingress.parse_bypass_dirs(value)
        except (ValueError, OSError):
            return False
    if key in NUMBERS:
        return bool(_NUMBER.fullmatch(value))
    if key == nudge.AT:
        return nudge.parse_at(value) is not None
    if key == "root":  # 작업 폴더: 있는 폴더의 절대 경로만
        return value.startswith("/") and os.path.isdir(value) and value.isprintable()
    return (len(value) <= TEXT_LIMIT and (not value or value.isprintable())
            and incident.scrub_credentials(value) == value)


def current(conn, key: str) -> tuple[str, str | None]:
    default, _, _ = spec(key)
    raw = store.get_setting(conn, key, default)
    if key == guard.FAST_READ:
        return raw, guard.fast_read_mode(conn)
    if key == "root" and not raw:  # 정하지 않았으면 지금 쓰는 작업 폴더
        return raw, store.work_root()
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
    if key in nudge.SETTINGS:  # stoner config set 과 같이 이번 주 권유 기록을 다시 셈
        nudge.reset(conn)


def describe(key: str) -> str:
    """설정의 뜻 (지금 언어). 화면 전용 설명이 없으면 stoner config 의 설명."""
    description = SETTINGS.get(key, (None, None, None))[2]
    if description:
        return t(description)
    from stoner import cli
    return cli.config_help(key)


def groups() -> list[tuple[str, str, list[str]]]:
    """(id, 이름, 키들). config 키 전체를 주제로 나눔. 정해 두지 않은 키는 '기타'."""
    from stoner import cli
    known = set(cli.CONFIG_KEYS)
    placed = {key for _, _, keys in GROUPS for key in keys}
    result = [(gid, t(name), [key for key in keys if key in known]) for gid, name, keys in GROUPS]
    other = [key for key in cli.CONFIG_KEYS if key not in placed and key not in HIDDEN]
    if other:
        result.append((OTHER[0], t(OTHER[1]), other))
    return result


def shown(conn, key: str) -> tuple[str, bool]:
    """(화면에 보일 값, 고칠 수 있는지). 읽기만 하는 값도 비밀값 모양이면 가림."""
    if editable(key):
        raw, value = current(conn, key)
        return (t("가려진 값") if value is None else value or "—"), True
    raw = store.get_setting(conn, key, "")
    if raw and (key in SECRETS or incident.scrub_credentials(raw) != raw):
        return t("가려진 값"), False
    return raw or "—", False


def read_only_note(key: str) -> str:
    return t("읽기만 · 터미널에서: {command}", command=f"stoner config set {key} …")


def read_only_reason(key: str) -> str:
    """화면에서 못 바꾸는 이유 (한 줄)."""
    from stoner import cli
    if key in store.APPROVED_COMMANDS:
        return t("셸 명령이라 바꾼 뒤 터미널 승인(stoner config approve)이 있어야 실행됨")
    if key in SECRETS:
        return t("비밀값이라 화면에 보이지 않고 화면에서 바꾸지 않음")
    if key in cli.APPROVED_KEYS or key in cli.NUMBER_APPROVED:
        return t("켜면 터미널에서 승인(숫자 확인)이 필요한 설정")
    return t("권한·연결·실행 범위를 바꾸는 설정이라 에이전트가 못 바꾸게 터미널에서만")
