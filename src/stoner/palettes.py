"""report HTML 색 팔레트. 레이아웃은 그대로 두고 색만 바꿈 (구역·단계·막대·숫자에 색을 입힘).

설정 report_palette: random(기본, 만들 때마다 고름: Sage 40%, 나머지 60% 를 다른 팔레트끼리 똑같이) · sage · 팔레트 이름.
고른 팔레트의 CSS 하나만 HTML 에 넣음."""
import random

from stoner import store

PALETTES = [
    ("Latte", "부드러운 크림 바탕에 파랑·초록·주황·보라 (Catppuccin Latte 계열)", False,
     "#eff1f5 #ffffff #e6e9ef #4c4f69 #6c6f85 #9ca0b0 #dce0e8 #8839ef #1e66f5 #40a02b #fe640b #df8e1d #8839ef #40a02b #04a5e5 #8839ef"),
    ("Mocha", "짙은 보라회색 바탕에 파스텔 색 (Catppuccin Mocha 계열)", True,
     "#1e1e2e #262637 #313244 #cdd6f4 #a6adc8 #6c7086 #3a3b52 #cba6f7 #89b4fa #a6e3a1 #fab387 #f9e2af #cba6f7 #a6e3a1 #89dceb #cba6f7"),
    ("Tokyo Night", "밤하늘 남색 바탕에 하늘·보라·주황 (Tokyo Night 계열)", True,
     "#1a1b26 #20222f #24283b #c0caf5 #9aa5ce #565f89 #2f334d #7aa2f7 #7dcfff #9ece6a #ff9e64 #e0af68 #bb9af7 #9ece6a #7aa2f7 #bb9af7"),
    ("Dracula", "어두운 바탕에 분홍·보라·하늘·연두 (Dracula 계열)", True,
     "#282a36 #2f3241 #343746 #f8f8f2 #b6b9cc #6272a4 #44475a #ff79c6 #8be9fd #50fa7b #ffb86c #f1fa8c #bd93f9 #50fa7b #ff79c6 #bd93f9"),
    ("Rosé Dawn", "새벽빛 분홍 미색 바탕에 장미·청록·보라 (Rosé Pine Dawn 계열)", False,
     "#faf4ed #fffaf3 #f2e9e1 #575279 #797593 #9893a5 #dfdad9 #d7827e #286983 #56949f #ea9d34 #b4637a #907aa9 #56949f #d7827e #907aa9"),
    ("Nord", "차가운 북유럽 청회색에 서리 파랑·이끼 초록 (Nord 계열)", True,
     "#2e3440 #353c4a #3b4252 #eceff4 #b8c0cf #6c7a91 #434c5e #88c0d0 #81a1c1 #a3be8c #d08770 #ebcb8b #b48ead #a3be8c #88c0d0 #5e81ac"),
    ("Gruvbox", "따뜻한 갈색 바탕에 노랑·주황·연두 (Gruvbox 계열)", True,
     "#282828 #303030 #3c3836 #ebdbb2 #bdae93 #7c6f64 #504945 #fabd2f #83a598 #b8bb26 #fe8019 #fabd2f #d3869b #b8bb26 #fe8019 #fabd2f"),
    ("Solarized", "누런 종이 바탕에 파랑·청록·올리브 (Solarized Light 계열)", False,
     "#fdf6e3 #fffbee #eee8d5 #586e75 #657b83 #93a1a1 #e4ddc8 #268bd2 #268bd2 #859900 #cb4b16 #b58900 #6c71c4 #859900 #2aa198 #268bd2"),
    ("Everforest", "숲속 짙은 녹회색에 이끼·청록·살구 (Everforest 계열)", True,
     "#2d353b #343f44 #3d484d #d3c6aa #a7b0a0 #7a8478 #475258 #a7c080 #7fbbb3 #a7c080 #e69875 #dbbc7f #d699b6 #a7c080 #83c092 #7fbbb3"),
    ("Ocean", "맑은 하늘색 바탕에 쨍한 파랑·하늘·에메랄드 (새로 만듦)", False,
     "#f0f7ff #ffffff #e5f0fb #0b2540 #4a6582 #8aa0b8 #d3e3f3 #0077ff #0ea5e9 #10b981 #f97316 #f59e0b #6366f1 #10b981 #22d3ee #6366f1"),
    ("Sunset", "노을빛 살구 바탕에 다홍·자홍·주황 (새로 만듦)", False,
     "#fff7f2 #ffffff #ffefe5 #3b1d12 #7a5446 #b2918a #f6dccf #e2553a #db2777 #16a34a #ea580c #d97706 #9333ea #16a34a #f97316 #db2777"),
    ("Berry", "깊은 자주 바탕에 네온 분홍·보라·민트 (새로 만듦)", True,
     "#170f1e #1f1528 #261a31 #f3e8ff #c4a8db #7d6492 #35264a #e879f9 #a78bfa #34d399 #fb923c #fbbf24 #f0abfc #34d399 #f472b6 #a78bfa"),
    # 흰 바탕: 바탕과 목록이 같은 흰색이라 테두리·옅은 회색 칸으로 구분
    ("White · GitHub", "흰 바탕에 GitHub 의 파랑·초록·주황·보라 (GitHub Light 계열)", False,
     "#ffffff #ffffff #f6f8fa #1f2328 #59636e #8c959f #d1d9e0 #0969da #0969da #1a7f37 #bc4c00 #9a6700 #8250df #1a7f37 #54aeff #8250df"),
    ("White · Indigo", "흰 바탕에 남보라 강조, 차분한 하늘·민트", False,
     "#ffffff #ffffff #f5f6fb #1e1b4b #575a7b #9a9cb8 #e3e5f0 #4f46e5 #6366f1 #0d9488 #f97316 #eab308 #7c3aed #0d9488 #818cf8 #4f46e5"),
    ("White · Teal", "흰 바탕에 청록 강조, 산뜻한 초록·하늘", False,
     "#ffffff #ffffff #f2f8f7 #0f2a2a #4b6564 #93a8a6 #dbe8e6 #0f9488 #0891b2 #16a34a #ea580c #ca8a04 #7c3aed #16a34a #2dd4bf #0891b2"),
    ("White · Coral", "흰 바탕에 산호색 강조, 따뜻한 주황·분홍", False,
     "#ffffff #ffffff #fdf5f3 #2b1512 #6f5550 #b09a95 #f0e1dd #f0573f #e11d48 #059669 #f97316 #d97706 #a21caf #059669 #fb7185 #f0573f"),
    ("White · Violet", "흰 바탕에 보라·자홍, 선명한 대비", False,
     "#ffffff #ffffff #f8f5fd #24123d #62557a #a59cb8 #e9e2f4 #9333ea #7c3aed #16a34a #ea580c #ca8a04 #c026d3 #16a34a #c084fc #9333ea"),
    ("White · Mono Blue", "흰 바탕에 검정 글자, 강조는 파랑 하나만 (가장 담백함)", False,
     "#ffffff #ffffff #f5f5f5 #111111 #5c5c5c #a3a3a3 #e5e5e5 #2563eb #2563eb #2563eb #2563eb #737373 #2563eb #2563eb #93c5fd #2563eb"),
    ("GitHub Dark", "GitHub 다크 모드 바탕에 파랑·초록·주황·보라 (stoner top 의 GitHub Dark 와 같은 계열)", True,
     "#0d1117 #161b22 #1c2128 #e6edf3 #9198a1 #6e7681 #30363d #58a6ff #58a6ff #3fb950 #d29922 #e3b341 #bc8cff #3fb950 #39c5cf #bc8cff"),
]

KEYS = "bg surface sunken fg muted faint line accent doing done wait todo merged open c1 c2".split()

# 모든 팔레트에 공통: 색을 구역·단계·막대·숫자에 입힘
COLOR_CSS = """
body { background:var(--bg); }
.brand svg path:first-child { fill:var(--accent); }
h1 { color:var(--fg); }
.lead li::before { background:var(--c1); }
.lead li:nth-child(2n)::before { background:var(--c2); }
.stats b { color:var(--doing); } .stats div:nth-child(2) b { color:var(--done); }
.stats div:nth-child(3) b { color:var(--c1); } .stats div:nth-child(4) b { color:var(--c2); }
.days i { background:linear-gradient(180deg, var(--c1), var(--c2)); }
.days button[aria-pressed="true"] { background:color-mix(in srgb, var(--accent) 16%, transparent);
  border-color:color-mix(in srgb, var(--accent) 45%, transparent); }
.alert { background:color-mix(in srgb, var(--wait) 12%, var(--surface)); border-color:color-mix(in srgb, var(--wait) 40%, transparent); }
.alert b { color:var(--wait); }
.views button[aria-selected="true"] { background:var(--accent); color:var(--on-accent); }
.views button[aria-selected="true"] .n { color:var(--on-accent); opacity:.75; }
.group.doing { --g:var(--doing); } .group.done { --g:var(--done); } .group.next { --g:var(--todo); }
.group > h2 { color:var(--g, var(--fg)); } .group > h2::before { background:var(--g, var(--line)); }
.group > .list, .group .subgroup .list { border-top:3px solid var(--g, var(--line)); }
.t > summary { border-left:4px solid transparent; }
.t:has(.stage.wait) > summary { border-left-color:var(--wait); }
.t:has(.stage.doing) > summary { border-left-color:var(--doing); }
.t:has(.stage.done) > summary { border-left-color:var(--done); }
.stage { border:0; font-weight:600; }
.stage.doing { background:color-mix(in srgb, var(--doing) 18%, transparent); color:var(--doing); }
.stage.wait { background:color-mix(in srgb, var(--wait) 20%, transparent); color:var(--wait); }
.stage.done { background:color-mix(in srgb, var(--done) 20%, transparent); color:var(--done); }
.key { color:var(--accent); }
.sub .next::before { color:var(--faint); }
.num .m { color:var(--merged); } .num .o { color:var(--open); }
.cols .done h4::before { background:var(--done); } .cols .doing h4::before { background:var(--doing); }
.cols .todo h4::before { background:var(--todo); }
.cols .done { background:color-mix(in srgb, var(--done) 9%, var(--surface)); }
.cols .doing { background:color-mix(in srgb, var(--doing) 9%, var(--surface)); }
.cols .todo { background:color-mix(in srgb, var(--todo) 11%, var(--surface)); }
.chip.merged { color:var(--merged); border-color:color-mix(in srgb, var(--merged) 45%, transparent);
  background:color-mix(in srgb, var(--merged) 8%, var(--surface)); }
.chip.open { color:var(--open); border-color:color-mix(in srgb, var(--open) 45%, transparent);
  background:color-mix(in srgb, var(--open) 8%, var(--surface)); }
.agent.claude { color:var(--wait); border-color:color-mix(in srgb, var(--wait) 45%, transparent); }
.agent.codex { color:var(--c1); border-color:color-mix(in srgb, var(--c1) 45%, transparent); }
"""


def skin_css(dark: bool, colors: str) -> str:
    c = dict(zip(KEYS, colors.split()))
    on_accent = c["bg"] if dark else "#ffffff"
    tokens = "; ".join(f"--{k}:{v}" for k, v in c.items())
    return (f":root:root:root {{ {tokens}; --accent-soft:color-mix(in srgb, {c['accent']} 14%, {c['surface']}); "
            f"--wait-soft:color-mix(in srgb, {c['wait']} 16%, {c['surface']}); --on-accent:{on_accent}; "
            f"--claude:{c['wait']}; --codex:{c['c1']}; color-scheme:{'dark' if dark else 'light'}; }}" + COLOR_CSS)


SAGE = "sage"
SAGE_CHANCE = 0.4  # random 일 때 기본 색(Sage)이 나올 확률


def slug(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


NAMES = [SAGE] + [slug(n) for n, *_ in PALETTES]


def pick(conn, rng=random) -> tuple[str, str]:
    """(팔레트 이름, 넣을 CSS). sage 면 CSS 없음 (기본 색). 모르는 이름이면 random 과 같음."""
    want = slug(store.get_setting(conn, "report_palette", "random") or "random")
    if want not in NAMES:
        want = SAGE if rng.random() < SAGE_CHANCE else rng.choice(NAMES[1:])
    if want == SAGE:
        return "Sage", ""
    name, _, dark, colors = next(p for p in PALETTES if slug(p[0]) == want)
    return name, skin_css(dark, colors)


def rgb256(n: int) -> tuple[int, int, int]:
    """xterm 256색 번호 → 실제로 보이는 RGB (16 이상만)."""
    if n >= 232:
        v = 8 + (n - 232) * 10
        return v, v, v
    n -= 16
    levels = (0, 95, 135, 175, 215, 255)
    return levels[n // 36], levels[n // 6 % 6], levels[n % 6]


def contrast(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    """WCAG 대비율 (1~21). 본문 글자는 4.5 이상이면 읽기 편함."""
    def lum(c):
        ch = [v / 255 for v in c]
        ch = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in ch]
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


READABLE = 4.5  # WCAG AA, 본문 글자


def inks(colors: str, dark: bool) -> dict[str, str]:
    """글자에 쓰는 색: 테마 색을 바탕마다 READABLE 이 될 때까지만 검정(어두운 테마는 흰색) 쪽으로 옮김.
    밝은 테마의 주황·초록은 띠와 점으로는 좋지만 12px 글자로는 2:1 안팎이라 안 읽혔음. 테마 색 자체는 그대로 둠."""
    rgb = {key: tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)) for key, color in zip(KEYS, colors.split())}
    end = (255,) * 3 if dark else (0,) * 3
    mix = lambda a, b, share: tuple(round(x + (y - x) * share) for x, y in zip(a, b))  # noqa: E731

    def ink(key):
        backs = [rgb[back] for back in ("bg", "surface", "sunken")]
        backs += [mix(back, rgb[tint], .15) for back in backs for tint in {"accent", key} - {"fg", "muted"}]  # 고른 줄, 같은 색을 옅게 깐 칸
        color = next(color for step in range(101) if min(contrast(color := mix(rgb[key], end, step / 100), back) for back in backs) >= READABLE)
        return "#" + "".join(f"{part:02x}" for part in color)

    return {"fg": ink("fg"), "muted": ink("muted"), **{f"{key}-ink": ink(key) for key in ("accent", "done", "wait")}}
