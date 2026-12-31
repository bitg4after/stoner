"""설치 한 번에 하기(stoner setup)와 설치 상태 점검(stoner doctor).
필수 항목이 없으면 stoner 가 동작하지 않고, 선택 항목이 없으면 해당 기능만 빠짐."""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from stoner import codex_config, codex_sandbox, guard, hooks_install, i18n, install, store

_EN = {
    "설정": "Setup",
    "설정 미리보기": "Setup preview",
    "연동 설정": "Integrations",
    "환경 점검": "Environment checks",
    "{agent}: 훅 {hooks} · MCP {mcp} · 스킬 {skill}": "{agent}: hooks {hooks} · MCP {mcp} · skill {skill}",
    "다시 연결": "relink",
    "Codex 권한 규칙 확인 필요 → stoner doctor": "Codex permission rules need review → stoner doctor",
    "주기 sync 등록 예정 (launchd)": "would schedule periodic sync (launchd)",
    "전체 미리보기: stoner setup --dry-run --verbose": "full preview: stoner setup --dry-run --verbose",
    "연동을 설정하려면 같은 명령에서 --dry-run 을 빼고 실행":
        "run the same command without --dry-run to configure integrations",
    "Claude 읽기 전용 자동 허용 (fast_read)": "Claude read-only auto-allow (fast_read)",
    "allow · 끄려면 stoner config set fast_read off": "allow · disable with stoner config set fast_read off",
    "{mode} · 켜려면 stoner config set fast_read allow": "{mode} · enable with stoner config set fast_read allow",
    "패키지 업데이트": "package updates",
    "떠 있는 MCP 서버 버전": "running MCP server version", "MCP 서버 버전": "MCP server version",
    "옛 코드 {n}개: {who}": "{n} on old code: {who}", "모두 설치본과 같음": "all match the installed version",
    "세션 {sid}": "session {sid}",
    "업그레이드 전 코드로 도는 MCP 서버 → 새 도구가 안 보이거나 import 오류. 그 세션에서 /mcp 로 stoner 를 다시 연결하거나 세션을 다시 시작":
        "MCP servers still on pre-upgrade code → new tools missing or import errors. Reconnect stoner with /mcp in "
        "that session or restart it",
    "필수": "required", "선택": "optional", "있음": "ok", "없음": "missing",
    "Python 3.11 이상": "Python 3.11+", "stoner 명령 (PATH)": "stoner command (PATH)",
    "에이전트 (Claude Code 또는 Codex)": "agent (Claude Code or Codex)",
    "작업 폴더 (worktree 를 찾을 곳)": "work folder (where worktrees are found)",
    "hook 등록": "hooks registered", "MCP 서버 등록": "MCP server registered", "스킬 연결": "skill linked",
    "Codex sandbox 설정 (workspace-write)": "Codex sandbox settings (workspace-write)",
    "STONER_ROOT 를 별도 작업 폴더로 바꾸고 다시 실행": "Set STONER_ROOT to a dedicated work folder and rerun setup.",
    "Codex sandbox 에 사용할 별도 작업 폴더 입력 (Enter 로 건너뜀): ":
        "Enter a dedicated work folder for the Codex sandbox (Enter to skip): ",
    "Codex hook 기능 켜짐 (config.toml [features] hooks = true)": "Codex hooks enabled (config.toml [features] hooks = true)",
    "gh (GitHub CLI)": "gh (GitHub CLI)", "twg (Jira 조회)": "twg (Jira lookup)", "herdr (터미널 pane 관리)": "herdr (terminal panes)",
    "Orca CLI (orca)": "Orca CLI (orca)",
    "Orca 를 쓸 때만 필요: 없으면 Orca 터미널에 버튼 답·이동·닫기·직접 입력 안 됨":
        "only needed with Orca: without it, Orca terminals get no button answers, focus, closing or direct input",
    "Rust 스캐너 (stoner-scan)": "Rust scanner (stoner-scan)",
    "Rust hook·MCP (stoner-hook·stoner-wait·stoner-mcp)": "Rust hook·MCP (stoner-hook, stoner-wait, stoner-mcp)",
    "없거나 소스보다 오래됨 → hook·MCP 가 Python 으로 동작 (느리고 메모리를 더 씀, stoner install-scanner)":
        "missing or older than the source → hooks and MCP run on Python (slower, more memory; run stoner install-scanner)",
    "없거나 소스보다 오래됨 → worktree 스캔이 느림 (Python 방식으로 동작, stoner install-scanner)":
        "missing or older than the source → worktree scans are slower (Python scan is used, run stoner install-scanner)",
    "주기 sync (launchd)": "periodic sync (launchd)", "Jira 주소 (설정 jira_url)": "Jira URL (setting jira_url)",
    "Slack webhook (report 발행)": "Slack webhook (report publishing)",
    "Slack 채널 (stoner listen --channel slack)": "Slack channel (stoner listen --channel slack)",
    "에이전트 선로 (다른 사람 요청을 relay 로 함께 받기)": "agent lane (also receive other people's requests over the relay)",
    "없으면 세션 기록이 안 남음": "without it no sessions are recorded",
    "없으면 에이전트가 메시지 도구를 못 씀 (CLI 는 됨)": "without it agents cannot use message tools (CLI still works)",
    "없으면 에이전트가 stoner 사용법을 모름": "without it agents do not know how to use stoner",
    "없으면 PR 상태·머지 감지·자동정리 판정 안 함": "without it no PR status, merge detection or auto-clean verdicts",
    "없으면 Jira 상태·티켓 제목 안 보임": "without it no Jira status or ticket titles",
    "없으면 Codex 알림·pane 이동·직접 입력 안 됨 (Claude 는 hook 으로 받음)":
        "without it no Codex notices, pane jump or direct input (Claude still receives via hooks)",
    "없으면 stoner sync 를 직접 실행해야 PR·Jira 변경이 반영됨": "without it run stoner sync yourself to pick up PR/Jira changes",
    "없으면 top 에서 티켓을 브라우저로 못 엶": "without it top cannot open tickets in the browser",
    "없으면 report --slack 못 씀": "without it report --slack is unavailable",
    "summarizer (report 요약 문단)": "summarizer (report summary paragraph)",
    "doctor_command (AI 진단)": "doctor_command (AI diagnosis)",
    "사용자 지정 명령": "custom command",
    "dispatcher 엔진의 CLI 를 설치하거나 stoner config set {key} '<명령>' 으로 설정":
        "install the dispatcher engine's CLI or configure it with stoner config set {key} '<command>'",
    "필수 항목 {n}개 없음 → 위 항목부터 설치 필요": "{n} required items missing → install them first",
    "필수 항목 모두 있음": "all required items present",
    "작업 폴더 {root} 없음": "work folder {root} not found",
    "작업 폴더: {root}": "work folder: {root}",
    "데이터 폴더 권한을 사용자 전용으로 좁힘 ({n}개): {path}": "narrowed data folder permissions to owner only ({n} items): {path}",
    "작업 폴더 추정: {root} (세션이 작업한 레포 {n}개)": "work folder guess: {root} ({n} repos your sessions worked in)",
    "작업 폴더 추정: {root} (세션 기록에서 못 찾아 흔한 폴더로 정함)":
        "work folder guess: {root} (nothing found in session history, using a common folder)",
    "Enter 로 확정하거나 다른 경로 입력: ": "press Enter to accept or type another path: ",
    "{root} 아래 3단계 안에 git 레포가 없음 → 레포들이 모여 있는 폴더를 입력":
        "no git repos within 3 levels under {root} → enter the folder that holds your repos",
    "stoner 소스가 임시 폴더에 있음 ({src}) → 지워지면 stoner 가 깨짐. 계속 둘 폴더에 받아서 설치 필요":
        "the stoner source is in a temp folder ({src}) → stoner breaks when it is removed. Clone it somewhere permanent and reinstall",
    "stoner 소스가 작업 브랜치({branch}) checkout 에 있음 ({src}) → stoner clean 등으로 지우면 stoner 가 깨짐. 기준 브랜치(prod·main) checkout 에서 설치 권장":
        "the stoner source is in a work-branch ({branch}) checkout ({src}) → stoner breaks if that checkout is removed (e.g. by stoner clean). Install from a base-branch (prod/main) checkout",
    "stoner 소스 위치": "stoner source location",
    "처음이면 stoner tutorial — 에이전트와 함께 sync·top·report·clean 을 따라 해 봄":
        "new here? stoner tutorial — an agent walks you through sync, top, report and clean",
    "최신 버전": "latest version",
    "10분마다 stoner sync 를 등록할까? (PR 머지·Jira 상태 변경이 자동 반영됨, 나중에 stoner uninstall 로 해제)":
        "Register stoner sync every 10 minutes? (PR merges and Jira changes show up automatically; stoner uninstall removes it)",
    "다음 단계": "next steps",
    "Slack 공개 채널 요약·링크를 다른 로컬 에이전트와 공유(선택, off 시 기존 메모·미리알림 유지) → stoner config set slack_memos on · macOS 미리알림 안내 → stoner config get slack_memos":
        "Share Slack public channel summaries and links with other local agents (optional, off keeps existing memos and reminders) → stoner config set slack_memos on · macOS Reminders help → stoner config get slack_memos",
    "선택 항목은 필요할 때 설치 후 stoner doctor 로 다시 확인": "install optional items when needed, then re-check with stoner doctor",
    "Codex 를 쓰면 ~/.codex/config.toml 의 [features] 에 hooks = true 추가 후 Codex 에서 stoner hook 신뢰 필요":
        "if you use Codex, add hooks = true under [features] in ~/.codex/config.toml and trust the stoner hooks in Codex",
    "이미 떠 있는 에이전트 세션은 다시 시작해야 hook·MCP 가 붙음": "restart running agent sessions to pick up hooks and MCP",
    "Jira 주소 설정: stoner config set jira_url https://<site>.atlassian.net/browse/":
        "set the Jira URL: stoner config set jira_url https://<site>.atlassian.net/browse/",
    "dispatcher 자동 기동 (설정 dispatcher_command)": "dispatcher auto-start (setting dispatcher_command)",
    "dispatcher 원칙 (설정 dispatcher_principles)": "dispatcher principles (setting dispatcher_principles)",
    "stoner 기본 원칙 (stoner role --principles 로 봄)": "stoner's default principles (see them with stoner role --principles)",
    "off: 원칙 없이 띄움": "off: started without principles",
    "없으면 Slack·Telegram 으로 받은 일이 dispatcher 를 맡는 세션이 생길 때까지 대기 (stoner setup 이 제안)":
        "without it work from Slack/Telegram waits until a session takes the dispatcher role (stoner setup suggests one)",
    "listen 상시 실행 (launchd)": "listen always on (launchd)",
    "사용자 응답 대기 탭 옮기기 (wait_tab)": "move tabs waiting for the user (wait_tab)",
    "켜짐: 답을 기다리는 작업 세션 탭을 {ws} workspace 로 옮김 (못 옮기는 터미널은 제목 앞 ⏳, Orca 는 기본 안 함) · "
    "끄려면 stoner config set wait_tab off":
        "on: tabs of working sessions waiting for your answer move to the {ws} workspace (a ⏳ title prefix where tabs "
        "cannot move, nothing in Orca by default) · to turn it off: stoner config set wait_tab off",
    "꺼짐: 답을 기다리는 탭을 옮기지 않음 (켜려면 stoner config set wait_tab on)":
        "off: tabs waiting for your answer stay where they are (to turn it on: stoner config set wait_tab on)",
    "쉬는 세션 자동 깨우기 (터미널 자동 입력)": "wake idle sessions (auto typing into the terminal)",
    "켜짐 · 끄려면 stoner config set wake_terminal off": "on · to turn it off: stoner config set wake_terminal off",
    "꺼짐: 깨울 대기자가 없는 쉬는 세션은 다음 입력까지 메시지를 못 받음 (켜려면 stoner config set wake_terminal on)":
        "off: an idle session with no waiter gets messages only at its next input "
        "(to turn it on: stoner config set wake_terminal on)",
    "없으면 stoner listen 을 직접 켜 둬야 채널 메시지를 받음 (stoner install-listen --channel <채널>)":
        "without it keep stoner listen running yourself to get channel messages (stoner install-listen --channel <channel>)",
    "listen 이 설치본과 다른 코드로 돎 → 실험 옵션이 필요 없으면 stoner install-listen --channel {channel} 로 되돌림":
        "listen runs code other than the install → if the experimental options are not needed, restore it with "
        "stoner install-listen --channel {channel}",
    "<채널>": "<channel>",
    "Slack·Telegram 으로 받은 일은 stoner listen 이 dispatcher 세션을 띄워 나눠 줌. 띄울 도구 (설치된 것):":
        "stoner listen starts a dispatcher session to hand out work from Slack/Telegram. Tool to start it (installed):",
    "(감지)": "(detected)",
    "번호 선택 (Enter = {tool}, n = 건너뜀, 나중에 stoner config set dispatcher_command 로 바꿈): ":
        "Pick a number (Enter = {tool}, n = skip, change later with stoner config set dispatcher_command): ",
    "dispatcher_command 저장: preset:{tool}": "saved dispatcher_command: preset:{tool}",
    "  (실제 실행은 기존 stoner-dispatcher workspace 가 있으면 그 안에 탭을 더함)":
        "  (at launch it adds a tab to the existing stoner-dispatcher workspace when there is one)",
    "dispatcher 를 띄울 터미널 도구를 못 찾음 → 직접 설정: stoner config set dispatcher_command '<명령>' (docs/spec/ingress-v1.md)":
        "no terminal tool found to start the dispatcher → set it yourself: stoner config set dispatcher_command '<command>' (docs/spec/ingress-v1.md)",
    "{channel} 채널 메시지 받기 상시 실행: stoner install-listen --channel {channel}":
        "keep receiving {channel} messages: stoner install-listen --channel {channel}",
    "프리셋 {preset} 미리보기": "Preset {preset} preview",
    "켜는 코어: {core}": "core turned on: {core}",
    "hooks: {agent} {path} → {events}": "hooks: {agent} {path} → {events}",
    "hooks: {agent} 없음 → 건너뜀": "hooks: {agent} not found → skipped",
    "services: stoner listen (telegram) — 설치는 stoner install-listen --channel telegram":
        "services: stoner listen (telegram) — install with stoner install-listen --channel telegram",
    "services: 등록 안 함 — 주기 sync · 정기 report · 미리알림 연동 · watchdog":
        "services: not registered — periodic sync · report schedule · Reminders sync · watchdog",
    "prompts: Claude 일상 도구 자동 승인 · cmux 권한 · Codex hook 등록 · Codex sandbox (설치된 것만, 대화형일 때만)":
        "prompts: Claude routine-tool auto-approve · cmux permissions · Codex hook registration · Codex sandbox "
        "(only for installed tools, only when interactive)",
    "optional packages: 설치 안 함 — {deps}": "optional packages: not installed — {deps}",
    "꺼 두는 확장: {names} (켜기: stoner feature enable <이름>)":
        "extensions left off: {names} (enable: stoner feature enable <name>)",
    "지난 setup 이 끝나지 않음 (unfinished: {step}) → 이어서 진행": "previous setup unfinished ({step}) → resuming",
    "기존 설정을 바꾸기 전 스냅샷: {path}": "snapshot before changing existing settings: {path}",
    "프리셋: {preset} (기존 예약·연동은 그대로 둠)": "preset: {preset} (existing schedules and integrations left as they are)",
    "프리셋: {preset}": "preset: {preset}",
    "텔레그램 승인: 봇 토큰을 키체인 stoner.telegram 에 저장 → stoner install-listen --channel telegram (docs/channels.md)":
        "Telegram approvals: store the bot token in the Keychain item stoner.telegram → "
        "stoner install-listen --channel telegram (docs/channels.md)",
    "확장 보기·켜기: stoner feature": "see or enable extensions: stoner feature",
    "어디서 쓰나요? (Slack·Telegram 으로 일을 받는 채널을 고름)": "Where will you use it? (picks the channel that receives work from Slack or Telegram)",
    "개인": "personal", "회사·팀": "company or team",
    "번호 선택 (Enter = {choice}, n = 건너뜀, 나중에 stoner channel setup 으로 바꿈): ":
        "choose a number (Enter = {choice}, n = skip, change later with stoner channel setup): ",
    "Telegram 개인 봇": "Telegram personal bot", "Slack 개인 앱 (내 Slack 앱·토큰)": "Slack personal app (your own Slack app and tokens)",
    "Slack 공용 relay (회사가 운영하는 서버)": "Slack shared relay (a server your company runs)",
    "relay 주소 (https://…, Enter 면 /stoner-link 응답의 --server 를 씀): ":
        "relay URL (https://…, Enter to use the --server from the /stoner-link reply): ",
    "Slack 에서 /stoner-link → 응답의 stoner channel link slack … 명령을 이 PC 터미널에서 실행":
        "run /stoner-link in Slack → run the stoner channel link slack … command it shows in this PC's terminal",
}
t = i18n.translator(_EN)

@dataclass
class Check:
    name: str
    required: bool
    ok: bool
    detail: str = ""
    missing_effect: str = ""
    compact_label: str = ""


@dataclass
class _Integrations:
    hooks: list[str]
    mcp: list[str]
    skills: list[Path]


def _which(name: str) -> str | None:
    return shutil.which(name)


def _hooks_installed() -> list[str]:
    found = []
    for agent, (path, events, _async) in hooks_install.TARGETS.items():
        if path.exists():
            try:
                config = json.loads(path.read_text())
            except ValueError:
                continue
            if hooks_install.installed(config, agent, events):
                found.append(agent)
    return found


def _mcp_installed() -> list[str]:
    found = []
    if _which("claude") and subprocess.run(["claude", "mcp", "get", "stoner"], capture_output=True).returncode == 0:
        found.append("claude")
    servers = _codex_settings().get("mcp_servers")
    if isinstance(servers, dict) and isinstance(servers.get("stoner"), dict):
        found.append("codex")
    return found


def _codex_settings() -> dict:
    try:
        return codex_config.parse(codex_config.read(codex_config.config_path()) or "")
    except (OSError, ValueError):
        return {}


def _codex_hooks_enabled() -> bool:
    features = _codex_settings().get("features")
    return isinstance(features, dict) and features.get("hooks") is True


def _integrations() -> _Integrations:
    return _Integrations(_hooks_installed(), _mcp_installed(), [p for p in install.SKILL_TARGETS if install.skill_linked(p)])


def _stale_mcp(conn) -> list[str]:
    from stoner import stale
    try:
        return stale.mcp_servers(conn)
    except Exception:  # noqa: BLE001 — ps 를 못 읽어도 doctor 는 계속
        return []


def checks(*, root: str | None = None, integrations: _Integrations | None = None) -> list[Check]:
    from stoner import ingress, top_tools, worklog

    conn = store.connect(own_schema=True)  # setup 은 지금 코드 기준으로 스키마를 맞춤 (더 새 코드 기록이 있어도)
    try:
        jira_url = os.environ.get("STONER_JIRA_URL") or store.get_setting(conn, "jira_url", "")
        webhook = os.environ.get("STONER_SLACK_WEBHOOK") or store.get_setting(conn, "slack_webhook", "")
        ai_checks = []
        for key, label, resolver in (
            ("summarizer", "summarizer (report 요약 문단)", worklog.summarizer),
            ("doctor_command", "doctor_command (AI 진단)", top_tools.command),
        ):
            try:
                command = resolver(conn, read_only=True)
            except (SystemExit, PermissionError) as exc:
                ai_checks.append(Check(t(label), False, False, missing_effect=str(exc)))
            else:
                detail = t("사용자 지정 명령") if command and command not in ingress.AI_COMMANDS.values() else command
                ai_checks.append(Check(t(label), False, bool(command), detail,
                                       t("dispatcher 엔진의 CLI 를 설치하거나 stoner config set {key} '<명령>' 으로 설정", key=key)))
        dispatcher = store.get_setting(conn, "dispatcher_command", "")
        principles = store.get_setting(conn, "dispatcher_principles", "").strip()
        from stoner import watchdog
        wake_terminal = watchdog.terminal_on(conn)
        from stoner import waittab
        wait_tab, wait_ws = waittab.enabled(conn), waittab.wait_workspace(conn)
        fast_read = guard.fast_read_mode(conn)
        from stoner.channels.slack import cli as slack_cli
        slack_ok, slack_detail, slack_missing = slack_cli.status(conn)
        lane_ok, lane_detail = slack_cli.lane_status(conn)
    finally:
        conn.close()
    from stoner import distribution, scanner, updates
    from stoner.git_scan import scanner_binary  # git_scan 은 무거워서 점검할 때만
    conn = store.connect()
    up_to_date, update_text = updates.summary(conn)  # 확인은 주기 sync·top·status 가 하루 한 번 (바로: update --check)
    stale_mcp = _stale_mcp(conn)  # #234: 업그레이드 전 코드로 떠 있는 MCP 서버 (세션 이름은 DB 에서)
    conn.close()
    brewed = distribution.brew_prefix() is not None
    scan_bin = scanner_binary()
    brew_reinstall = f"brew reinstall {distribution.BREW_FORMULA}"
    agents = [a for a in ("claude", "codex") if _which(a)]
    sync_plist = install.PLIST if install.PLIST.exists() else None
    listen_plist = install.listen_plist_path()
    listen_code = install.listen_code_problems()  # plist·실행 중 listen 이 설치본과 다른 코드를 가리키는 근거
    root =root if root is not None else store.work_root()
    integrations = integrations or _integrations()
    hooks, mcp = integrations.hooks, integrations.mcp
    skills = [str(p) for p in integrations.skills]
    out = [
        Check(t("Python 3.11 이상"), True, sys.version_info >= (3, 11), sys.version.split()[0]),
        Check("git", True, bool(_which("git")), _which("git") or ""),
        Check(t("stoner 명령 (PATH)"), True, bool(_which("stoner")), _which("stoner") or ""),
        Check(t("에이전트 (Claude Code 또는 Codex)"), True, bool(agents), ", ".join(agents)),
        Check(t("작업 폴더 (worktree 를 찾을 곳)"), True, Path(root).is_dir(), root),
        Check(t("stoner 소스 위치"), False, not (warning := source_warning()), str(distribution.source_tree()),
              warning or ""),
        Check(t("hook 등록"), True, bool(hooks) and set(agents) <= set(hooks), ", ".join(hooks),
              t("없으면 세션 기록이 안 남음")),
        Check(t("MCP 서버 등록"), False, bool(mcp), ", ".join(mcp), t("없으면 에이전트가 메시지 도구를 못 씀 (CLI 는 됨)")),
        Check(t("떠 있는 MCP 서버 버전"), False, not stale_mcp,
              t("옛 코드 {n}개: {who}", n=len(stale_mcp), who=", ".join(stale_mcp[:8]) + (" …" if len(stale_mcp) > 8 else ""))
              if stale_mcp else t("모두 설치본과 같음"),
              t("업그레이드 전 코드로 도는 MCP 서버 → 새 도구가 안 보이거나 import 오류. 그 세션에서 /mcp 로 stoner 를 다시 연결하거나 "
                "세션을 다시 시작"),
              compact_label=t("MCP 서버 버전")),
        Check(t("스킬 연결"), False, bool(skills), ", ".join(skills), t("없으면 에이전트가 stoner 사용법을 모름")),
        Check(t("gh (GitHub CLI)"), False, bool(_which("gh")), _which("gh") or "",
              t("없으면 PR 상태·머지 감지·자동정리 판정 안 함")),
        Check(t("twg (Jira 조회)"), False, bool(_which("twg")), _which("twg") or "", t("없으면 Jira 상태·티켓 제목 안 보임")),
        Check(t("herdr (터미널 pane 관리)"), False, bool(_which("herdr")), _which("herdr") or "",
              t("없으면 Codex 알림·pane 이동·직접 입력 안 됨 (Claude 는 hook 으로 받음)")),
        Check(t("Orca CLI (orca)"), False, bool(_which("orca")), _which("orca") or "",
              t("Orca 를 쓸 때만 필요: 없으면 Orca 터미널에 버튼 답·이동·닫기·직접 입력 안 됨")),
        Check(t("Rust 스캐너 (stoner-scan)"), False, bool(scan_bin), scan_bin or str(scanner.installed_path()),
              brew_reinstall if brewed else
              t("없거나 소스보다 오래됨 → worktree 스캔이 느림 (Python 방식으로 동작, stoner install-scanner)")),
        Check(t("Rust hook·MCP (stoner-hook·stoner-wait·stoner-mcp)"), False, scanner.native_ready(),
              str(scanner.bin_dir()), brew_reinstall if brewed else
              t("없거나 소스보다 오래됨 → hook·MCP 가 Python 으로 동작 (느리고 메모리를 더 씀, stoner install-scanner)")),
        Check(t("패키지 업데이트" if brewed else "최신 버전"), False, up_to_date, update_text, update_text),
        Check(t("주기 sync (launchd)"), False, sync_plist is not None, str(sync_plist or ""),
              t("없으면 stoner sync 를 직접 실행해야 PR·Jira 변경이 반영됨")),
        Check(t("Jira 주소 (설정 jira_url)"), False, bool(jira_url), jira_url, t("없으면 top 에서 티켓을 브라우저로 못 엶")),
        Check(t("Slack webhook (report 발행)"), False, bool(webhook), t("있음") if webhook else "",
              t("없으면 report --slack 못 씀")),
        *ai_checks,
        Check(t("Slack 채널 (stoner listen --channel slack)"), False, slack_ok, slack_detail,
              f"{slack_detail} {slack_missing}".strip()),
        Check(t("에이전트 선로 (다른 사람 요청을 relay 로 함께 받기)"), False, lane_ok, lane_detail, lane_detail),
        Check(t("dispatcher 자동 기동 (설정 dispatcher_command)"), False, bool(dispatcher), dispatcher,
              t("없으면 Slack·Telegram 으로 받은 일이 dispatcher 를 맡는 세션이 생길 때까지 대기 (stoner setup 이 제안)")),
        Check(t("dispatcher 원칙 (설정 dispatcher_principles)"), False, principles.lower() not in ("off", "none"),
              principles or t("stoner 기본 원칙 (stoner role --principles 로 봄)"), t("off: 원칙 없이 띄움")),
        Check(t("listen 상시 실행 (launchd)"), False, listen_plist.exists() and not listen_code, str(listen_plist),
              " · ".join([*listen_code, t("listen 이 설치본과 다른 코드로 돎 → 실험 옵션이 필요 없으면 stoner install-listen "
                                         "--channel {channel} 로 되돌림",
                                         channel=install.listen_plist_channel() or t("<채널>"))])
              if listen_code else
              t("없으면 stoner listen 을 직접 켜 둬야 채널 메시지를 받음 (stoner install-listen --channel <채널>)")),
        Check(t("쉬는 세션 자동 깨우기 (터미널 자동 입력)"), False, wake_terminal,
              t("켜짐 · 끄려면 stoner config set wake_terminal off"),
              t("꺼짐: 깨울 대기자가 없는 쉬는 세션은 다음 입력까지 메시지를 못 받음 (켜려면 stoner config set wake_terminal on)")),
        Check(t("사용자 응답 대기 탭 옮기기 (wait_tab)"), False, wait_tab,
              t("켜짐: 답을 기다리는 작업 세션 탭을 {ws} workspace 로 옮김 (못 옮기는 터미널은 제목 앞 ⏳, Orca 는 기본 안 함) · "
                "끄려면 stoner config set wait_tab off", ws=wait_ws),
              t("꺼짐: 답을 기다리는 탭을 옮기지 않음 (켜려면 stoner config set wait_tab on)")),
        Check(t("Claude 읽기 전용 자동 허용 (fast_read)"), False, fast_read == "allow",
              t("allow · 끄려면 stoner config set fast_read off"),
              t("{mode} · 켜려면 stoner config set fast_read allow", mode=fast_read)),
    ]
    if "codex" in agents:
        out.insert(6, Check(t("Codex hook 기능 켜짐 (config.toml [features] hooks = true)"), True, _codex_hooks_enabled()))
        try:
            sandbox_root = store.work_root() if os.environ.get("STONER_ROOT") else root
            ok, detail = codex_sandbox.status(codex_sandbox.required_roots(Path(sandbox_root)))
        except codex_sandbox.UnsafeRoot as exc:
            ok, detail = False, str(exc)
        out.append(Check(t("Codex sandbox 설정 (workspace-write)"), False, ok, detail, detail, compact_label="Codex sandbox"))
    return out


def _width(text: str) -> int:
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def doctor(*, root: str | None = None, compact: bool = False) -> int:
    """점검 결과 출력. 없는 필수 항목 수를 반환."""
    integrations = _integrations()
    results = checks(root=root, integrations=integrations)
    if compact:
        return _compact_doctor(results, integrations)
    width = max(_width(c.name) for c in results)
    for group, required in ((t("필수"), True), (t("선택"), False)):
        print(f"[{group}]")
        for c in (c for c in results if c.required == required):
            mark = "✓" if c.ok else "✗"
            note = c.detail if c.ok else (c.missing_effect or t("없음"))
            print(f"  {mark} {c.name}{' ' * (width - _width(c.name))}  {note}")
        print()
    missing = sum(1 for c in results if c.required and not c.ok)
    print(t("필수 항목 {n}개 없음 → 위 항목부터 설치 필요", n=missing) if missing else t("필수 항목 모두 있음"))
    if _which("codex") and (warnings := codex_sandbox.rule_warnings()):
        for warning in warnings:
            print(f"  ! {warning}")
    from stoner import incident
    if lines := incident.doctor_lines():  # 사건은 설치 점검 결과(종료 코드)에 넣지 않음
        print()
        print("\n".join(lines))
    return missing


_CWD_RE = re.compile(r'"cwd"\s*:\s*"([^"]+)"')
# 작업 폴더로 보지 않는 임시 폴더
_NOT_WORK = ("/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/")


def _session_cwds(days: int = 30, limit: int = 300) -> list[Path]:
    """최근 Claude·Codex 대화 기록의 작업 폴더. 파일 앞부분만 읽음 (cwd 는 첫 줄들에 있음)."""
    home = Path.home()
    files = glob.glob(str(home / ".claude/projects/*/*.jsonl")) + glob.glob(str(home / ".codex/sessions/*/*/*/*.jsonl"))
    since = time.time() - days * 86400
    files = sorted((f for f in files if os.path.getmtime(f) >= since), key=os.path.getmtime, reverse=True)[:limit]
    cwds = []
    for f in files:
        try:
            with open(f, errors="ignore") as fh:
                m = _CWD_RE.search(fh.read(65536))
        except OSError:
            continue
        if m:
            cwds.append(Path(m.group(1)))
    return cwds


def guess_root(cwds: list[Path] | None = None) -> tuple[Path, int]:
    """세션이 작업한 레포들이 가장 많이 모인 상위 폴더와 그 레포 수. 못 찾으면 (흔한 작업 폴더, 0).
    레포 위치는 git common dir 기준이라 다른 곳에 만든 worktree 도 원래 레포 자리로 셈
    (예: ~/work/app/.bare → ~/work, ~/work/app-DP-1 worktree → ~/work/app/.git → ~/work)."""
    from stoner import hook
    from stoner.git_scan import _common_dir
    home = Path.home()
    repos: dict[Path, set[Path]] = {}
    seen: dict[Path, Path | None] = {}
    for cwd in _session_cwds() if cwds is None else cwds:
        rel = cwd.relative_to(home).parts if cwd.is_relative_to(home) else ()
        if any(x in str(cwd) + "/" for x in _NOT_WORK) or any(p.startswith(".") for p in rel):  # 숨은 폴더: ~/.claude/plugins 등
            continue
        top = hook.worktree_root(cwd)
        if not top:
            continue
        if top not in seen:
            seen[top] = _common_dir(top)
        common = seen[top]
        if not common:
            continue
        repo_dir = common.parent if common.name in (".git", ".bare") else common
        parent = repo_dir.parent
        if parent == parent.parent or not parent.is_relative_to(home):
            continue
        repos.setdefault(parent, set()).add(common)
    if not repos:
        return store.default_root(), 0
    best = max(repos, key=lambda p: (len(repos[p]), -len(p.parts)))
    return best, len(repos[best])


def _repo_count(path: Path) -> int:
    from stoner.git_scan import discover_repos
    return len(discover_repos(path))


def _choose_root(dry_run: bool) -> Path:
    """설정한 root 가 없을 때: 세션 기록으로 추정 → 터미널이면 확인·수정 받음. 레포가 하나도 없는 폴더는 다시 물음."""
    guess, n = guess_root()
    print(t("작업 폴더 추정: {root} (세션이 작업한 레포 {n}개)", root=guess, n=n) if n
          else t("작업 폴더 추정: {root} (세션 기록에서 못 찾아 흔한 폴더로 정함)", root=guess))
    path = guess
    if sys.stdin.isatty() and not dry_run:
        while True:
            answer = input(t("Enter 로 확정하거나 다른 경로 입력: ")).strip()
            path = Path(answer).expanduser().resolve() if answer else guess
            if not path.is_dir():
                print(t("작업 폴더 {root} 없음", root=path))
                continue
            if _repo_count(path) == 0:
                print(t("{root} 아래 3단계 안에 git 레포가 없음 → 레포들이 모여 있는 폴더를 입력", root=path))
                continue
            break
    return path


def source_warning() -> str | None:
    """stoner 소스가 사라질 수 있는 곳(임시 폴더·작업 브랜치 worktree)에 있으면 경고 문구.
    -e 설치라 소스 폴더가 지워지면 stoner 명령과 hook 이 같이 깨짐."""
    from stoner import distribution
    from stoner.git_scan import BASE_BRANCHES
    if distribution.brew_prefix():
        return None
    src = Path(__file__).resolve().parents[2]
    if any(x in str(src) + "/" for x in _NOT_WORK):
        return t("stoner 소스가 임시 폴더에 있음 ({src}) → 지워지면 stoner 가 깨짐. 계속 둘 폴더에 받아서 설치 필요", src=src)
    out = subprocess.run(["git", "-C", str(src), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True)
    branch = out.stdout.strip() if out.returncode == 0 else None
    if branch and branch not in BASE_BRANCHES:
        return t("stoner 소스가 작업 브랜치({branch}) checkout 에 있음 ({src}) → stoner clean 등으로 지우면 stoner 가 깨짐. "
                 "기준 브랜치(prod·main) checkout 에서 설치 권장", branch=branch, src=src)
    return None


def linked_channels(conn) -> list[str]:
    """stoner listen 으로 받을 준비가 된 채널 (토큰·연결이 있음)."""
    from stoner.channels.slack import cli as slack_cli
    from stoner.channels.telegram import bot as telegram
    found = ["slack"] if slack_cli.status(conn)[0] else []
    if store.get_setting(conn, "telegram_allowed_users", "") and telegram.token():
        found.append("telegram")
    return found


def _choose(options: list[tuple[str, str]], default: str) -> str | None:
    """(키, 표시) 중 번호로 고름. Enter 는 default, n 은 건너뜀(None)."""
    for i, (_, label) in enumerate(options, 1):
        print(f"  {i}) {label}")
    names = dict(options)
    while True:
        answer = input(t("번호 선택 (Enter = {choice}, n = 건너뜀, 나중에 stoner channel setup 으로 바꿈): ",
                         choice=names[default])).strip().lower()
        if not answer:
            return default
        if answer in ("n", "no"):
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1][0]


def setup_channel(dry_run: bool, interactive: bool, relay: str | None = None) -> list[str]:
    """채널이 아직 없을 때 사용 환경(개인 / 회사·팀)과 채널·Slack 연결 방식을 고르게 함. 새 모드 값은 저장하지 않고
    기존 설정(slack_mode·slack_relay_url)만 채움. relay 를 주면 묻지 않고 relay 로. 이미 연결된 채널이 있거나
    Slack 모드를 정해 두었으면 건드리지 않음. 다음 단계 안내 줄을 반환."""
    from stoner.channels.slack import cli as slack_cli
    if dry_run or not (relay or interactive):
        return []
    conn = store.connect()
    try:
        configured = linked_channels(conn) or store.get_setting(conn, "slack_mode", "")
    finally:
        conn.close()
    if configured:
        return []
    link_note = t("Slack 에서 /stoner-link → 응답의 stoner channel link slack … 명령을 이 PC 터미널에서 실행")
    if relay:
        slack_cli.set_relay(relay)
        return [link_note]
    print(t("어디서 쓰나요? (Slack·Telegram 으로 일을 받는 채널을 고름)"))
    usage = _choose([("personal", t("개인")), ("team", t("회사·팀"))], "personal")
    if usage == "personal":
        channel = _choose([("telegram", t("Telegram 개인 봇")), ("slack-app", t("Slack 개인 앱 (내 Slack 앱·토큰)"))], "telegram")
    elif usage == "team":
        channel = _choose([("slack-relay", t("Slack 공용 relay (회사가 운영하는 서버)")),
                           ("slack-app", t("Slack 개인 앱 (내 Slack 앱·토큰)")), ("telegram", t("Telegram 개인 봇"))],
                          "slack-relay")
    else:
        return []
    if channel == "telegram":
        return [t("텔레그램 승인: 봇 토큰을 키체인 stoner.telegram 에 저장 → stoner install-listen --channel telegram (docs/channels.md)")]
    if channel == "slack-app":
        slack_cli.setup("app", None)
        return []
    if channel == "slack-relay":
        while url := input(t("relay 주소 (https://…, Enter 면 /stoner-link 응답의 --server 를 씀): ")).strip():
            try:
                slack_cli.set_relay(url)
                break
            except SystemExit as e:  # 주소가 틀려도 setup 을 끝내지 않고 다시 물음
                print(e)
        return [link_note]
    return []


def _choose_launcher(tools: list[str], default: str) -> str | None:
    """번호로 고름. Enter 는 default, n 은 건너뜀(None). 터미널이 아니면 묻지 않고 None (install._ask 와 같은 기본값)."""
    if not sys.stdin.isatty():
        return None
    while True:
        answer = input(t("번호 선택 (Enter = {tool}, n = 건너뜀, 나중에 stoner config set dispatcher_command 로 바꿈): ",
                         tool=default)).strip().lower()
        if not answer:
            return default
        if answer in ("n", "no"):
            return None
        if answer.isdigit() and 1 <= int(answer) <= len(tools):
            return tools[int(answer) - 1]


def setup_ingress(dry_run: bool, interactive: bool) -> list[str]:
    """dispatcher_command 가 비었으면 설치된 도구 목록에서 고르게 해 preset:<도구> 로 저장 (기본은 지금 환경에서 감지한 도구,
    터미널이 아니면 묻지 않고 감지값 저장).
    채널이 연결돼 있고 listen 상시 실행이 없으면 안내만 함. 다음 단계 안내 줄을 반환."""
    from stoner import ingress
    notes = []
    conn = store.connect()
    try:
        if not store.get_setting(conn, "dispatcher_command", ""):
            detected = ingress.detect_launcher()
            tools = ingress.installed_launchers()
            if detected and detected not in tools:
                tools.insert(0, detected)
            if not tools:
                notes.append(t("dispatcher 를 띄울 터미널 도구를 못 찾음 → 직접 설정: stoner config set dispatcher_command "
                               "'<명령>' (docs/spec/ingress-v1.md)"))
            else:
                default = detected or tools[0]
                print(t("Slack·Telegram 으로 받은 일은 stoner listen 이 dispatcher 세션을 띄워 나눠 줌. 띄울 도구 (설치된 것):"))
                for i, name in enumerate(tools, 1):
                    print(f"  {i}) {name}" + (f" {t('(감지)')}" if name == detected else ""))
                # 터미널이 아니면 묻지 않고 감지값
                tool = None if dry_run else _choose_launcher(tools, default) if interactive else detected
                if tool:
                    with conn:  # preset 은 코드에 든 틀을 가리킴 → 틀이 고쳐지면 바로 반영, 승인 불필요
                        store.set_setting(conn, "dispatcher_command", f"preset:{tool}")
                    print(t("dispatcher_command 저장: preset:{tool}", tool=tool))
                    print(f"  {ingress.DISPATCHER_TEMPLATES[tool]}")
                    if tool == "cmux":
                        print(t("  (실제 실행은 기존 stoner-dispatcher workspace 가 있으면 그 안에 탭을 더함)"))
        channels = linked_channels(conn)
    finally:
        conn.close()
    # listen 상시 실행은 묻지 않음: Slack 은 channel link 가 등록, 그 밖의 채널은 안내만
    if channels and sys.platform == "darwin" and not install.listen_plist_path().exists():
        channel = channels[0]  # listen 은 DB 하나에 하나만 (ingress v1)
        notes.append(t("{channel} 채널 메시지 받기 상시 실행: stoner install-listen --channel {channel}", channel=channel))
    return notes


_SETUP_ROCK = """\
⠀⠀⠀⠀⠀⠀⣀⣤⣶⣶⣾⣿⣿⣿⣿⣷⣶⣶⣤⣀
⠀⠀⠀⣠⣶⣿⣿⡿⡟⢟⠻⡛⢟⠻⣿⣿⣿⣿⣿⣿⣿⣿⣦⣀
⠀⢀⣾⣿⡿⢏⢢⣵⣼⣶⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣦⡀
⢠⣿⣿⣿⣮⣾⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣷⡀
⣼⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣇
⣿⣿⣿⣿⣿⣿⣿⠁⠀⢙⣿⣿⣿⣿⣿⠁⠀⠙⣿⣿⣿⣿⣿⣿⣿⣿
⢻⣿⣿⣿⣿⣿⣿⣦⣤⣾⣿⣿⣿⣿⣿⣦⣤⣾⣿⣿⣿⣿⣿⣿⣿⡿
⠀⢻⣿⣿⣿⣿⣿⣿⣿⣧⡈⠙⠛⠉⣠⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⠃
⠀⠀⠻⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡿⠋
⠀⠀⠀⠘⠻⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⡿⠋
⠀⠀⠀⠀⠀⠈⠙⠛⠿⠿⣿⣿⣿⣿⣿⣿⠿⠿⠛⠋⠁""".splitlines()
_SETUP_NAME = """\
⠀⣿⣿⣿⣿⠀⠀⣿⣿⣿⣿⣿⠀⠀⠀⣿⣿⣿⠀⠀⠀⣿⠀⠀⠀⣿⠀⠀⣿⣿⣿⣿⣿⠀⠀⣿⣿⣿⣿
⣿⠀⠀⠀⠀⠀⠀⠀⠀⣿⠀⠀⠀⠀⣿⠀⠀⠀⣿⠀⠀⣿⣿⠀⠀⣿⠀⠀⣿⠀⠀⠀⠀⠀⠀⣿⠀⠀⠀⣿
⠀⣿⣿⣿⠀⠀⠀⠀⠀⣿⠀⠀⠀⠀⣿⠀⠀⠀⣿⠀⠀⣿⠀⣿⠀⣿⠀⠀⣿⣿⣿⣿⠀⠀⠀⣿⣿⣿⣿
⠀⠀⠀⠀⣿⠀⠀⠀⠀⣿⠀⠀⠀⠀⣿⠀⠀⠀⣿⠀⠀⣿⠀⠀⣿⣿⠀⠀⣿⠀⠀⠀⠀⠀⠀⣿⠀⠀⣿
⣿⣿⣿⣿⠀⠀⠀⠀⠀⣿⠀⠀⠀⠀⠀⣿⣿⣿⠀⠀⠀⣿⠀⠀⠀⣿⠀⠀⣿⣿⣿⣿⣿⠀⠀⣿⠀⠀⠀⣿""".splitlines()
_SETUP_SMALL_ROCK = """\
⠀⠀⠀⣠⣤⣶⣾⣿⣿⣿⣿⣷⣶⣤⣀
⠀⣰⣾⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣷⣄
⣸⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣆
⣿⣿⣿⣿⣟⠉⢙⣿⣿⣿⡋⠉⣻⣿⣿⣿⣿⣿
⠹⣿⣿⣿⣿⣿⣿⣟⠛⠿⠛⣻⣿⣿⣿⣿⣿⣿⡟
⠀⠙⢿⣿⣿⣿⣿⣿⣶⣿⣿⣿⣿⣿⣿⣿⠟
⠀⠀⠀⠙⠻⠿⢿⣿⣿⣿⣿⡿⠿⠟⠋⠁""".splitlines()


def _setup_banner(title: str) -> None:
    columns = shutil.get_terminal_size().columns if sys.stdout.isatty() else 0
    rock_width = max(map(len, _SETUP_ROCK))
    name_width = max(map(len, _SETUP_NAME))
    if columns < max(map(len, _SETUP_SMALL_ROCK)):
        print(f"[Stoner] {title}")
        return

    print()
    if columns >= rock_width + 4 + name_width:
        for n, line in enumerate(_SETUP_ROCK):
            print(line.ljust(rock_width + 4, "⠀") + _SETUP_NAME[n - 3] if 3 <= n < 8 else line)
    elif columns >= name_width:
        indent = " " * ((name_width - rock_width) // 2)
        print("\n".join(indent + line for line in _SETUP_ROCK))
        print()
        print("\n".join(_SETUP_NAME))
    elif columns >= rock_width:
        print("\n".join(_SETUP_ROCK))
        print("[Stoner]")
    else:
        print("\n".join(_SETUP_SMALL_ROCK))
        print("[Stoner]")
    print(f"\n{title}")


def _compact_doctor(results: list[Check], integrations: _Integrations) -> int:
    targets = {target.parent.parent.name.removeprefix("."): target for target in install.SKILL_TARGETS}
    for agent, label in (("claude", "Claude Code"), ("codex", "Codex")):
        if not _which(agent):
            continue
        target = targets.get(agent)
        skill = "✓" if target in integrations.skills else "✗"
        if skill == "✗" and target is not None and install.skill_needs_relink(target):
            skill = t("다시 연결")
        print(t("{agent}: 훅 {hooks} · MCP {mcp} · 스킬 {skill}", agent=label,
                hooks="✓" if agent in integrations.hooks else "✗", mcp="✓" if agent in integrations.mcp else "✗", skill=skill))
    for check in results:
        if not check.ok and check.compact_label:
            print(f"{check.compact_label}: {check.detail}")
    missing = [check.name for check in results if check.required and not check.ok]
    if missing:
        print(t("필수 항목 {n}개 없음 → 위 항목부터 설치 필요", n=len(missing)))
        for name in missing:
            print(f"  ✗ {name}")
    else:
        print(f"✓ {t('필수 항목 모두 있음')}")
    if _which("codex") and codex_sandbox.rule_warnings():
        print(f"  ! {t('Codex 권한 규칙 확인 필요 → stoner doctor')}")
    return len(missing)


def _preset_preview(preset: str) -> None:
    """setup --preset 미리보기: 등록할 hook·서비스, 물어볼 것, 선택 패키지, 꺼 둘 확장 (docs/design/l1.md)."""
    from stoner import features
    print(f"\n[{t('프리셋 {preset} 미리보기', preset=preset)}]")
    print("  " + t("켜는 코어: {core}", core=", ".join(features.CORE)))
    for agent, (path, events, _async) in hooks_install.TARGETS.items():
        if path.parent.exists():
            print("  " + t("hooks: {agent} {path} → {events}", agent=agent, path=path, events=", ".join(events)))
        else:
            print("  " + t("hooks: {agent} 없음 → 건너뜀", agent=agent))
    print("  " + t("services: stoner listen (telegram) — 설치는 stoner install-listen --channel telegram"))
    off = [] if preset == "full" else list(features.FEATURES)
    if preset == "minimal":
        print("  " + t("services: 등록 안 함 — 주기 sync · 정기 report · 미리알림 연동 · watchdog"))
    print("  " + t("prompts: Claude 일상 도구 자동 승인 · cmux 권한 · Codex hook 등록 · Codex sandbox (설치된 것만, 대화형일 때만)"))
    deps = [d for n in off for d in features.FEATURES[n].optional_deps]
    if deps:
        print("  " + t("optional packages: 설치 안 함 — {deps}", deps=", ".join(deps)))
    if off:
        print("  " + t("꺼 두는 확장: {names} (켜기: stoner feature enable <이름>)", names=", ".join(off)))


def setup(root: str | None, schedule: bool, dry_run: bool, *, apply_codex_sandbox: bool = False,
          offer_codex_sandbox: bool = True, default_codex_tools: bool = True, default_claude_routine: bool = True,
          verbose: bool = False, preset: str | None = None, relay: str | None = None) -> None:
    """~/.stoner 구조 맞추기 → 작업 폴더 저장 → hook·MCP·스킬·스캐너 등록 → (선택) 주기 sync → 점검. 여러 번 실행해도 같은 결과.
    preset(minimal|full)을 주면 그 프리셋을 기록하고(기존 설정이 바뀌면 먼저 스냅샷) 단계 진행을 남김 — 중간에 끊기면
    다음 실행이 멈춘 단계를 알리고 이어서 끝냄. preset 이 없으면 프리셋 설정을 건드리지 않음 (기존 설치 동작 그대로)."""
    from stoner import features, lifecycle
    if relay is not None:  # 틀린 주소면 아무것도 바꾸기 전에 멈춤
        from stoner.channels.slack import cli as slack_cli
        slack_cli.check_base(relay)

    def step(name: str) -> None:
        if preset and not dry_run:
            features.set_progress(name)

    _setup_banner(t("설정 미리보기" if dry_run else "설정"))
    print()

    lifecycle.ensure_layout(dry_run)  # 예전 데이터 이전·명령 링크가 먼저 있어야 hook 이 새 경로를 씀
    if not dry_run and (n := store.secure_data_dir()):
        print(t("데이터 폴더 권한을 사용자 전용으로 좁힘 ({n}개): {path}", n=n, path=store.db_path().parent))
    conn = store.connect()
    saved = store.get_setting(conn, "root", "")
    if preset:
        existing = features.has_user_settings(conn)
        unfinished = store.get_setting(conn, features.PROGRESS_KEY, "")
        preset_change = features.would_change(conn, preset)
        if existing and preset_change and not dry_run:
            # 기존 설치의 설정을 일부러 바꾸기 전, setup 이 아무것도 쓰기 전에 되돌릴 사본 (작업 폴더·진행 표시도 원래 값)
            snap = features.snapshot(conn)
    conn.close()
    if preset and existing and preset_change and not dry_run:
        print(t("기존 설정을 바꾸기 전 스냅샷: {path}", path=snap))
    if preset and unfinished:
        print(t("지난 setup 이 끝나지 않음 (unfinished: {step}) → 이어서 진행", step=unfinished))
    if root:
        path = Path(root).expanduser().resolve()
        if not path.is_dir():
            raise SystemExit(t("작업 폴더 {root} 없음", root=path))
    elif saved or os.environ.get("STONER_ROOT"):  # 이미 정한 작업 폴더는 그대로 (다시 실행해도 같은 결과)
        path = Path(store.work_root())
    else:
        path = _choose_root(dry_run)
    codex_installed = bool(_which("codex"))
    sandbox_roots = None
    env_root = os.environ.get("STONER_ROOT")
    if codex_installed and (not dry_run or verbose):
        try:
            sandbox_roots = codex_sandbox.required_roots(Path(store.work_root()) if env_root else path)
        except codex_sandbox.UnsafeRoot as exc:
            print(str(exc))
            if env_root:
                print(t("STONER_ROOT 를 별도 작업 폴더로 바꾸고 다시 실행"))
            elif not dry_run and sys.stdin.isatty():
                replacement = input(t("Codex sandbox 에 사용할 별도 작업 폴더 입력 (Enter 로 건너뜀): ")).strip()
                if replacement:
                    candidate = Path(replacement).expanduser()
                    try:
                        sandbox_roots = codex_sandbox.required_roots(candidate)
                        path = candidate.resolve()
                    except codex_sandbox.UnsafeRoot as retry_error:
                        print(str(retry_error))
    if not dry_run and str(path) != saved and not env_root:
        conn = store.connect()
        with conn:
            store.set_setting(conn, "root", str(path))
        conn.close()
    print(t("작업 폴더: {root}", root=path))
    if preset and dry_run:
        _preset_preview(preset)
    elif preset:
        step("preset")
        conn = store.connect()
        try:
            features.apply_preset(conn, preset)
        finally:
            conn.close()
        print(t("프리셋: {preset} (기존 예약·연동은 그대로 둠)" if existing else "프리셋: {preset}", preset=preset))
    if dry_run and not verbose:
        doctor(root=str(path), compact=True)
        if schedule and sys.platform == "darwin":
            print(t("주기 sync 등록 예정 (launchd)"))
        print()
        print(t("전체 미리보기: stoner setup --dry-run --verbose"))
        return
    if _repo_count(path) == 0:
        print("  ! " + t("{root} 아래 3단계 안에 git 레포가 없음 → 레포들이 모여 있는 폴더를 입력", root=path))
    warning = source_warning()
    if warning:
        print("  ! " + warning)
    print(f"\n[{t('연동 설정')}]")
    # Rust 바이너리를 먼저 빌드: MCP 등록 명령이 stoner-mcp 유무로 달라짐
    from stoner import scanner
    step("scanner")
    scanner.install(ask_rust=True, dry_run=dry_run)
    step("hooks")
    hooks_install.install(dry_run, confirm_codex=True, default_claude_routine=default_claude_routine)
    hooks_install.install_cmux_permissions(dry_run, install._ask)
    step("mcp")
    install.install_mcp(dry_run, codex_approve=False, confirm_codex=True, default_codex_tools=default_codex_tools)
    step("skill")
    install.install_skill(dry_run, confirm_codex=True)
    if sandbox_roots is not None and offer_codex_sandbox:
        codex_sandbox.offer(sandbox_roots, dry_run=dry_run,
                            approve=True if apply_codex_sandbox else None)
    minimal = preset == "minimal"
    if not schedule and not minimal and sys.platform == "darwin" and not install.PLIST.exists() and not dry_run:
        schedule = install._ask(t("10분마다 stoner sync 를 등록할까? (PR 머지·Jira 상태 변경이 자동 반영됨, 나중에 stoner uninstall 로 해제)"))
    if schedule:
        install.install_schedule(600, dry_run)
    step("ingress")
    channel_notes = setup_channel(dry_run, sys.stdin.isatty(), relay)
    ingress_notes = channel_notes + setup_ingress(dry_run, sys.stdin.isatty())
    print(f"\n[{t('환경 점검')}]")
    step("doctor")
    doctor(root=str(path))
    if preset and not dry_run:
        features.set_progress(None)
    print()
    print(f"[{t('다음 단계')}]")
    if dry_run:
        print("  - " + t("연동을 설정하려면 같은 명령에서 --dry-run 을 빼고 실행"))
    else:
        print("  - " + t("이미 떠 있는 에이전트 세션은 다시 시작해야 hook·MCP 가 붙음"))
    if minimal:
        print("  - " + t("텔레그램 승인: 봇 토큰을 키체인 stoner.telegram 에 저장 → stoner install-listen --channel telegram (docs/channels.md)"))
        print("  - " + t("확장 보기·켜기: stoner feature"))
    else:
        print("  - " + t("처음이면 stoner tutorial — 에이전트와 함께 sync·top·report·clean 을 따라 해 봄"))
    if codex_installed and not _codex_hooks_enabled():
        print("  - " + t("Codex 를 쓰면 ~/.codex/config.toml 의 [features] 에 hooks = true 추가 후 Codex 에서 stoner hook 신뢰 필요"))
    conn = store.connect()
    jira_url = os.environ.get("STONER_JIRA_URL") or store.get_setting(conn, "jira_url", "")
    slack_memos = store.get_setting(conn, "slack_memos", "off")
    conn.close()
    if not jira_url and not minimal:
        print("  - " + t("Jira 주소 설정: stoner config set jira_url https://<site>.atlassian.net/browse/"))
    if not minimal and slack_memos == "off":
        print("  - " + t("Slack 공개 채널 요약·링크를 다른 로컬 에이전트와 공유(선택, off 시 기존 메모·미리알림 유지) → stoner config set slack_memos on · macOS 미리알림 안내 → stoner config get slack_memos"))
    for note in ingress_notes:
        print("  - " + note)
    print("  - " + t("선택 항목은 필요할 때 설치 후 stoner doctor 로 다시 확인"))
