"""stoner top 화면을 HTML 로 옮김 (README 스크린샷용). top 이 그리는 글자·색을 기록해 터미널처럼 그림.

    STONER_DB=<예시 DB> STONER_ROOT=<예시 폴더> uv run python scripts/tui_shot.py <out_dir> [팔레트]
장면마다 <out_dir>/<이름>.html 을 만듦. 브라우저로 열어 캡처하면 됨."""
import curses
import html
import sys
from pathlib import Path

from stoner import sync as _sync  # noqa: F401 — 이벤트 문구 번역 규칙 등록 (stoner CLI 는 이미 불러옴)
from stoner import top

curses.color_pair = lambda n: (n & 0xFF) << 8  # curses 를 켜지 않고 색 번호만 기록
top.apply_palette = lambda name: setattr(top, "_palette", name if name in top.PALETTES else "terminal")


class Rec:
    """글자마다 (문자, 속성) 을 기록하는 가짜 화면. 한글은 두 칸."""

    def __init__(self, rows: int, cols: int):
        self.rows, self.cols = rows, cols
        self.cursor = None
        self.erase()

    def erase(self):
        self.grid = [[(" ", 0)] * self.cols for _ in range(self.rows)]

    clear = erase

    def getmaxyx(self):
        return self.rows, self.cols

    def refresh(self):
        pass

    def bkgd(self, *a):
        pass

    def move(self, y, x):
        self.cursor = (y, x)

    def addstr(self, y, x, text, attr=0):
        for ch in text:
            w = top.width(ch)
            if x + w > self.cols:
                break
            self.grid[y][x] = (ch, attr)
            if w == 2:
                self.grid[y][x + 1] = ("", attr)
            x += w


def colors(name: str) -> dict:
    pal = top.PALETTES[name]
    hues = {h: pal[h] for h in top.HUES if h in pal}
    hues["muted"] = pal["muted"]
    surface = top.blend(pal["bg"], pal["text"], 0.10)
    pairs = {0: (pal["text"], None), 30: (pal["text"], pal["sel"]), 31: (pal["text"], None)}
    for hue, n in top.PALETTE.items():
        pairs[n] = (hues[hue], None)
        pairs[10 + n] = (pal.get("chip_fg", pal["bg"]), hues[hue])
    for i, hue in enumerate(top.SURFACE_HUES):
        pairs[40 + i] = ({"text": pal["text"], "muted": pal["muted"]}.get(hue, pal.get(hue, pal["text"])), surface)
    return {"bg": pal["bg"], "fg": pal["text"], "pairs": pairs}


def render(rec: Rec, name: str, title: str) -> str:
    c = colors(name)
    rows = []
    for y, line in enumerate(rec.grid):
        cells = []
        for x, (ch, attr) in enumerate(line):
            if ch == "":
                continue
            fg, bg = c["pairs"].get((attr >> 8) & 0xFF, (c["fg"], None))
            if attr & curses.A_REVERSE:
                fg, bg = (bg or c["bg"]), fg
            style = f"color:{fg};" + (f"background:{bg};" if bg else "")
            if attr & curses.A_BOLD:
                style += "font-weight:700;"
            if attr & curses.A_DIM:
                style += "opacity:.6;"
            if rec.cursor == (y, x):
                style += "box-shadow:inset 2px 0 0 " + c["fg"] + ";"
            wide = top.width(ch) == 2
            cells.append(f'<i class="{"w" if wide else "n"}" style="{style}">{html.escape(ch) if ch != " " else "&nbsp;"}</i>')
        rows.append('<div class="r">' + "".join(cells) + "</div>")
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Nanum+Gothic+Coding:wght@400;700&display=swap">
<style>
body {{ margin:0; padding:24px; background:#1f2329; display:inline-block; }}
.win {{ background:{c['bg']}; border-radius:12px; box-shadow:0 20px 60px rgb(0 0 0 / .45); overflow:hidden; }}
.bar {{ height:30px; display:flex; align-items:center; gap:8px; padding:0 14px; background:rgb(255 255 255 / .06); }}
.bar b {{ width:12px; height:12px; border-radius:50%; display:block; }}
.bar span {{ color:{c['fg']}; opacity:.6; font:12px -apple-system, sans-serif; margin-left:8px; }}
.term {{ padding:10px 14px 14px; font:15px/1.4 "Nanum Gothic Coding", monospace; color:{c['fg']}; }}
.r {{ height:21px; white-space:pre; }}  /* 한글이 영문의 정확히 두 배 폭인 코딩 글꼴 */
.r i {{ font-style:normal; display:inline-block; text-align:center; overflow:hidden; vertical-align:top; height:21px; }}
.r i.n {{ width:.5em; }} .r i.w {{ width:1em; }}
</style></head><body><div class="win"><div class="bar"><b style="background:#ff5f57"></b><b style="background:#febc2e"></b>
<b style="background:#28c840"></b><span>{html.escape(title)}</span></div><div class="term">{''.join(rows)}</div></div></body></html>"""


def shot(app, out: Path, name: str, title: str, palette: str, rows=30, cols=150):
    rec = Rec(rows, cols)
    app.draw(rec)
    (out / f"{name}.html").write_text(render(rec, palette, title))
    print(out / f"{name}.html")


def text_shot(src: Path, dest: Path, title: str, palette: str) -> None:
    """CLI 출력(status·clean 등)을 같은 터미널 모양으로. 구역 제목([..])·묶음(▸)에만 색."""
    lines = ["$ " + title] + src.read_text().rstrip("\n").splitlines()
    rec = Rec(len(lines) + 1, max(100, max(top.width(x) for x in lines) + 2))
    for y, line in enumerate(lines):
        stripped = line.lstrip()
        if y == 0:
            attr = curses.color_pair(top.PALETTE["green"]) | curses.A_BOLD
        elif stripped.startswith("["):
            attr = curses.color_pair(top.PALETTE["blue"]) | curses.A_BOLD
        elif stripped.startswith("▸"):
            attr = curses.color_pair(top.PALETTE["yellow"]) | curses.A_BOLD
        else:
            attr = 0
        rec.addstr(y, 0, line, attr)
    dest.write_text(render(rec, palette, title))
    print(dest)


def main() -> None:
    if sys.argv[1] == "text":  # text <입력.txt> <출력.html> <제목> [팔레트]
        top._colors_on = top._rich = True
        text_shot(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5] if len(sys.argv) > 5 else "github_dark")
        return
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    palette = sys.argv[2] if len(sys.argv) > 2 else "github_dark"
    top._colors_on = top._rich = True
    top._palette = palette
    from stoner import store
    conn = store.connect()
    with conn:
        store.set_setting(conn, "palette", palette)
        store.set_setting(conn, "tui_style", "badge")
    conn.close()
    root = str(store.work_root())
    tabs = {"sessions": 1, "work": 2, "events": 3, "messages": 4, "memos": 5, "settings": 6}  # 왼쪽 탭 순서 (언어와 무관)
    tab = lambda app, name: tabs[name]

    app = top.App(root, 5)
    app.reload()
    shot(app, out, "top-sessions", "stoner top — sessions", palette)

    app.active = tab(app, "work")
    app.cursor[app.active] = next(i for i, it in enumerate(app.sections[app.active].items) if it.ref == "ACME-101")
    shot(app, out, "top-work", "stoner top — work", palette)

    app.handle(10, 38)  # 작업 상세
    shot(app, out, "top-work-detail", "stoner top — work detail (ACME-101)", palette)

    app.back()
    app.open_detail("session", "0a1b2c3d-1111-4000-8000-000000000001")
    shot(app, out, "top-session-detail", "stoner top — session detail", palette, rows=44)

    app.detail = None
    app.active = tab(app, "messages")
    shot(app, out, "top-messages", "stoner top — messages", palette)

    app.active = tab(app, "memos")
    app.cursor[app.active] = 1
    shot(app, out, "top-memos", "stoner top — memos", palette)

    app.new_memo("ACME-104")
    for ch in "Decide the search cache TTL":
        app.compose_key(ch)
    app.compose_key("\x1b\r")
    for ch in "- 5 vs 30 minutes; add the hit rate dashboard first and decide with data":
        app.compose_key(ch)
    shot(app, out, "top-memo-new", "stoner top — new memo", palette)
    app.compose = None

    app.active = tab(app, "settings")
    shot(app, out, "top-settings", "stoner top — settings", palette)


if __name__ == "__main__":
    main()
