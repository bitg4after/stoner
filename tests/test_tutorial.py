import subprocess

from stoner import lifecycle

SCRIPT = lifecycle.SRC / "tutorial.sh"


def run(tmp_path, args=(), agents=("claude",), **env):
    """가짜 에이전트 명령이 받은 프롬프트를 파일로 남김."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for a in agents:
        exe = bin_dir / a
        # 받은 인자를 한 줄씩(NUL 구분) 남김
        exe.write_text(f'#!/bin/sh\nfor x in "$@"; do printf "%s\\0" "$x"; done > "{tmp_path}/{a}.args"\n')
        exe.chmod(0o755)
    base = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)}
    r = subprocess.run(["sh", str(SCRIPT), *args], env={**base, **env}, capture_output=True, text=True)
    return r


def args(tmp_path, agent):
    return (tmp_path / f"{agent}.args").read_text().split("\0")[:-1]


def hidden_prompt(tmp_path, agent):
    """화면에 보이는 첫 메시지와 숨긴 지시문을 나눠서 돌려줌."""
    a = args(tmp_path, agent)
    if agent == "claude":
        assert a[0] == "--append-system-prompt" and len(a) == 3
        return a[1], a[2]
    import tomllib
    assert a[0] == "-c" and a[1].startswith("developer_instructions=") and len(a) == 3
    return tomllib.loads(a[1])["developer_instructions"], a[2]


def test_launches_agent_with_hidden_prompt(tmp_path):
    r = run(tmp_path, LANG="ko_KR.UTF-8")
    assert r.returncode == 0, r.stderr
    prompt, visible = hidden_prompt(tmp_path, "claude")
    assert visible == "stoner 튜토리얼 시작할게요" and "튜토리얼 가이드" not in visible
    assert "{{" not in prompt and str(lifecycle.SRC) in prompt
    assert "한국어 로만 대화해" in prompt and "README.ko.md" in prompt
    assert "herdr" in prompt and "권하지 마" in prompt  # 특정 ADE 권유 금지 규칙
    assert "clean --apply" in prompt


def test_language_and_agent_choice(tmp_path):
    run(tmp_path, ["codex"], agents=("claude", "codex"), LANG="en_US.UTF-8")
    prompt, visible = hidden_prompt(tmp_path, "codex")  # 여러 줄·따옴표가 있어도 TOML 값으로 그대로 전달
    assert "English 로만" in prompt and "README.md" in prompt and "`stoner clean --apply`" in prompt
    assert visible == "Let's start the stoner tutorial" and not (tmp_path / "claude.args").exists()
    run(tmp_path, agents=("claude",), LANG="en_US.UTF-8", STONER_LANG="ko")
    assert "한국어 로만" in hidden_prompt(tmp_path, "claude")[0]


def test_falls_back_to_codex_and_fails_without_agents(tmp_path):
    run(tmp_path, agents=("codex",))
    assert (tmp_path / "codex.args").exists()
    empty = tmp_path / "empty"
    empty.mkdir()
    r = subprocess.run(["sh", str(SCRIPT)], env={"PATH": "/usr/bin:/bin", "HOME": str(empty)}, capture_output=True, text=True)
    assert r.returncode == 1 and "필요함" in r.stdout


def test_prompt_has_optional_slack_step_run_by_user(tmp_path):
    run(tmp_path, LANG="ko_KR.UTF-8")
    prompt, _ = hidden_prompt(tmp_path, "claude")
    assert "(선택) Slack 으로 에이전트에게 일 맡기기" in prompt and "/stoner-link" in prompt
    assert "stoner install-listen --channel slack" in prompt and "dispatcher_command" in prompt
    assert "채팅에 붙여 넣지 말라" in prompt  # 토큰·코드는 사용자가 터미널에서
    step = prompt[prompt.index("(선택) Slack"):prompt.index("## 실습 모드")]
    assert not any(tool in step for tool in ("cmux", "herdr", "tmux", "Ghostty"))  # 도구 이름은 감지 결과로만 말함
