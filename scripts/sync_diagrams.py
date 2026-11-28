"""Copy the Mermaid diagrams in docs/diagrams/ into the documents that show them.

GitHub renders Mermaid only inline and cannot include files, so each diagram lives once in
docs/diagrams/<name>.mmd (English) and <name>.ko.mmd (Korean), and documents hold a copy between
markers:

    <!-- diagram:context -->
    ```mermaid
    ...
    ```
    <!-- /diagram -->

A document whose name ends in .ko.md gets the .ko.mmd version. Edit the .mmd file, then run
`python scripts/sync_diagrams.py`. `--check` changes nothing and exits 1 if a copy is out of date
(tests/test_diagrams.py runs it).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIAGRAMS = ROOT / "docs" / "diagrams"
BLOCK = re.compile(r"(<!-- diagram:([\w-]+) -->\n)(.*?)(<!-- /diagram -->)", re.S)


def documents() -> list[Path]:
    return sorted([*ROOT.glob("README*.md"), *(ROOT / "docs").rglob("*.md")])


def source(name: str, doc: Path) -> Path:
    return DIAGRAMS / (f"{name}.ko.mmd" if doc.name.endswith(".ko.md") else f"{name}.mmd")


def render(doc: Path) -> tuple[str, list[str]]:
    text = doc.read_text(encoding="utf-8")
    errors: list[str] = []

    def fill(m: re.Match) -> str:
        src = source(m.group(2), doc)
        if not src.exists():
            errors.append(f"{doc.relative_to(ROOT)}: missing {src.relative_to(ROOT)}")
            return m.group(0)
        body = src.read_text(encoding="utf-8").rstrip("\n")
        return f"{m.group(1)}```mermaid\n{body}\n```\n{m.group(4)}"

    return BLOCK.sub(fill, text), errors


def main(argv: list[str]) -> int:
    check = "--check" in argv
    stale: list[str] = []
    errors: list[str] = []
    for doc in documents():
        new, errs = render(doc)
        errors += errs
        if new != doc.read_text(encoding="utf-8"):
            stale.append(str(doc.relative_to(ROOT)))
            if not check:
                doc.write_text(new, encoding="utf-8")
    for e in errors:
        print(e, file=sys.stderr)
    if check and stale:
        print("diagrams out of date (run python scripts/sync_diagrams.py): " + ", ".join(stale), file=sys.stderr)
        return 1
    if not check:
        for s in stale:
            print(f"updated {s}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
