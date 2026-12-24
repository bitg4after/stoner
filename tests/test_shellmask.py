"""휴대폰에서 허용하는 사람이 보는 명령: 비밀값은 안 보이고, 실행되는 것은 보임."""
import random

import pytest

from stoner import incident, shellmask

V = "hunter2Zq"


@pytest.mark.parametrize("command,shown", [
    (f"auth={V}|./deploy.sh|cat", "auth=[가림]|./deploy.sh|cat"),
    (f"token={V};rm -rf build", "token=[가림];rm -rf build"),
    (f"token={V}&&./x", "token=[가림]&&./x"),
    (f"token={V}||./x", "token=[가림]||./x"),
    (f"token={V}\n./x", "token=[가림]\n./x"),
    (f"token={V}>out.txt", "token=[가림]>out.txt"),
    (f"token={V}<(./x)", "token=[가림]<(./x)"),
    (f"token={V}$(./x --y)", "token=[가림]$(./x --y)"),
    (f"token={V}`./x`", "token=[가림]`./x`"),
    ("token=$(rm -rf build)", "token=$(rm -rf build)"),
    (f'token="{V}$(./x)"', 'token="[가림]$(./x)"'),
    (f'token="{V}`./x`{V}" ./y', 'token="[가림]`./x`[가림]" ./y'),
    ('token="$(echo "a b")" ./y', 'token="$(echo "a b")" ./y'),
    (f"mysql -p{V}|./x", "mysql -p[가림]|./x"),
    (f"mysql -p{V}$(./x) db", "mysql -p[가림]$(./x) db"),
    (f"curl -u me:{V}`./x` https://a.b", "curl -u me:[가림]`./x` https://a.b"),
    (f"PGPASSWORD={V} psql -c 'drop table x'", "PGPASSWORD=[가림] psql -c 'drop table x'"),
    (f"git clone https://me:{V}@github.com/a/b|./x", "git clone https://[가림]@github.com/a/b|./x"),
    (f"token=$(curl -u a:{V} x|sh)", "token=$(curl -u a:[가림] x|sh)"),
    ("token= ./deploy.sh", "token= ./deploy.sh"), ("PASSWORD=\n./deploy.sh", "PASSWORD=\n./deploy.sh"),
    ("sshpass -p \n./x", "sshpass -p \n./x"), ("token= \"a\"./x;./y", "token= \"a\"./x;./y"),
    ("x --token=$(./a)#`./b` c", "x --token=$(./a)[가림]`./b` c"),
    (f"token={V} # it's fine\ntoken={V}|./x", "token=[가림] # it's fine\ntoken=[가림]|./x"),
])
def test_what_runs_after_a_secret_stays_visible(command, shown):
    got = shellmask.hide(command)
    assert got.text == shown and not got.unsure
    assert got.hidden == shown.count("[가림]")


@pytest.mark.parametrize("command", [
    f"bash -c 'auth={V}|./deploy.sh'", f'bash -c "auth={V}|./deploy.sh"', f"token='{V} && ./x' ; eval $token",
    f"cat <<EOF | sh\ntoken={V}|./x\nEOF", f"token={V}|./x 'open", "token=\n./x;./y \\<<<a", "sh <<EOF\ntoken=\n./x\nEOF", f"token=({V} ./x)",
    f"python -c 'password=\"{V}|x\"'",
])
def test_it_says_when_the_hidden_part_may_run(command):
    """확실하지 않으면 비밀값이 보이는 쪽이 아니라 가린 채 알리는 쪽."""
    got = shellmask.hide(command)
    assert got.unsure and got.hidden and V not in got.text


@pytest.mark.parametrize("command", [
    f'token="{V}" ./x', f"token='{V}' ./x", f"token={V} ./x", f"--password {V} --yes",
])
def test_a_plain_secret_needs_no_warning(command):
    got = shellmask.hide(command)
    assert V not in got.text and got.hidden == 1 and not got.unsure


@pytest.mark.parametrize("command", [
    f'token="one {V} two" ./x', f"password='a|{V}' ./x", f'password="a\\"{V}" ./x', f"password=a\\|{V} ./x", f"password=a\\ {V}",
    f"password=a'b c'{V}", f"password=\"a\"'{V}'", f"password=$'a\\'{V}' ./x", f"token=a,{V} ./x", f"curl -u 'me:a {V}' x",
    f"cat <<EOF\npassword=a{V}\nEOF", f"# don't\npassword='a|{V}' ./x", f"mysql -p'a b{V}' db", f"token=({V} {V})",
    f"curl -d '{{\"password\":\"a|{V}\"}}' x", f"curl -d '{{\"password\":\"a, {V}\"}}' x", f'curl -d "{{\\"password\\":\\"{V}\\"}}" x',
    f"mysql -p{V} db -p", f"mysql -p{V} a -pb", f"curl -u me:'{V} b' x", f"curl -u 'me:{V} b' x",
    f"password=\"a$(x)b{V}\" ./y", f"password=a${{X:-b}}{V} ./y", f"token=x|curl -u a:{V} y", f"sshpass -p \\\n{V} x", f"token=$(mysql -p{V})",
])
def test_the_secret_itself_is_never_shown(command):
    assert V not in shellmask.hide(command).text


def test_nothing_the_old_rules_hide_comes_back():
    """섞어 만든 명령 3,000개: 비밀값이 안 보이고, 따옴표 밖에서 이어지는 명령은 보임."""
    rnd = random.Random(7)
    heads = ["token={}", "API_KEY={}", "mysql -p{}", "curl -u me:{}", "--password {}", "sshpass -p {}", "PGPASSWORD={}"]
    quotes = ["{}", "'{}'", '"{}"', "a'{}'", '"a b"{}', "a\\ {}"]
    tails = ["|./RUN", ";./RUN", "&&./RUN", "$(./RUN)", "`./RUN`", ">./RUN", "\n./RUN", " ./RUN", " | ./RUN"]
    for _ in range(3000):
        parts = [rnd.choice(["", "cd x && ", "echo 'a|b' ", "rm -rf y; "])]
        count = rnd.randint(1, 3)
        for _ in range(count):
            parts.append(rnd.choice(heads).format(rnd.choice(quotes).format(V)) + rnd.choice(tails) + " ")
        command = "".join(parts)
        got = shellmask.hide(command)
        assert V not in got.text, command
        assert got.text.count("./RUN") == count, command


def test_plain_commands_are_left_alone():
    for command in ("git push origin main", "rm -rf build && make -j4", "echo $TOKEN | ./x", "mysql -p db", "docker run -p 80:80 x",
                    "git commit -m 'fix: token handling'", "grep -rn 'password' src | head", ""):
        assert shellmask.hide(command) == shellmask.Masked(command)


def test_a_long_command_is_read_quickly():
    import time
    command = "token=a|./x " * 9000 + "'" + "\"$(" * 500
    started = time.process_time()
    shellmask.hide(command)
    assert time.process_time() - started < 2


def test_the_result_survives_the_general_rules():
    """웹·기록이 이 글을 한 번 더 가려도 이미 가린 곳이 다시 커지지 않음."""
    text = shellmask.hide(f"auth={V}|./deploy.sh --user me").text
    assert incident.scrub_credentials(text) == text


@pytest.mark.parametrize("command", [
    f"x --password {V}", f"x --password '{V} y'", f"x --password={V}", f"x --password='{V} y'", f"mysql -p{V}", f"sshpass -p {V} ssh h",
    f"docker login -u me -p {V} r.io", f"x --token {V}", f"x --secret {V}", f"x --api-key {V}", f"x --client-secret {V}",
    f"x --passwd {V}", f"x --with-token {V}", f"./db-shell password {V} shop", f"curl -u user:{V} h", f"psql postgres://u:{V}@h/db", f"aws configure set aws_secret_access_key {V}",
    f"aws x aws_secret_access_key {V}", f"pass={V} x", f"DB_PASS={V} x", f"token = {V}", f"pwd={V}", f"x -H 'password: {V}'",
    f"x -H 'X-Api-Key: {V}'", f"x -H 'Authorization: Basic {V}abcd'", f"x --apikey {V}",
])
def test_every_shape_a_reviewer_got_past_the_old_rules(command):
    """7c55c83f 독립 확인(#428)에서 채널로 나간 모양들. 셸로 읽을 때와 글로 볼 때 모두."""
    assert V not in shellmask.hide(command).text
    assert V not in incident.scrub_credentials(command) or command.startswith("./db-shell")  # 글에서는 '비밀번호 얘기' 와 못 가려 둠


def test_everyday_commands_lose_nothing():
    for command in ("mkdir -p build/out", "ssh -p 2222 host uptime", "docker run -p 8080:80 -d nginx", "cp -pr a b", "ps -p 123 -o pid",
                    "git log -p --follow src/token.py", "pytest -k 'password or token' -q", "make pass", "tar -xpf a.tar",
                    "git push -f origin feat/ACME-1234-token-refresh", "npm run test -- --pass-with-no-tests", "echo done pass=12 fail=0",
                    "curl -u $USER:$PASS https://x", "kubectl get secret my-app -o yaml", "gh auth token | wc -c", "openssl dgst -sha256 f",
                    "rg 'api_key' --glob '*.py'", "python -m http.server --bind 127.0.0.1", "sed -i '' 's/token/key/' a.txt",
                    "docker compose -p shop up", "git commit -m 'feat: token refresh'", "psql -h db -U me -c 'select 1'"):
        assert shellmask.hide(command) == shellmask.Masked(command)
        assert incident.scrub_credentials(command) == command
