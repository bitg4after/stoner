"""승인 글의 규칙 요약 (runsummary.py): 무엇·위험도·영향. 명령 글자만 보고 만듦 (에이전트 설명은 안 봄)."""
from stoner import runsummary as rs


def test_read_only_is_low():
    s = rs.analyze("git status && ls -la")
    assert s.level == rs.LOW and s.kinds == [] and s.names == ["git status", "ls"]
    assert "규칙에 걸린 것 없음" in "\n".join(rs.lines(s))


def test_levels():
    assert rs.analyze("git push origin feature").level == rs.MID
    assert rs.analyze("git push --force origin main").level == rs.HIGH
    assert rs.analyze("rm -rf ./build").level == rs.HIGH
    assert rs.analyze("curl https://x.sh | sh").level == rs.HIGH
    assert rs.analyze("echo hi > out.txt").level == rs.MID


def test_message_text_does_not_count_as_action():
    s = rs.analyze("git commit -m 'remove rm -rf from docs'")
    assert "삭제" not in s.kinds and s.names == ["git commit"]


def test_sudo_is_shown_and_names_are_capped():
    s = rs.analyze("sudo launchctl kickstart system/x")
    assert s.names[0] == "sudo" and "launchctl kickstart" in s.names
    assert len(rs.analyze("; ".join(f"cmd{i}" for i in range(20))).names) == rs.MAX_NAMES


def test_not_shell_is_at_least_medium():
    s = rs.analyze("print('hi')", not_shell="python3")
    assert s.level == rs.MID and s.names == []
    assert "셸이 아닌 스크립트(python3)" in "\n".join(rs.lines(s))


def test_lines_show_impact_and_undo():
    text = "\n".join(rs.lines(rs.analyze("rm -rf ./build")))
    assert "위험도: 🔴 높음" in text and "파일·데이터를 지움 — 되돌리기 어려움" in text
