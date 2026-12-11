"""문서 탭: 설치된 소스(git checkout·Homebrew share)의 README·docs 를 언어 설정에 맞춰 읽음.
웹은 markdown 을 여기서 HTML 로 바꿔 보여 줌 (stoner 는 의존성이 없어서 표준 라이브러리로 필요한 문법만: 머리글·문단·목록·
인용·표·코드·링크·강조). 모든 글은 escape 하고, 링크는 http(s)·문서 안 링크·같은 문서의 머리글만 살림."""
import html
import posixpath
import re
from pathlib import Path

from stoner import distribution, i18n

# 주제 (id, 이름, 문서들). 문서는 (확장자 뺀 경로, 제목) 또는 폴더 이름 + "/*" (그 폴더의 문서 전부, 제목은 첫 머리글).
# 이 목록에서 찾은 파일 밖은 읽지 않음
TOPICS = (
    ("start", "시작하기", (("README", "README"), ("docs/tour", "둘러보기"), ("docs/install", "설치"))),
    ("use", "쓰기", (("docs/channels", "채널"), "docs/guide/*", ("CHANGELOG", "변경 기록"))),
    ("design", "구조·보안", (("docs/architecture", "구조"), ("docs/security", "보안"))),
    ("agentnet", "AgentNet", (("docs/agentnet", "AgentNet"), ("docs/agentnet-architecture", "AgentNet 구조"))),
    ("spec", "명세", ("docs/spec/*",)),
)
t = i18n.translator({"둘러보기": "Tour", "설치": "Install", "채널": "Channels", "보안": "Security", "구조": "Architecture",
                     "AgentNet 구조": "AgentNet architecture", "변경 기록": "Changelog", "(머리말)": "(intro)",
                     "시작하기": "Getting started", "쓰기": "Using stoner", "구조·보안": "Design & security", "명세": "Specs"})


def path(base: str) -> Path | None:
    """지금 언어의 문서 파일. 한국어 판이 없으면 영어 판. 둘 다 없으면 None."""
    root = distribution.source_tree()
    for name in ((f"{base}.ko.md",) if i18n.lang() == "ko" else ()) + (f"{base}.md",):
        if (root / name).is_file():
            return root / name
    return None


def _first_heading(found: Path) -> str | None:
    try:
        with found.open(errors="replace") as f:
            return next((line[2:].strip() for line in f if line.startswith("# ")), None)
    except OSError:
        return None


def topics() -> list[tuple[str, str, list[tuple[str, str, Path]]]]:
    """(id, 이름, [(경로, 제목, 파일)]). 없는 파일·빈 주제는 뺌."""
    root = distribution.source_tree()
    result = []
    for gid, name, entries in TOPICS:
        docs = []
        for entry in entries:
            if isinstance(entry, str):  # 폴더 전부
                folder = entry.removesuffix("/*")
                stems = sorted({p.name.removesuffix(".md").removesuffix(".ko") for p in (root / folder).glob("*.md")})
                for stem in stems:
                    if found := path(f"{folder}/{stem}"):
                        docs.append((f"{folder}/{stem}", _first_heading(found) or stem, found))
            elif found := path(entry[0]):
                docs.append((entry[0], t(entry[1]), found))
        if docs:
            result.append((gid, t(name), docs))
    return result


def available() -> list[tuple[str, str, Path]]:
    return [doc for _, _, docs in topics() for doc in docs]


def read(base: str) -> str | None:
    found = next((found for b, _, found in available() if b == base), None)
    return found.read_text(errors="replace") if found else None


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


# --- markdown → HTML -------------------------------------------------------------------------------------------

def slug(text: str) -> str:
    return re.sub(r"[^\w가-힣-]", "", re.sub(r"\s+", "-", text.strip().lower()))


def _target(url: str, base: str) -> str:
    """링크 속성. 다른 문서는 data-doc, 같은 문서 머리글은 data-anchor, http(s) 는 새 창. 그 밖은 링크 안 만듦."""
    url = html.unescape(url).strip()
    if re.match(r"https?://", url):
        return f' href="{html.escape(url)}" target="_blank" rel="noopener noreferrer"'
    if url.startswith("#"):
        return f' href="#" data-anchor="{html.escape(slug(url[1:]))}"'
    file, _, anchor = url.partition("#")
    if file.endswith(".md") and ":" not in file and not file.startswith("/"):
        doc = posixpath.normpath(posixpath.join(posixpath.dirname(base), file)).removesuffix(".md").removesuffix(".ko")
        return f' href="#" data-doc="{html.escape(doc)}"' + (f' data-anchor="{html.escape(slug(anchor))}"' if anchor else "")
    return ""


def _inline(text: str, base: str) -> str:
    codes = []

    def keep(match):
        codes.append(f"<code>{html.escape(match.group(1))}</code>")
        return f"\x00{len(codes) - 1}\x00"

    text = html.escape(re.sub(r"`([^`]+)`", keep, text), quote=False)

    def link(match):
        attrs = _target(match.group(3), base)
        return f"<a{attrs}>{match.group(2)}</a>" if attrs else match.group(2)

    text = re.sub(r"(!?)\[([^\]]+)\]\(([^)\s]+)(?:\s+&quot;[^)]*)?\)", link, text)  # 그림도 링크로 (밖 그림을 불러오지 않음)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], text)


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def render(text: str, base: str) -> str:
    out, para, items = [], [], []
    tag = None
    lines = text.splitlines()

    def flush():
        nonlocal tag
        if para:
            out.append(f"<p>{_inline(' '.join(para), base)}</p>")
            para.clear()
        if items:
            out.append(f"<{tag}>" + "".join(f"<li>{_inline(item, base)}</li>" for item in items) + f"</{tag}>")
            items.clear()
            tag = None

    i = 0
    while i < len(lines):
        line = lines[i]
        if line.lstrip().startswith("```"):
            flush()
            lang = line.strip()[3:].strip().lower()
            code = []
            i += 1
            while i < len(lines) and not lines[i].lstrip().startswith("```"):
                code.append(lines[i])
                i += 1
            # mermaid 는 웹이 그림으로 바꿈 (실패하면 이 코드 블록 그대로)
            mark = ' data-mermaid=""' if lang == "mermaid" else ""
            out.append(f"<pre{mark}><code>{html.escape(chr(10).join(code))}</code></pre>")
        elif match := re.match(r"(#{1,6})\s+(.*)", line):
            flush()
            level, title = len(match.group(1)), match.group(2).strip()
            out.append(f'<h{level} id="{html.escape(slug(title))}">{_inline(title, base)}</h{level}>')
        elif line.strip().startswith("|") and i + 1 < len(lines) and re.fullmatch(r"\s*\|?[\s:|-]+\|?\s*", lines[i + 1]):
            flush()
            head = "".join(f"<th>{_inline(cell, base)}</th>" for cell in _cells(line))
            body = []
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                body.append("<tr>" + "".join(f"<td>{_inline(cell, base)}</td>" for cell in _cells(lines[i])) + "</tr>")
                i += 1
            out.append(f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>")
            continue
        elif match := re.match(r"\s*([-*+]|\d+[.)])\s+(.*)", line):
            kind = "ol" if match.group(1)[0].isdigit() else "ul"
            if para or (tag and tag != kind):
                flush()
            tag = kind
            items.append(match.group(2))
        elif line.startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].startswith(">"):
                quote.append(lines[i][1:].strip())
                i += 1
            out.append(f"<blockquote>{_inline(' '.join(quote), base)}</blockquote>")
            continue
        elif re.fullmatch(r"\s*(-{3,}|\*{3,})\s*", line):
            flush()
            out.append("<hr>")
        elif not line.strip() or re.fullmatch(r"\s*<[^>]*>.*</?[a-zA-Z][^>]*>\s*|\s*<[^>]*>\s*", line):
            flush()  # 빈 줄, 그리고 HTML 만 있는 줄(README 의 로고 <p><img …></p> 등)은 그리지 않음
        elif items and line.startswith((" ", "\t")):  # 목록 항목이 이어지는 줄
            items[-1] += " " + line.strip()
        else:
            if items:
                flush()
            para.append(line.strip())
        i += 1
    flush()
    return "\n".join(out)
