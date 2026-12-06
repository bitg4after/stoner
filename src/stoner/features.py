"""L1 설치 프리셋 (docs/design/l1.md): 코어(작업 장부·우편함·승인 원장·텔레그램 승인)와 끌 수 있는 확장의 경계.

코어는 늘 켜져 있고, 확장(report·goals·clean·search·agentnet·practice)만 켜고 끔. 무엇이 켜졌는지는 setting 표의
features(쉼표 목록)가 정함. 이 값이 없는 설치(프리셋 도입 전·setup --preset 을 고른 적 없음)는 지금처럼 모두 켜짐.
끈다고 기록을 지우지 않음 — 명령·MCP 도구·listen 의 그 확장 작업만 멈추고, 부르면 켜는 법을 한 줄로 알림.
이 모듈은 확장 모듈을 불러오지 않음 (코어 경로가 확장 초기화에 묶이지 않게)."""
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from stoner import i18n, store

_EN = {
    "'{name}' 확장이 꺼져 있음 — 켜기: stoner feature enable {name}":
        "the '{name}' extension is off — enable it: stoner feature enable {name}",
    "모르는 확장: {name} (있는 것: {names})": "unknown extension: {name} (available: {names})",
    "일·주 report (HTML·Slack), 정기 report 예약": "daily and weekly reports (HTML, Slack) and report schedules",
    "목표: 태그 + 바라는 상태·핵심 결과·기한": "goals: tag + desired state, key results, due date",
    "끝난 worktree 정리 (clean)": "cleaning up finished worktrees (clean)",
    "지난 대화 세션 찾기": "finding past conversation sessions",
    "다른 사람의 stoner 와 체인으로 메시지": "messages to other people's stoner over a chain",
    "연습 환경·튜토리얼": "practice environment and tutorial",
    "정기 report 예약 (stoner install-schedule --report)": "report schedule (stoner install-schedule --report)",
    "listen 이 체인에서 받기·보내기": "listen receives and posts over the chain",
    "켬": "on", "끔": "off",
    "프리셋: {preset}": "preset: {preset}", "(고른 적 없음 — 모두 켜짐)": "(none chosen — everything on)",
    "코어 (늘 켜짐): {core}": "core (always on): {core}",
    "작업 장부": "work ledger", "우편함": "mailbox", "승인 원장": "approval ledger", "텔레그램 승인": "Telegram approvals",
    "켜기·끄기: stoner feature enable|disable <이름> (끄면 기록은 남고 명령만 멈춤)":
        "toggle: stoner feature enable|disable <name> (turning off keeps records and only stops commands)",
    "'{name}' 켬": "'{name}' on", "'{name}' 끔 (기록은 그대로)": "'{name}' off (records kept)",
    "'{name}' 은 이미 켜져 있음": "'{name}' is already on", "'{name}' 은 이미 꺼져 있음": "'{name}' is already off",
    "  선택 패키지 필요: {deps} (pip install 'stoner[{extra}]')": "  needs optional packages: {deps} (pip install 'stoner[{extra}]')",
    "  필요하면: {step}": "  if you want it: {step}",
    "설정 스냅샷 저장: {path}": "settings snapshot saved: {path}",
}
t = i18n.translator(_EN)

MANIFEST_VERSION = 1
PRESETS = ("minimal", "full")
PRESET_KEY = "setup_preset"
MANIFEST_KEY = "setup_manifest"
FEATURES_KEY = "features"
PROGRESS_KEY = "setup_progress"  # 끝나지 않은 setup 단계 (다시 실행하면 이어서 끝냄)
OWN_KEYS = (PRESET_KEY, MANIFEST_KEY, FEATURES_KEY, PROGRESS_KEY)

# 코어 서비스: 끌 수 없음. 확장의 requires 는 이 이름만 씀
CORE = ("ledger", "mailbox", "approval", "telegram")
_CORE_LABELS = {"ledger": "작업 장부", "mailbox": "우편함", "approval": "승인 원장", "telegram": "텔레그램 승인"}


@dataclass(frozen=True)
class Feature:
    name: str
    summary: str
    commands: tuple[str, ...] = ()        # CLI 하위 명령 (별칭 포함)
    mcp_tools: tuple[str, ...] = ()       # MCP 도구 이름
    setup_steps: tuple[str, ...] = ()     # 켰을 때 사용자가 따로 할 수 있는 설치 단계 (setup 이 자동으로 하지 않음)
    optional_deps: tuple[str, ...] = ()   # pyproject optional-dependencies
    extra: str = ""                       # 그 의존성 묶음 이름
    requires: tuple[str, ...] = ("ledger",)


FEATURES: dict[str, Feature] = {f.name: f for f in (
    Feature("report", "일·주 report (HTML·Slack), 정기 report 예약", commands=("report",), mcp_tools=("report",),
            setup_steps=("정기 report 예약 (stoner install-schedule --report)",)),
    Feature("goals", "목표: 태그 + 바라는 상태·핵심 결과·기한", commands=("goal",), mcp_tools=("goal",)),
    Feature("clean", "끝난 worktree 정리 (clean)", commands=("clean", "gc")),
    Feature("search", "지난 대화 세션 찾기", commands=("search",), mcp_tools=("search",)),
    Feature("agentnet", "다른 사람의 stoner 와 체인으로 메시지", commands=("net",),
            setup_steps=("listen 이 체인에서 받기·보내기",), optional_deps=("eth-account", "cryptography"),
            extra="agentnet", requires=("mailbox",)),
    Feature("practice", "연습 환경·튜토리얼", commands=("practice", "tutorial")),
)}

_BY_COMMAND = {c: f.name for f in FEATURES.values() for c in f.commands}
_BY_TOOL = {tool: f.name for f in FEATURES.values() for tool in f.mcp_tools}


class Disabled(Exception):
    """꺼진 확장을 부름. 메시지가 켜는 법 한 줄."""


def hint(name: str) -> str:
    return t("'{name}' 확장이 꺼져 있음 — 켜기: stoner feature enable {name}", name=name)


def _check(name: str) -> Feature:
    if name not in FEATURES:
        raise SystemExit(t("모르는 확장: {name} (있는 것: {names})", name=name, names=", ".join(FEATURES)))
    return FEATURES[name]


def preset(conn: sqlite3.Connection) -> str | None:
    return store.get_setting(conn, PRESET_KEY, "") or None


def enabled_names(conn: sqlite3.Connection) -> list[str]:
    """켜진 확장 이름 (매니페스트 순서). features 설정이 없으면 모두."""
    raw = conn.execute("SELECT value FROM setting WHERE key = ?", (FEATURES_KEY,)).fetchone()
    if raw is None:
        return list(FEATURES)
    chosen = {n.strip() for n in raw[0].split(",") if n.strip()}
    return [n for n in FEATURES if n in chosen]


def is_enabled(conn: sqlite3.Connection, name: str) -> bool:
    return name in enabled_names(conn)


@contextmanager
def _write(conn: sqlite3.Connection):
    """목록 읽기부터 쓰기까지 한 쓰기 트랜잭션 (동시에 켜고 끄는 두 명령이 서로의 결과를 덮지 않게).
    호출한 쪽이 이미 트랜잭션 안이면(앞에서 쓴 것이 있음 → 쓰기 잠금을 쥠) 그 안에서 함."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def _save(conn: sqlite3.Connection, names) -> None:
    chosen = set(names)
    store.set_setting(conn, FEATURES_KEY, ",".join(n for n in FEATURES if n in chosen))
    store.set_setting(conn, MANIFEST_KEY, str(MANIFEST_VERSION))


def apply_preset(conn: sqlite3.Connection, name: str) -> bool:
    """프리셋을 고름. 바뀐 게 있으면 True. 기록·다른 설정은 건드리지 않음."""
    if name not in PRESETS:
        raise SystemExit(f"preset: {' | '.join(PRESETS)}")
    with _write(conn):
        before = (preset(conn), enabled_names(conn), store.get_setting(conn, MANIFEST_KEY, ""))
        store.set_setting(conn, PRESET_KEY, name)
        _save(conn, FEATURES if name == "full" else ())
        return before != (preset(conn), enabled_names(conn), store.get_setting(conn, MANIFEST_KEY, ""))


def would_change(conn: sqlite3.Connection, name: str) -> bool:
    want = list(FEATURES) if name == "full" else []
    return (preset(conn), enabled_names(conn)) != (name, want)


def enable(conn: sqlite3.Connection, name: str) -> bool:
    """확장 켜기. 이미 켜져 있으면 False. 스키마는 store.connect 가 늘 맞추므로(멱등) 따로 할 이전이 없고,
    확장이 가진 hook 도 없음 — 명령·도구가 다시 보이기만 함."""
    _check(name)
    with _write(conn):
        names = enabled_names(conn)
        if name in names:
            return False
        _save(conn, [*names, name])
        return True


def disable(conn: sqlite3.Connection, name: str) -> bool:
    """확장 끄기 (기록은 그대로). 이미 꺼져 있으면 False."""
    _check(name)
    with _write(conn):
        names = enabled_names(conn)
        if name not in names:
            return False
        _save(conn, [n for n in names if n != name])
        return True


def command_feature(command: str | None, *, report: str | None = None, uninstall: bool = False) -> str | None:
    """CLI 하위 명령이 속한 확장. install-schedule 은 --report 일 때만 report 확장이고, 해제(--uninstall)는
    꺼져 있어도 허용 (예전에 걸어 둔 예약을 끌 수 있어야 함)."""
    if command == "install-schedule":
        return "report" if report and not uninstall else None
    return _BY_COMMAND.get(command or "")


def tool_feature(tool: str | None) -> str | None:
    return _BY_TOOL.get(tool or "")


def gate_command(command: str | None, *, report: str | None = None, uninstall: bool = False) -> str | None:
    """꺼진 확장 명령이면 안내 한 줄, 아니면 None. 확장 명령일 때만 DB 를 열고, DB 가 아직 없으면(갓 설치) 모두 켜진 것."""
    name = command_feature(command, report=report, uninstall=uninstall)
    if name is None or not store.db_path().exists():
        return None
    conn = store.connect()
    try:
        return None if is_enabled(conn, name) else hint(name)
    finally:
        conn.close()


def gate_tool(conn: sqlite3.Connection, tool: str | None) -> None:
    name = tool_feature(tool)
    if name is not None and not is_enabled(conn, name):
        raise Disabled(hint(name))


def visible_tools(conn: sqlite3.Connection, tools: list[dict]) -> list[dict]:
    """MCP tools/list: 꺼진 확장의 도구는 빼고 보임 (Rust stoner-mcp 도 shared/features.json 으로 같은 판정)."""
    on = set(enabled_names(conn))
    return [tool for tool in tools if (name := tool_feature(tool.get("name"))) is None or name in on]


# --- setup 지원: 스냅샷·진행 표시·미리보기 --------------------------------------------------------

# 스냅샷에 넣지 않는 설정: 이름이 비밀값 같은 키, 값이 자격 증명 모양인 키 (CLI 가 가리는 slack_webhook 포함)
_SECRET = re.compile(r"token|secret|password|passwd|private|webhook|credential|auth|key$", re.I)
_SECRET_VALUE = re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{20,}|"
                           r"AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})")


def _secret(key: str, value: str) -> bool:
    from stoner.channels import redact
    return bool(_SECRET.search(key) or _SECRET_VALUE.search(value or "") or redact(value or "") != (value or ""))


# DB 를 열기만 해도 store 가 써 넣는 키 (사용자가 정한 설정이 아님)
_AUTO_KEYS = ("schema_code_time", "health_v1_started")


def has_user_settings(conn: sqlite3.Connection) -> bool:
    """기존 설치 판정: 자동으로 생기는 키·프리셋 메타데이터 말고 설정이 하나라도 있는지."""
    return any(k not in OWN_KEYS and k not in _AUTO_KEYS for (k,) in conn.execute("SELECT key FROM setting"))


def snapshot_dir() -> Path:
    return store.db_path().parent / "backups" / "settings"


def snapshot(conn: sqlite3.Connection, now: float | None = None) -> Path:
    """설정을 바꾸기 전 setting 표 사본 (비밀처럼 보이는 키 제외, 사용자 전용 권한). 경로를 돌려줌."""
    now = time.time() if now is None else now
    rows, omitted = {}, []
    for k, v in conn.execute("SELECT key, value FROM setting ORDER BY key"):
        if _secret(k, v):
            omitted.append(k)  # 이름만 남김 (복원할 때 따로 넣어야 하는 값)
        else:
            rows[k] = v
    folder = snapshot_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    path = folder / f"settings-{stamp}.json"
    n = 1
    while path.exists():
        n += 1
        path = folder / f"settings-{stamp}-{n}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"taken_at": now, "manifest": MANIFEST_VERSION, "settings": rows, "omitted": omitted}, f,
                  ensure_ascii=False, indent=2)
        f.write("\n")
    return path


def set_progress(step: str | None) -> None:
    conn = store.connect()
    try:
        with conn:
            if step is None:
                conn.execute("DELETE FROM setting WHERE key = ?", (PROGRESS_KEY,))
            else:
                store.set_setting(conn, PROGRESS_KEY, step)
    finally:
        conn.close()


def progress() -> str | None:
    if not store.db_path().exists():
        return None
    conn = store.connect()
    try:
        return store.get_setting(conn, PROGRESS_KEY, "") or None
    finally:
        conn.close()


def render(conn: sqlite3.Connection) -> str:
    on = set(enabled_names(conn))
    lines = [t("프리셋: {preset}", preset=preset(conn) or t("(고른 적 없음 — 모두 켜짐)")),
             t("코어 (늘 켜짐): {core}", core=", ".join(t(_CORE_LABELS[c]) for c in CORE))]
    width = max(len(n) for n in FEATURES)
    for f in FEATURES.values():
        lines.append(f"  {f.name.ljust(width)}  {t('켬') if f.name in on else t('끔'):<3}  {t(f.summary)}")
    lines.append(t("켜기·끄기: stoner feature enable|disable <이름> (끄면 기록은 남고 명령만 멈춤)"))
    return "\n".join(lines)


def enable_notes(name: str) -> list[str]:
    f = FEATURES[name]
    notes = [t("  필요하면: {step}", step=t(s)) for s in f.setup_steps]
    if f.optional_deps:
        notes.append(t("  선택 패키지 필요: {deps} (pip install 'stoner[{extra}]')", deps=", ".join(f.optional_deps),
                       extra=f.extra))
    return notes


def main(action: str | None, name: str | None) -> int:
    conn = store.connect()
    try:
        if not action or action == "list":
            print(render(conn))
            return 0
        if not name:
            raise SystemExit("stoner feature enable|disable <name>")
        with conn:
            changed = enable(conn, name) if action == "enable" else disable(conn, name)
        if action == "enable":
            print(t("'{name}' 켬", name=name) if changed else t("'{name}' 은 이미 켜져 있음", name=name))
            for note in enable_notes(name) if changed else []:
                print(note)
        else:
            print(t("'{name}' 끔 (기록은 그대로)", name=name) if changed else t("'{name}' 은 이미 꺼져 있음", name=name))
        return 0
    finally:
        conn.close()
