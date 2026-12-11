"""문서 탭: 설치된 소스(git checkout·Homebrew share)의 README·docs 를 언어 설정에 맞춰 읽음."""
from pathlib import Path

from stoner import distribution, i18n

# (확장자 뺀 경로, 제목). 이 목록 밖의 파일은 읽지 않음
DOCS = (
    ("README", "README"),
    ("docs/tour", "둘러보기"),
    ("docs/install", "설치"),
    ("docs/channels", "채널"),
    ("docs/security", "보안"),
    ("docs/architecture", "구조"),
    ("docs/agentnet", "AgentNet"),
    ("docs/agentnet-architecture", "AgentNet 구조"),
    ("CHANGELOG", "변경 기록"),
)
t = i18n.translator({"둘러보기": "Tour", "설치": "Install", "채널": "Channels", "보안": "Security", "구조": "Architecture",
                     "AgentNet 구조": "AgentNet architecture", "변경 기록": "Changelog", "(머리말)": "(intro)"})


def path(base: str) -> Path | None:
    """지금 언어의 문서 파일. 한국어 판이 없으면 영어 판. 둘 다 없으면 None."""
    root = distribution.source_tree()
    for name in ((f"{base}.ko.md",) if i18n.lang() == "ko" else ()) + (f"{base}.md",):
        if (root / name).is_file():
            return root / name
    return None


def available() -> list[tuple[str, str, Path]]:
    return [(base, t(title), found) for base, title in DOCS if (found := path(base))]


def read(base: str) -> str | None:
    if base not in dict(DOCS) or not (found := path(base)):
        return None
    return found.read_text(errors="replace")


def sections(text: str) -> list[tuple[str, str]]:
    """'## ' 머리글마다 (머리글, 본문). 첫 머리글 앞은 (머리말)."""
    parts, heading, lines = [], t("(머리말)"), []
    fence = False
    for line in text.splitlines():
        if line.startswith("```"):
            fence = not fence
        if not fence and line.startswith("## "):
            parts.append((heading, "\n".join(lines).strip()))
            heading, lines = line[3:].strip(), []
        else:
            lines.append(line)
    parts.append((heading, "\n".join(lines).strip()))
    return [(h, body) for h, body in parts if body]
