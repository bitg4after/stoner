"""위험 작업 권한 확인을 dispatcher 에 넘길 때 붙이는 '가린 전문 + 구조화 요약'.

채널(텔레그램) 글은 지금처럼 내용을 가리고, dispatcher 전용 알림(remote.forward_text)에만 붙임: dispatcher 가 명령을 보고
사용자에게 무엇을 허용하려는 것인지 판단·추천해 줄 수 있게. 승인은 여전히 사용자만 (승인 전용 대화 /run 코드 또는 탭).
- 비밀값은 runask.mask(명령 속 비밀번호·토큰 옵션 + 흔한 비밀값 모양 + 채널 토큰·주소 속 계정)로 가린 뒤에만 보냄
- 가림 뒤에도 비밀값 모양이 남거나(가림 실패) 숨은 문자가 있는 줄은 원문 대신 '생략' 표시만 (요약은 그대로)
- 구조화 요약은 명령 글자만 보고 규칙으로 만듦 (에이전트 설명은 믿지 않음)
설정 remote_dispatcher_danger_detail=off 면 붙이지 않음 (기본 켬)."""
import re

from stoner import i18n, store

_EN = {
    "🔎 dispatcher 전용 — 비밀값을 가린 전문과 요약 (채널에는 안 보냄). 판단·추천만, 승인은 사용자만":
        "🔎 Dispatcher only — full text with secrets masked, plus a summary (not sent to the channel). "
        "Judge and recommend only; only the user approves",
    "종류: {kinds}": "Kind: {kinds}",
    "대상: {targets}": "Target: {targets}",
    "force: {force}": "Force: {force}",
    "작업 폴더: {cwd}": "Working folder: {cwd}",
    "예": "yes", "아니오": "no", "(모름)": "(unknown)",
    "원격 {remote}": "remote {remote}", "브랜치 {refs}": "branch {refs}", "저장소 {repo}": "repo {repo}",
    "PR {pr}": "PR {pr}", "gh {group} {action}": "gh {group} {action}", "git {sub}": "git {sub}",
    "전문 (비밀값 가림):": "Full text (secrets masked):",
    "[이 줄 생략 — 비밀값 가림을 확인할 수 없음]": "[line omitted — could not confirm secrets were masked]",
    "[이 줄 생략 — 숨은 문자]": "[line omitted — hidden characters]",
    "… (뒤 {n}자 생략)": "… ({n} more chars omitted)",
}
t = i18n.translator(_EN)

SETTING = "remote_dispatcher_danger_detail"
TEXT_MAX = 4000
_FLAG_FORCE = re.compile(r"^(?:--force(?:-with-lease(?:=\S*)?|-if-includes)?|--hard|--no-verify|-[a-zA-Z]*f[a-zA-Z]*)$")
_GIT_OPTS_WITH_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
_GH_OPTS_WITH_ARG = {"-R", "--repo"}
_PLUS_REF = re.compile(r"^\+\S")


def enabled(conn) -> bool:
    return store.get_setting(conn, SETTING, "on").strip().lower() not in ("off", "0", "false", "no")


def masked_lines(text: str) -> list[str]:
    """줄마다 비밀값을 가림. 가린 뒤에도 비밀값 모양이 남거나 숨은 문자가 있는 줄은 생략 표시로 바꿈."""
    from stoner import runask, userrun
    out = []
    for line in text.splitlines():
        if userrun.hidden_char(line, allow="\t") is not None:
            out.append(t("[이 줄 생략 — 숨은 문자]"))
            continue
        shown = runask.mask(line)
        if runask.has_secret(shown):  # 한 번 더 가리면 또 바뀜 → 가림이 다 안 됨
            out.append(t("[이 줄 생략 — 비밀값 가림을 확인할 수 없음]"))
            continue
        out.append(shown)
    return out


def _words(command: str) -> list[list[str]]:
    from stoner import runsummary
    return runsummary._segments(runsummary._executed(command))


def facts(command: str) -> dict:
    """명령 글자로 본 대상: targets(사람이 읽을 조각), force, cwd(cd·git -C 로 옮긴 폴더)."""
    targets: list[str] = []
    force = False
    cwd = None
    for words in _words(command):
        words = [w for w in words if w != "sudo"]
        if not words:
            continue
        base = words[0].rsplit("/", 1)[-1]
        if base == "cd" and len(words) > 1:
            cwd = words[1]
        elif base == "git":
            rest = words[1:]
            while rest and rest[0].startswith("-"):
                if rest[0] in _GIT_OPTS_WITH_ARG and len(rest) > 1:
                    if rest[0] == "-C":
                        cwd = rest[1]
                    rest = rest[2:]
                else:
                    rest = rest[1:]
            if not rest:
                continue
            sub, args = rest[0], rest[1:]
            flags = [a for a in args if a.startswith("-")]
            pos = [a for a in args if not a.startswith("-")]
            if any(_FLAG_FORCE.match(f) for f in flags) or (sub == "push" and any(_PLUS_REF.match(p) for p in pos)):
                force = True
            if sub == "push":
                bits = [t("git {sub}", sub=sub)]
                if pos:
                    bits.append(t("원격 {remote}", remote=pos[0]))
                if len(pos) > 1:
                    bits.append(t("브랜치 {refs}", refs=" ".join(pos[1:])))
                targets.append(" · ".join(bits))
            elif sub in ("merge", "rebase", "reset", "branch", "clean", "checkout", "restore", "stash"):
                targets.append(" ".join([t("git {sub}", sub=sub), *pos[:3]]).strip())
        elif base == "gh":
            rest, repo = words[1:], None
            while rest and rest[0].startswith("-"):
                if rest[0] in _GH_OPTS_WITH_ARG and len(rest) > 1:
                    repo, rest = rest[1], rest[2:]
                else:
                    rest = rest[1:]
            if len(rest) < 2:
                continue
            group, action, args = rest[0], rest[1], rest[2:]
            i = 0
            pos = []
            while i < len(args):
                a = args[i]
                if a in _GH_OPTS_WITH_ARG and i + 1 < len(args):
                    repo, i = args[i + 1], i + 2
                    continue
                if a.startswith("--repo="):
                    repo = a.split("=", 1)[1]
                elif not a.startswith("-"):
                    pos.append(a)
                i += 1
            bits = [t("gh {group} {action}", group=group, action=action)]
            if group == "pr" and pos:
                bits.append(t("PR {pr}", pr=pos[0]))
            if repo:
                bits.append(t("저장소 {repo}", repo=repo))
            if "--admin" in args:  # 보호 규칙을 건너뛰는 merge
                force = True
            targets.append(" · ".join(bits))
    return {"targets": targets, "force": force, "cwd": cwd}


def lines(row: dict, kinds: list[str], cwd: str | None) -> list[str]:
    """dispatcher 알림에 붙일 줄. 비밀값이 든 값은 모두 가린 뒤에만."""
    from stoner import runask
    command = row.get("command") or ""
    text = command or row.get("full_summary") or row.get("summary") or ""
    info = facts(command) if command else {"targets": [], "force": False, "cwd": None}
    where = info["cwd"] or cwd
    out = ["", t("🔎 dispatcher 전용 — 비밀값을 가린 전문과 요약 (채널에는 안 보냄). 판단·추천만, 승인은 사용자만"),
           t("종류: {kinds}", kinds=", ".join(kinds) or t("(모름)"))]
    if info["targets"]:
        out.append(t("대상: {targets}", targets=" / ".join(" ".join(masked_lines(x)) for x in info["targets"])))
    out.append(t("force: {force}", force=t("예") if info["force"] else t("아니오")))
    if where:
        out.append(t("작업 폴더: {cwd}", cwd=" ".join(masked_lines(where)) or t("(모름)")))
    body = text.strip()
    cut = len(body) - TEXT_MAX if len(body) > TEXT_MAX else 0
    shown_lines = masked_lines(body[:TEXT_MAX] if cut else body)
    out += [t("전문 (비밀값 가림):"), "```", *shown_lines, "```"]
    if cut:
        out.append(t("… (뒤 {n}자 생략)", n=cut))
    if runask.has_secret("\n".join(out)):  # 마지막 확인: 가림이 빠진 곳이 있으면 전문·요약을 통째로 빼고 종류만
        return ["", t("종류: {kinds}", kinds=", ".join(kinds) or t("(모름)"))]
    return out
