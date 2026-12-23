"""문서 탭: 설치된 소스(git checkout·Homebrew share)의 README·docs 를 언어 설정에 맞춰 읽음.
웹은 markdown 을 여기서 HTML 로 바꿔 보여 줌 (stoner 는 의존성이 없어서 표준 라이브러리로 필요한 문법만: 머리글·문단·목록·
인용·표·코드·링크·강조). 모든 글은 escape 하고, 링크는 http(s)·문서 안 링크·같은 문서의 머리글만 살림."""
import base64
import hashlib
import html
import os
import posixpath
import re
import time
import unicodedata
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
                     "Enter 로 브라우저에서 그림 보기": "Enter to view the diagram in the browser",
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
    """표 한 줄의 칸들. 글자로 쓴 \\| 는 칸을 나누지 않음."""
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", re.sub(r"^\||(?<!\\)\|$", "", line.strip()))]


def _is_rule(line: str) -> bool:
    """표 머리글 아래 구분선인지. 정규식은 공백이 긴 줄에서 길이의 세제곱으로 느려져 글자만 봄."""
    return "-" in line and not line.strip(" \t:|-")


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
        elif line.strip().startswith("|") and i + 1 < len(lines) and _is_rule(lines[i + 1]):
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


# --- markdown → 터미널 줄 (top 문서 탭) ----------------------------------------------------------------------------
# 줄 하나 = (조각들, mermaid 원문, 조각 사이 구분). 조각은 (글자, 역할) 이고 역할 색은 top 팔레트가 정함.
# 제목은 brand·accent (굵게), 강조는 strong, 인라인 코드는 code, 코드 블록은 muted. 표는 열을 표시 폭에 맞춰 맞춤

def _cw(c: str) -> int:
    return 2 if unicodedata.east_asian_width(c) in "WF" else 1


def _width(text: str) -> int:
    return sum(map(_cw, text))


def _spans(text: str) -> list[tuple[str, str]]:
    """인라인 문법 → 조각. `코드`, **굵게**, [글](주소)·![그림](주소) 는 글만."""
    out = []
    for part in re.split(r"(`[^`]+`|\*\*.+?\*\*)", text):
        if part.startswith("`") and part.endswith("`") and len(part) > 1:
            out.append((part[1:-1], "code"))
        elif part.startswith("**") and part.endswith("**") and len(part) > 4:
            out.append((part[2:-2], "strong"))
        elif part:
            out.append((re.sub(r"!?\[([^\]]+)\]\([^)]*\)", r"\1", part), ""))
    return [s for s in out if s[0]]


def _plain(text: str) -> str:
    return "".join(s for s, _ in _spans(text))


def _wrap(spans: list[tuple[str, str]], cols: int, hang: str) -> list[list[tuple[str, str]]]:
    """조각들을 cols 칸 폭으로 접음 (되도록 공백에서). 이어지는 줄은 hang 만큼 들여씀. 너무 좁으면 접지 않음."""
    chars = [(c, role) for text, role in spans for c in text]
    if cols - _width(hang) < 8 or sum(_cw(c) for c, _ in chars) <= cols:
        return [spans]
    rows, cur, used = [], [], 0
    for c, role in chars:
        if used + _cw(c) > cols:
            cut = max((i for i, (ch, _) in enumerate(cur) if ch == " "), default=-1)
            if c != " " and cut > len(hang) and used - sum(_cw(ch) for ch, _ in cur[:cut + 1]) + _cw(c) + _width(hang) <= cols:
                head, rest = cur[:cut], cur[cut + 1:]
            else:
                head, rest = cur, []
            rows.append(head)
            cur = [(h, "") for h in hang] + rest
            used = sum(_cw(ch) for ch, _ in cur)
            if c == " ":
                continue
        cur.append((c, role))
        used += _cw(c)
    rows.append(cur)
    result = []
    for row in rows:  # 같은 역할이 이어지는 글자를 한 조각으로
        merged = []
        for c, role in row:
            if merged and merged[-1][1] == role:
                merged[-1] = (merged[-1][0] + c, role)
            else:
                merged.append((c, role))
        result.append(merged)
    return result


def terminal(text: str, cols: int = 0) -> list[tuple[list[tuple[str, str]], str | None, str]]:
    """문서를 top 상세 화면 줄로. cols 가 있으면 그 폭으로 접음 (표·코드는 접지 않고 화면이 자름)."""
    out = []
    lines = text.splitlines()

    def add(spans, hang="", mermaid=None):
        for row in (_wrap(spans, cols, hang) if cols else [spans]):
            out.append((row, mermaid, ""))

    def blank():
        if out and out[-1][0]:
            out.append(([], None, ""))

    para = []

    def flush():
        if para:
            add(_spans(" ".join(para)))
            para.clear()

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
            source = "\n".join(code) if lang == "mermaid" else None
            if source is not None:  # 줄 어디서든 Enter 로 브라우저에서 그림
                out.append(([("  mermaid", "badge"), ("  " + t("Enter 로 브라우저에서 그림 보기"), "muted")], source, ""))
            out += [([("  " + code_line, "muted")], source, "") for code_line in code]
        elif match := re.match(r"(#{1,6})\s+(.*)", line):
            flush()
            blank()
            add([(_plain(match.group(2).strip()), "brand" if len(match.group(1)) == 1 else "accent")])
        elif line.strip().startswith("|") and i + 1 < len(lines) and _is_rule(lines[i + 1]):
            flush()
            raw = [_cells(line)]
            i += 2
            while i < len(lines) and lines[i].strip().startswith("|"):
                raw.append(_cells(lines[i]))
                i += 1
            n = max(map(len, raw))
            raw = [row + [""] * (n - len(row)) for row in raw]
            rows = [[_plain(cell) for cell in row] for row in raw]
            widths = [max(_width(row[c]) for row in rows) for c in range(n)]
            while cols and 2 + sum(widths) + 3 * (n - 1) > cols and max(widths) > 8:  # 화면보다 넓으면 넓은 열부터 줄임
                widths[widths.index(max(widths))] -= 1
            if cols and 2 + sum(widths) + 3 * (n - 1) > cols:
                # 열이 많아 다 줄여도 넘침: 행마다 첫 칸을 제목으로 두고 '머리글: 값' 을 한 줄씩
                names = rows[0]
                if len(rows) == 1:
                    add([("  " + " · ".join(filter(None, names)), "strong")], "  ")
                for row in raw[1:]:
                    blank()
                    add([("  " + (names[0] + ": " if names[0] else ""), "muted"), (_plain(row[0]), "strong")], "    ")
                    for name, cell in zip(names[1:], row[1:]):
                        if cell:
                            add([("    " + (name + ": " if name else ""), "muted")] + _spans(cell), "      ")
                blank()
                continue

            def cells(row, role):  # 칸 안에서 접고, 가장 긴 칸만큼 줄을 씀
                parts = [["".join(x for x, _ in spans) for spans in _wrap([(cell, "")], w, "")] for cell, w in zip(row, widths)]
                for k in range(max(map(len, parts))):
                    texts = [p[k] if k < len(p) else "" for p in parts]
                    out.append(([("  " + texts[0] + " " * (widths[0] - _width(texts[0])), role)] +
                                [(x + " " * (w - _width(x)), role) for x, w in zip(texts[1:], widths[1:])], None, " │ "))
            cells(rows[0], "strong")
            out.append(([("  " + "─┼─".join("─" * w for w in widths), "muted")], None, ""))
            for row in rows[1:]:
                cells(row, "")
            continue
        elif match := re.match(r"(\s*)([-*+]|\d+[.)])\s+(.*)", line):
            flush()
            depth = len(match.group(1).replace("\t", "  ")) // 2
            mark = "•" if not match.group(2)[0].isdigit() else match.group(2)
            body = [match.group(3)]
            while i + 1 < len(lines) and lines[i + 1].startswith((" ", "\t")) and lines[i + 1].strip() and \
                    not re.match(r"\s*([-*+]|\d+[.)])\s+", lines[i + 1]):
                i += 1
                body.append(lines[i].strip())
            lead = "  " * depth + f"  {mark} "
            add([(lead, "muted")] + _spans(" ".join(body)), " " * _width(lead))
        elif line.startswith(">"):
            flush()
            quote = []
            while i < len(lines) and lines[i].startswith(">"):
                quote.append(lines[i][1:].strip())
                i += 1
            add([("  │ ", "muted")] + _spans(" ".join(quote)), "  │ ")
            continue
        elif re.fullmatch(r"\s*(-{3,}|\*{3,})\s*", line):
            flush()
            out.append(([("─" * min(cols or 40, 40), "muted")], None, ""))
        elif not line.strip():
            flush()
            blank()
        elif re.fullmatch(r"\s*<[^>]*>.*</?[a-zA-Z][^>]*>\s*|\s*<[^>]*>\s*", line):
            flush()  # HTML 만 있는 줄(README 로고 등)은 그리지 않음
        else:
            para.append(line.strip())
        i += 1
    flush()
    while out and not out[-1][0]:
        out.pop()
    return out


def mermaid_page(source: str) -> Path:
    """mermaid 원문을 그리는 HTML 파일 (stoner 에 들어 있는 mermaid.min.js 를 씀, 밖에서 받지 않음). 같은 원문은 같은 파일.
    쓰지 못하면 OSError. 이 폴더에서 일주일 넘게 안 연 파일은 지움."""
    from stoner import store
    folder = store.stoner_home() / "mermaid"
    folder.mkdir(parents=True, exist_ok=True)
    page = folder / f"{hashlib.sha256(source.encode()).hexdigest()[:16]}.html"
    script = (Path(__file__).with_name("top_web_assets") / "vendor/mermaid.min.js").as_uri()
    start = ("mermaid.initialize({startOnLoad:true,securityLevel:'strict',"
             "theme:matchMedia('(prefers-color-scheme: dark)').matches?'dark':'neutral'})")
    allowed = base64.b64encode(hashlib.sha256(start.encode()).digest()).decode()
    body = (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        # 이 컴퓨터의 파일(내장 스크립트)과 아래 시작 스크립트만. 밖으로 나가는 요청은 모두 막음
        f'<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src file: \'sha256-{allowed}\'; '
        'style-src \'unsafe-inline\'; img-src data:; base-uri \'none\'; form-action \'none\'"><title>mermaid</title>'
        "<style>body{font-family:-apple-system,sans-serif;margin:2rem}"
        "@media(prefers-color-scheme:dark){body{background:#1e1e2e;color:#cdd6f4}}</style>"
        f'<script src="{html.escape(script)}"></script></head><body>'
        f'<pre class="mermaid">{html.escape(source)}</pre>'
        f"<script>{start}</script></body></html>")
    draft = page.with_name(f"{page.stem}.{os.getpid()}.tmp")
    try:
        draft.write_text(body, encoding="utf-8")
        draft.replace(page)  # 쓰다가 실패해도 전에 만든 그림은 남게
    except OSError:
        draft.unlink(missing_ok=True)
        raise
    _drop_old_pages(folder, time.time() - PAGE_KEEP_SEC)
    return page


PAGE_KEEP_SEC = 7 * 86400


def _drop_old_pages(folder: Path, before: float) -> None:
    try:
        pages = list(folder.iterdir())
    except OSError:
        return  # 정리는 못 해도 그림은 이미 만들어짐
    for old in pages:
        try:
            if re.fullmatch(r"[0-9a-f]{16}(\.html|\.[0-9]+\.tmp)", old.name) and old.lstat().st_mtime < before:
                old.unlink()
        except OSError:
            continue
