"""Check bilingual fragments or prepare a version PR from the repository root."""

import argparse
import re
import sys
import tomllib
from datetime import date
from pathlib import Path

NOTES = Path("changelog.d")
FILES = {"en": Path("CHANGELOG.md"), "ko": Path("CHANGELOG.ko.md")}
SECTIONS = {
    "added": {"en": "Added", "ko": "추가"},
    "changed": {"en": "Changed", "ko": "변경"},
    "fixed": {"en": "Fixed", "ko": "수정"},
}
MARKER = "## [Unreleased]\n"


def fragments():
    seen = set()
    if NOTES.is_symlink():
        raise ValueError(f"Unexpected symlink: {NOTES}")
    for path in sorted(NOTES.iterdir()):
        if path.name == "README.md":
            continue
        match = re.fullmatch(r"([a-z0-9]+(?:-[a-z0-9]+)*)\.([a-z]+)\.toml", path.name)
        if not match or match[2] not in SECTIONS or path.is_symlink() or not path.is_file():
            raise ValueError(f"Invalid fragment path: {path}")
        if match[1] in seen:
            raise ValueError(f"Duplicate fragment ID: {match[1]}")
        seen.add(match[1])
        note = tomllib.loads(path.read_text(encoding="utf-8"))
        if note.keys() != FILES.keys():
            raise ValueError(f"{path} requires exactly en and ko")
        for lang, text in note.items():
            if not isinstance(text, str) or not text.strip() or len(text.splitlines()) != 1 or text != text.strip():
                raise ValueError(f"{path}: expected one nonempty line for {lang}")
        yield path, match[2], note


def assemble(lang, path, notes, version, day):
    if path.is_symlink():
        raise ValueError(f"Unexpected symlink: {path}")
    text = path.read_text(encoding="utf-8")
    if text.count(MARKER) != 1 or (version and f"## [{version}]" in text):
        raise ValueError(f"{path}: expected one Unreleased heading and no existing target version")
    prefix, pending = text.split(MARKER)
    history = re.search(r"^## \[", pending, re.M)
    if not history:
        raise ValueError(f"{path}: missing release history")
    # Keep the pre-migration entries in their original sections for the first release.
    parts = re.split(r"^### (.+)$", pending[: history.start()], flags=re.M)
    titles = {labels[key]: kind for kind, labels in SECTIONS.items() for key in (lang, "en")}
    legacy = dict(zip(parts[1::2], parts[2::2], strict=True))
    if parts[0].strip() or len(legacy) != len(parts[1::2]) or legacy.keys() - titles.keys():
        raise ValueError(f"{path}: unexpected or duplicate Unreleased section")
    counts = []
    sections = []
    for kind, labels in SECTIONS.items():
        title = labels[lang]
        lines = [body.strip() for name, body in legacy.items() if titles[name] == kind]
        lines.extend(f"- {note[lang]}" for _, category, note in notes if category == kind)
        body = "\n".join(lines).strip()
        counts.append(len(re.findall(r"^- ", body, re.M)))
        if body:
            sections.append(f"### {title}\n\n{body}")
    if version and not sections:
        raise ValueError(f"{path}: no pending changes")
    entry = f"## [{version}] - {day}\n\n" + "\n\n".join(sections)
    return counts, entry, prefix + MARKER + "\n" + entry + "\n\n" + pending[history.start() :]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="validate without preparing a release")
    parser.add_argument("--write", action="store_true", help="update both changelogs and remove consumed fragments")
    parser.add_argument("version", nargs="?")
    parser.add_argument("day", nargs="?", type=date.fromisoformat)
    args = parser.parse_args()
    if args.check:
        if args.write or args.version:
            parser.error("--check must be used alone")
    elif not args.day or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        parser.error("expected VERSION YYYY-MM-DD [--write] or --check")

    notes = list(fragments())
    output = {path: assemble(lang, path, notes, args.version, args.day) for lang, path in FILES.items()}
    if output[FILES["en"]][0] != output[FILES["ko"]][0]:
        raise ValueError("Unreleased bullet counts differ by section between English and Korean")
    if args.check:
        return
    for path, (_, entry, content) in output.items():
        print(f"{path}\n{entry}\n")
        if args.write:
            path.write_text(content, encoding="utf-8")
    if args.write:
        for path, _, _ in notes:
            path.unlink()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as error:
        sys.exit(str(error))
