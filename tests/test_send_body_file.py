"""`stoner send --body-file`: 긴 지시문을 파일로 넘겨 명령 줄을 짧게 (원격 승인 버튼이 붙는 길이로, 승인 줄이기 B2)."""
import sys

import pytest

from stoner import cli, store
from tests.test_mailbox import env  # noqa: F401


def _send(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["stoner", "send", "--from", "s1", "--to", "session:s2", *argv])
    cli.main()


def test_body_file_is_sent_as_the_body(env, monkeypatch, tmp_path):  # noqa: F811
    brief = tmp_path / "brief.md"
    brief.write_text("1줄\n2줄\n" + "x" * 3000 + "\n")
    _send(monkeypatch, "--body-file", str(brief))
    (body,) = store.connect().execute("SELECT body FROM message WHERE sender = 's1'").fetchone()
    assert body == brief.read_text().rstrip("\n")


@pytest.mark.parametrize("argv", [["inline", "--body-file", "BRIEF"], [], ["--body-file", "SECRET"]])
def test_body_file_refusals(env, monkeypatch, tmp_path, argv):  # noqa: F811
    (tmp_path / "brief.md").write_text("x")
    (tmp_path / ".env").write_text("TOKEN=hunter2")
    argv = [{"BRIEF": str(tmp_path / "brief.md"), "SECRET": str(tmp_path / ".env")}.get(a, a) for a in argv]
    with pytest.raises(SystemExit) as e:
        _send(monkeypatch, *argv)
    assert e.value.code not in (0, None)
    assert store.connect().execute("SELECT COUNT(*) FROM message WHERE sender = 's1'").fetchone() == (0,)
