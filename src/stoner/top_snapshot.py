"""Internal frame provider for the experimental Rust top --once renderer."""

import json
import sys
import time
import unicodedata
from contextlib import closing
from pathlib import Path

from stoner import agents, store, top, updates


def collect(root: str) -> list[top.Section]:
    root = str(Path(root or store.work_root()).expanduser())
    with closing(store.connect()) as conn:
        updates.check_in_background(conn, time.time())
    return top.once_frame(root)


def core(root: str, cols: int) -> str:
    """Python reference for the four read-only sections used in the native benchmark."""
    root = str(Path(root or store.work_root()).expanduser())
    with closing(store.connect_readonly(timeout=3)) as conn:
        now = time.time()
        # Both experimental routes resolve the fixture through its recorded PIDs.
        # Full top also discovers Claude and Codex sessions, which this comparison excludes.
        processes = agents.LiveSessions({}, set())
        sessions, work, *_ = top.session_work_sections(
            conn, now, root, 12, 15, read_only=True, processes=processes,
        )
        sections = [top.task_section(conn, now), sessions, work,
                    top.event_section(conn, root.rstrip("/") + "/", 10, "all")]
    return top.render_text(sections, cols)



def main() -> None:
    if sys.argv[1] == "--core":
        _, _, cols, root = sys.argv
        print(core(root, int(cols)))
        return
    wide = set()

    def record(text: str) -> str:
        # Match top.width for this Python version, including its Unicode database version.
        wide.update(ch for ch in text if not ch.isascii() and unicodedata.east_asian_width(ch) in "WF")
        return text

    frame = [
        {
            "title": record(section.title),
            "items": [
                {"text": record(item.text), "sub": record(item.sub) if item.sub else None}
                for item in section.items
            ],
        }
        for section in collect(sys.argv[1])
    ]
    print(json.dumps({"wide": "".join(sorted(wide)), "sections": frame}))


if __name__ == "__main__":
    main()
