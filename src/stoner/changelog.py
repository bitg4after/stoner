"""stoner changelog: 설치된 소스의 CHANGELOG 를 언어 설정에 맞춰 보여 줌. 업그레이드 뒤 첫 실행에 바뀐 점을 한 번 알림."""
import re

from stoner import i18n, store, top_docs, updates

SEEN = "changelog_seen_version"  # 바뀐 점을 마지막으로 알린 버전
NOTICE_LINES = 30
_HEADING = re.compile(r"^## \[([^\]]+)\]")
t = i18n.translator({
    "CHANGELOG 를 찾지 못함": "CHANGELOG not found",
    "{version} 항목 없음 (있는 버전: {known})": "No entry for {version} (known: {known})",
    "{since} 이후 바뀐 점 없음": "No changes after {since}",
    "stoner 가 {old} → {new} 로 바뀜. 바뀐 점:": "stoner was updated {old} → {new}. What changed:",
    "… 전체: stoner changelog --since {old}": "… full list: stoner changelog --since {old}",
})


def _key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def releases() -> list[tuple[str, str]] | None:
    """[(버전, 머리글 줄부터의 본문)] 문서 순서 그대로 (Unreleased 포함). CHANGELOG 가 없으면 None."""
    text = top_docs.read("CHANGELOG")
    if text is None:
        return None
    found, version, lines = [], None, []
    for line in text.splitlines():
        if match := _HEADING.match(line):
            if version:
                found.append((version, "\n".join(lines).strip()))
            version, lines = match.group(1), [line]
        elif version:
            lines.append(line)
    if version:
        found.append((version, "\n".join(lines).strip()))
    return found


def show(version: str | None = None, since: str | None = None) -> tuple[bool, str]:
    """(찾았는지, 보여 줄 글). 둘 다 없으면 지금 설치된 버전 (모르면 가장 최근 발행)."""
    found = releases()
    if found is None:
        return False, t("CHANGELOG 를 찾지 못함")
    released = [(v, body) for v, body in found if _key(v)]
    if since:
        newer = [body for v, body in released if _key(v) > _key(since)]
        return bool(newer), "\n\n".join(newer) if newer else t("{since} 이후 바뀐 점 없음", since=since)
    wanted = version or updates.current_version() or (released[0][0] if released else "")
    for v, body in found:
        if v.lower() == wanted.lower().removeprefix("v") or v.lower() == wanted.lower():
            return True, body
    return False, t("{version} 항목 없음 (있는 버전: {known})", version=wanted, known=", ".join(v for v, _ in found[:8]))


def whats_new(conn) -> str | None:
    """설치된 버전이 마지막으로 알린 버전보다 새로우면 바뀐 점 (앞부분)을 돌려주고 알린 것으로 기록. 처음 설치면 기록만."""
    current = updates.current_version()
    if not current:
        return None
    seen = store.get_setting(conn, SEEN, "")
    if seen == current:
        return None
    with conn:
        store.set_setting(conn, SEEN, current)
    if not seen or _key(seen) >= _key(current):
        return None
    ok, text = show(since=seen)
    if not ok:
        return None
    lines = text.splitlines()
    head = [t("stoner 가 {old} → {new} 로 바뀜. 바뀐 점:", old=seen, new=current), ""] + lines[:NOTICE_LINES]
    if len(lines) > NOTICE_LINES:
        head.append(t("… 전체: stoner changelog --since {old}", old=seen))
    return "\n".join(head)
