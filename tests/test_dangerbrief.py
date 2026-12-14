"""dangerbrief: dispatcher 에 넘기는 위험 작업 전문·요약의 비밀값 가림과 force 판단 (PR #282 보안 리뷰 probe 편입)."""
import pytest

from stoner import dangerbrief as db

# (이름, 명령, 새면 안 되는 글자들) — 리뷰 probe 의 경우 그대로
LEAKS = ("hunter2xyz", "p%40ss", "abcdEFGH1234", "XXXXXXXXXXXXXXXX", "abcdefghijkl", "wJalrXUtnFEMI", "MIIE", "GOCSPX",
         "ghs_", "gho_", "ghp_", "xoxb-", "AAHdqTcv", "sk_live", "sk-ant", "npm_abc", "aHVudGVy", "abcdef0123456789")
# 가짜 토큰은 이어 붙여 만듦 (GitHub push protection 이 글자 그대로의 토큰 모양을 막음)
SLACK_FAKE = "xo" + "xb-123456789012-123456789012-abcdefghijklmnopqrstuvwx"
STRIPE_FAKE = "sk" + "_live_abcdefghijklmnopqrstuvwx"
CASES = {
    "env_assign": "DB_PASS=hunter2xyz psql -h h",
    "env_assign2": "export MYSQL_PWD=hunter2xyz && mysql",
    "pgpassword": "PGPASSWORD=hunter2xyz psql",
    "heredoc": "cat > ~/.netrc <<EOF\nmachine github.com login u password hunter2xyz\nEOF",
    "netrc_plain": "printf 'machine x login u password hunter2xyz' > ~/.netrc",
    "base64": "echo aHVudGVyMnh5eg== | base64 -d > key; git push origin main",
    "urlenc": "curl https://u:p%40ss@host/x",
    "url_tokenparam": "curl 'https://api.x.com/v1?access_token=abcdEFGH1234&x=1'",
    "url_key_q": "curl https://hooks.slack.com/services/T000/B000/XXXXXXXXXXXXXXXXXXXXXXXX",
    "quoted": "git -c http.extraheader='AUTHORIZATION: bearer abcdefghijkl' push origin main",
    "aws": "AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY aws s3 rm s3://b --recursive",
    "aws_secret_bare": "aws configure set aws_secret_access_key wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "gcp": "echo '{\"private_key\": \"-----BEGIN PRIVATE KEY-----\\nMIIE\"}' > sa.json",
    "gcp_json_key": "gcloud auth activate-service-account --key-file=sa.json; echo '{\"client_secret\":\"GOCSPX-abcdefghijk\"}'",
    "github": "git push https://x-access-token:ghs_abcdefghijklmnopqrstuvwxyz0123@github.com/o/r main --force",
    "github_short": "git push https://oauth2:gho_abcdefghijklmnopqrst@github.com/o/r",
    "gh_token_env": "GH_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz012345 gh pr merge 1 --admin",
    "slack": "curl -d token=" + SLACK_FAKE + " https://slack.com/api/chat.postMessage",
    "slack_bare": "SLACK=" + SLACK_FAKE + "; curl -X POST $SLACK",
    "tg": "curl https://api.telegram.org/bot123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw/sendMessage",
    "mysql_p": "mysql -uroot -phunter2xyz -e 'drop database x'",
    "mysql_p_space": "mysql -u root --password hunter2xyz",
    "auth_header": "curl -H 'Authorization: token ghp_abc' -X DELETE https://api.github.com/repos/o/r",
    "x_api_key": "curl -H 'X-Api-Key: abcdef0123456789' -X DELETE https://x",
    "cookie": "curl -H 'Cookie: session=abcdef0123456789abcdef' -X DELETE https://x",
    "stripe": "curl -u " + STRIPE_FAKE + ": https://api.stripe.com",
    "anthropic": "ANTHROPIC=sk-ant-api03-abcdefghijklmnopqrstuvwxyz; curl",
    "npm": "npm config set //registry.npmjs.org/:_authToken npm_abcdefghijklmnopqrstuvwxyz0123456789",
    "docker": "echo hunter2xyz | docker login -u me --password-stdin",
    "multi_line_cont": "curl -X POST \\\n  --token \\\n  hunter2xyz https://x",
    "openssl_pass": "openssl enc -pass pass:hunter2xyz -in a",
    "sshpass_env": "SSHPASS=hunter2xyz sshpass -e ssh h",
    "htpasswd": "htpasswd -b f user hunter2xyz",
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_no_secret_leaks_even_when_full_text_is_shown(name):
    # 종류에 '비밀값'이 없어 전문을 보이는 경우에도 가림만으로 새지 않아야 함
    out = "\n".join(db.lines({"command": CASES[name], "tool_name": "Bash"}, ["push·merge"], None))
    assert [s for s in LEAKS if s in out] == []


@pytest.mark.parametrize("name", sorted(CASES))
def test_scrub_alone_hides_probe_secrets(name):
    shown = db.scrub(CASES[name])
    assert [s for s in LEAKS if s in shown] == []


@pytest.mark.parametrize("name", sorted(CASES))
def test_every_probe_case_is_flagged(name):
    # 탐지는 가림보다 넓게: 리뷰 probe 경우는 모두 '비밀값 포함 의심' + 대응 안내
    out = "\n".join(db.lines({"command": CASES[name], "tool_name": "Bash"}, ["push·merge"], None))
    assert "⚠ 비밀값 포함 의심" in out and "값은 옮기지 말 것" in out


def test_plain_command_is_not_flagged():
    out = "\n".join(db.lines({"command": "cd /repo/wt && git push origin feat/x", "tool_name": "Bash"}, ["push·merge"], None))
    assert "비밀값 포함 의심" not in out and "git push origin feat/x" in out


def test_secret_kind_keeps_masked_full_text_with_flag():
    out = "\n".join(db.lines({"command": "GH_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz012345 git push origin main",
                              "tool_name": "Bash"}, ["push·merge", "비밀값"], None))
    assert "ghp_abc" not in out and "git push origin main" in out and "위험 분류 비밀값" in out
    assert "키 교체" in out


def test_non_bash_tool_input_is_masked_and_flagged():
    mcp = '{"channel": "x", "api_key": "abc123secretvalue", "password": "hunter2xyz"}'
    out = "\n".join(db.lines({"command": None, "tool_name": "mcp__slack__post", "summary": mcp}, ["비밀값"], None))
    assert "hunter2xyz" not in out and "abc123secretvalue" not in out and "도구 입력의 키 이름" in out
    assert '"channel": "x"' in out


def test_long_command_is_not_reported_as_safe():
    # 명령이 FULL_MAX 보다 길면 command 가 NULL: force 를 '아니오'라고 하지 않음
    cmd = "true " + " " * 10050 + "&& git push --force origin main"
    out = "\n".join(db.lines({"command": None, "tool_name": "Bash", "summary": cmd[:1500]}, ["push·merge"], None))
    assert "force: 확인 불가" in out and "명령이 길어" in out and "force: 아니오" not in out


def test_hidden_characters_drop_full_text():
    out = "\n".join(db.lines({"command": "git push origin main‮", "tool_name": "Bash"}, ["push·merge"], None))
    assert "숨은 문자" in out and "```" not in out


@pytest.mark.parametrize("command", [
    "git push origin main --force", "env git push --force origin main", "command git push -f origin main",
    "time git push --force origin main", "FOO=1 git push --force origin main", "git push origin main --force-if-includes",
    "git push origin HEAD:main -o ci.skip --force", "gh pr merge 12 --admin --squash", "gh repo delete o/r --yes",
    "git push origin main --mirror", "git push origin :main", "git push origin --delete main",
    "git push --prune origin 'refs/heads/*'", "gh api -X DELETE repos/o/r",
])
def test_force_or_destructive_is_yes(command):
    assert db.facts(command)["force"] is True


@pytest.mark.parametrize("command", [
    "bash -c 'git push --force origin main'", "sh -c \"git push -f\"", "F=--force; git push origin main $F",
    "git push origin main $(echo --force)", "git -c alias.p='push --force' p origin main",
    "xargs git push --force < /dev/null", "git push origin main; # --force",
])
def test_unanalyzable_force_is_unknown_not_no(command):
    assert db.facts(command)["force"] is not False


def test_plain_push_is_no_and_gh_api_delete_target():
    assert db.facts("git push origin feat/y")["force"] is False
    f = db.facts("gh api -X DELETE repos/o/r")
    assert f["targets"] == ["gh api DELETE repos/o/r"]


def test_branch_names_and_paths_stay_readable():
    assert db.scrub("cd /Users/me/stoner-wt-danger-redacted && git push origin feat/danger-ask-dispatcher") == \
        "cd /Users/me/stoner-wt-danger-redacted && git push origin feat/danger-ask-dispatcher"


# 재리뷰(d4fcf92f) probe: 짧은 비번 인자·주석·heredoc·MCP 입력 — 가리고 탐지해야 함
SHORT = ("Tr0ub4dor", "correcthorse", "hunter2xyz")
RECHECK = {
    "mysql_p_space": "mysql -uroot -p Tr0ub4dor -e 'drop database x'",
    "sqlcmd_P": "sqlcmd -S h -U sa -P Tr0ub4dor -Q 'DROP DATABASE x'",
    "zip_P": "zip -P Tr0ub4dor a.zip f && rm -rf f",
    "unzip_P": "unzip -P correcthorse a.zip && rm a.zip",
    "openssl_k": "openssl enc -k Tr0ub4dor -in a",
    "redis_a": "redis-cli -a Tr0ub4dor FLUSHALL",
    "smb_U": "smbclient //h/s -U admin%Tr0ub4dor -c 'del x'",
    "sudo_S": "echo Tr0ub4dor | sudo -S rm -rf /x",
    "rsync_pwfile": "echo Tr0ub4dor > /tmp/p && rsync --password-file=/tmp/p --delete a/ h::m",
    "ldap_w": "ldapdelete -x -D cn=admin -w Tr0ub4dor cn=x",
    "comment": "rm -rf /x # password is Tr0ub4dor",
    "comment_ko": "rm -rf /x # 비번 Tr0ub4dor",
    "comment_short": "git push origin main -f # pw: correcthorse",
    "heredoc_pw": "cat <<EOF | kubectl apply -f -\nstringData:\n  pw: Tr0ub4dor\nEOF",
    "ini_pass": "printf '[c]\\npass = hunter2xyz\\n' > ~/.my.cnf",
    "stdin_herestring": "docker login -u me --password-stdin <<< hunter2xyz",
    "keyring": "keyring set svc user <<< Tr0ub4dor; rm -rf /x",
    "gh_secret_b": "gh secret set API -b correcthorse",
    "gh_secret_body": "gh secret set API --body correcthorse",
    "security_w": "security add-generic-password -a me -s svc -w correcthorse",
    "printf_v": "printf -v PW '%s' correcthorse; mysql -p\"$PW\"",
}
MCP_RECHECK = {
    "pw": '{"pw": "hunter2xyz"}',
    "creds": '{"user": "u", "creds": "hunter2xyz"}',
    "text_ko": '{"text": "내 비번은 hunter2xyz 야"}',
    "text_ko2": '{"text": "비밀번호: Tr0ub4dor"}',
    "text_en": '{"text": "my password is Tr0ub4dor"}',
    "args": '{"args": ["--password", "hunter2xyz"]}',
    "name_value": '{"value": "Tr0ub4dor", "name": "DB_PASSWORD"}',
    "name_value2": '{"name": "DB_PASSWORD", "value": "Tr0ub4dor"}',
}


@pytest.mark.parametrize("name", sorted(RECHECK))
def test_recheck_bash_secrets_masked_and_flagged(name):
    out = "\n".join(db.lines({"command": RECHECK[name], "tool_name": "Bash"}, ["push·merge"], None))
    assert [s for s in SHORT if s in out] == [] and "⚠ 비밀값 포함 의심" in out


@pytest.mark.parametrize("name", sorted(MCP_RECHECK))
def test_recheck_mcp_secrets_masked_and_flagged(name):
    out = "\n".join(db.lines({"command": None, "tool_name": "mcp__x__post", "summary": MCP_RECHECK[name]}, ["외부"], None))
    assert [s for s in SHORT if s in out] == [] and "⚠ 비밀값 포함 의심" in out


def test_value_options_do_not_hide_ordinary_commands():
    assert db.scrub("git checkout -b feat/x && git commit -a -m wip") == "git checkout -b feat/x && git commit -a -m wip"
    assert db.scrub("curl https://x/y#frag") == "curl https://x/y#frag"


@pytest.mark.parametrize("command", [
    "/bin/bash -c 'git push origin main'", "/bin/zsh -c 'git push origin main'", "/bin/sh -c 'git push origin :main'",
    "cat x | sh", "source x.sh", ". ./x.sh", "python3 -c 'import os'", "git x", "bash x.sh",
    "gh api -X PATCH repos/o/r/git/refs/heads/main -f sha=abc", "alias gp='git push'; gp",
])
def test_recheck_opaque_forms_are_unknown(command):
    assert db.facts(command)["force"] is None


@pytest.mark.parametrize("command", [
    "timeout 60 git push --force origin main", "gh api -X PATCH repos/o/r/git/refs/heads/main -F force=true",
])
def test_recheck_force_yes(command):
    assert db.facts(command)["force"] is True


@pytest.mark.parametrize("ch", ["​", " ", "　", "͏", "ㅤ", "⠀", "️", "\U000e0100",
                                "឴", " ", "\U000f0000", "͸"])
def test_hidden_chars_escaped_in_target_and_cwd(ch):
    out = db.lines({"command": f"cd /x{ch}y && git push origin ma{ch}in", "tool_name": "Bash"}, ["push·merge"], f"/s{ch}")
    assert not any(ch in line for line in out) and "숨은 문자" in "\n".join(out)
    session = db.lines({"command": "git push origin main", "tool_name": "Bash"}, ["push·merge"], f"/s{ch}t")
    assert not any(ch in line for line in session)


# 재리뷰 3차(0cf4b685) probe: printf 여러 인자·registry login·gh --with-token·vault login·붙여 쓴 -u·값 속 이어쓰기·\"·expect
R3 = {
    "printf_multi_sudoS": "printf '%s\\n' Tr0ub4dor | sudo -S rm -rf /x",
    "printf_passwd_stdin": "printf '%s' hunter2xyz | passwd --stdin root && rm -rf /x",
    "docker_login_p": "docker login -u u -p Tr0ub4dor reg && docker system prune -af",
    "helm_registry_login": "helm registry login r -u u --password Tr0ub4dor && helm uninstall x",
    "gh_with_token": "echo Tr0ub4dor | gh auth login --with-token && gh repo delete o/r --yes",
    "vault_login_pos": "vault login hunter2xyz && vault kv delete secret/x",
    "curl_u_attached": "curl -uadmin:Tr0ub4dor -X DELETE https://x",
    "cont_inside_secret": "mysql --password=Tr0u\\\nb4dor -e 'drop database x'",
    "escaped_quote": "mysql --password=\"ab\\\"Tr0ub4dor\" -e 'drop database x'",
    "expect_send": "expect -c 'spawn ssh h; expect \"assword:\"; send \"Tr0ub4dor\\r\"; interact' && rm -rf /x",
}


@pytest.mark.parametrize("name", sorted(R3))
def test_r3_secrets_masked_and_flagged(name):
    out = "\n".join(db.lines({"command": R3[name], "tool_name": "Bash"}, ["push·merge"], None))
    assert [s for s in (*SHORT, "b4dor") if s in out] == [] and "⚠ 비밀값 포함 의심" in out


def test_docker_run_port_and_masked_names_stay_readable():
    assert db.scrub("docker run -p 8080:80 img") == "docker run -p 8080:80 img"
    assert db.scrub("mysql --password=abc123x -e x") == "mysql --password=[가림] -e x"


@pytest.mark.parametrize("command", ["make deploy", "npm run release"])
def test_build_tools_force_unknown(command):
    assert db.facts(command)["force"] is None
