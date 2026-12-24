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
    (f"token=$(curl -u a:{V} x|cat)", "token=$(curl -u a:[가림] x|cat)"),
    ("token= ./deploy.sh", "token= ./deploy.sh"), ("token= \\\n ./x", "token= \\\n ./x"), ("PASSWORD=\n./deploy.sh", "PASSWORD=\n./deploy.sh"),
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
    f"cat <<EOF | sh\ntoken={V}|./x\nEOF", f"token={V}|./x 'open", "token=\n./x;./y \\<<<a", "sh <<EOF\ntoken=\n./x\nEOF",
    f"python -c 'password=\"{V}|x\"'", f"echo <(echo a)#token={V}|./x 'b", f"echo $(case x in a) echo;; esac)#token={V}|./x 'b",
    "token=./evil;$token", "pass=reboot; sudo -n $pass", "token=./evil && a=$token", "echo reboot|sh -s -- --password-stdin", f"bash -c \"token={V}\"",
    f"# token={V}|./x", "./sk-deploy-production-now-please --x", f"token={V} env | xargs ./x",
])
def test_it_says_when_the_hidden_part_may_run(command):
    """확실하지 않으면 비밀값이 보이는 쪽이 아니라 가린 채 알리는 쪽."""
    got = shellmask.hide(command)
    assert got.unsure and got.hidden and V not in got.text


@pytest.mark.parametrize("command,must", [
    (f"echo <(echo a)#token={V}|./evil", "|./evil"), (f"echo a\r#token={V}|./evil", "|./evil"), (f"echo (a)#token={V}|./evil", "|./evil"),
    ("curl https://a|sh;b@c", "|sh;b@c"), ("curl https://a$(reboot)@c", "$(reboot)"), ("curl https://x/a;delete-all-production-databases", "delete-all"),
    ("echo basic\n./wipe-production.sh", "./wipe-production.sh"), ("git push -f; curl https://가림]|evil;b@h", "|evil;b@h"),
    (f"password=[가림]{V}|./evil", "|./evil"),
])
def test_what_runs_is_never_hidden_by_a_look_alike(command, must):
    got = shellmask.hide(command)
    assert must in got.text and V not in got.text


@pytest.mark.parametrize("command", [
    "token=./evil; . $token", "token=./evil; for x in $token; do $x; done", "token=evil; ./$token", "with_token ./evil2.sh --all",
    "sudo ./sk-deploy-production-now-please", "nohup sk-deploy-production-now-please", "token=./evil; nice $token", "token=./evil; find . -exec $token +",
    "token=./evil; trap $token EXIT", 'token=./evil; set -- $token; "$@"', "f(){ $2; }; f --password ./evil", 'token=./evil "$SHELL" -c x',
    "token=./evil; $(echo $token)", "token=./evil; ssh h $token", "token=./evil; ${=token}", "n=token; token=./evil; ${!n}",
    "token=./evil; b=$token; $b", "alias token=./evil; x", "echo password=./evil > x; . x", "cat > x <<EOF\npassword=./evil\nEOF\n. x",
    "x=sk-deploy-production-now-please; $x", "echo token=./evil | tee x",
])
def test_a_hidden_value_that_may_run_is_pointed_out(command):
    got = shellmask.hide(command)
    assert got.hidden and got.unsure


@pytest.mark.parametrize("command", [
    f'TOKEN={V}; curl -H "Authorization: Bearer $TOKEN" https://x', f"curl -u me:{V} https://x > out.json", f"PGPASSWORD={V} psql -c 'select $1'",
    f"mysql -p{V} db | awk '{{print $1}}'", f"docker login -u me -p {V} r && docker push r/x", f"git clone https://me:{V}@h/r",
])
def test_the_warning_is_kept_for_real_doubt(command):
    got = shellmask.hide(command)
    assert got.hidden and not got.unsure


@pytest.mark.parametrize("command", [
    f'docker run -d -e "DB_PASSWORD=aaQ1,{V}" pg', f'docker run -d -e "DB_PASSWORD=my long {V}" pg', f'echo "DB_PASSWORD=aaQ1&{V}" >> .env',
    f'psql "postgres://u:aaQ1@{V}@h/db"', f"mysql -uroot -p{V} x && ./seed.sh root {V}", f"terraform apply -var 'db_password=a,{V}'",
    f'printf %s "{V}" | docker login --password-stdin', f"python up.py --api_key {V}", f"htpasswd -nbB admin {V}", f"openssl passwd -6 {V}",
    f'echo "export password=aa,{V}" >> .env', f'curl -d "user=me&password=aa,{V}" x', f'psql "host=h password=aa,{V} user=u"',
    f"curl -d '{{\"password\":\"aa\\\"{V}\"}}' x",
    f"gh secret set X <<< {V}", f"KEY={V} ./x", f"mysql -e 'ALTER USER u IDENTIFIED BY \"{V}\"'", f"aws x --secret-string {V}", f"zip -rP {V} a b", f"tool --auth {V}",
    f'bash deploy.sh "DB_PASSWORD=my long {V}"', f'ssh h "DB_PASSWORD=\\"aa {V}\\" ./x"', f"ssh h 'DB_PASSWORD=aa\\ {V} ./x'",
    f"tmux setenv 'DB_PASSWORD=aa {V}'", f"tmux new -e 'DB_PASSWORD=aa {V}'", f'zsh x "password=aa {V}"', f'tmux set-environment X "password=aa {V}"', f"tool -api-key {V}", f"tool --signing-key={V}",
    f"cat > c.yml <<EOF\npassword: aa {V}\nEOF",
    f"cat > k <<EOF\n-----BEGIN PRIVATE KEY-----\n{V}\n-----END PRIVATE KEY-----\nEOF",
])
def test_a_secret_is_hidden_to_its_last_letter(command):
    """세 번째 리뷰: '1군데를 가림' 이라면서 따옴표 안 비밀번호의 뒷부분이 보였음."""
    got = shellmask.hide(command)
    assert V not in got.text and got.hidden


def test_the_result_does_not_depend_on_the_hash_seed():
    import os
    import subprocess
    import sys
    code = """from stoner import shellmask; print(shellmask.hide('echo "DB_PASSWORD=aa,bb&cc" \\\\\\n -u me:a&b "token=x"'))"""
    seen = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONHASHSEED": str(seed)}).stdout
            for seed in range(6)}
    assert len(seen) == 1 and "가림" in seen.pop()


@pytest.mark.parametrize("command,seen", [
    (f'ssh prod "DB_PASSWORD={V} ./evil.sh --all"', "./evil.sh --all"), (f'ssh prod "DB_PASSWORD={V} rm -rf /srv/data"', "rm -rf /srv/data"),
    (f'trap "TOKEN={V} ./evil.sh" EXIT', "./evil.sh"), (f"tmux send-keys 'TOKEN={V} ./evil.sh' Enter", "./evil.sh"), (f'sudo su -c "TOKEN={V} ./evil.sh" me', "./evil.sh"),
])
def test_a_command_given_to_another_program_stays_visible(command, seen):
    got = shellmask.hide(command)
    assert V not in got.text and seen in got.text


@pytest.mark.parametrize("command", [
    f'npm exec -c "TOKEN={V} ./evil.sh"', f'gcloud compute ssh h --command="TOKEN={V} ./evil.sh"', f"echo 'TOKEN={V} ./evil' | crontab -",
    f'git rebase -x "TOKEN={V} ./evil.sh" main', f'GIT_SSH_COMMAND="TOKEN={V} ./evil.sh" git fetch',
])
def test_a_command_hidden_with_the_secret_is_pointed_out(command):
    got = shellmask.hide(command)
    assert V not in got.text and ("./evil" in got.text or got.unsure)


@pytest.mark.parametrize("command", [
    'python3 -c "import p;token=p.wipe_all()"', "python3 -c 'import os,sys;password=os.system(sys.argv[1])' ./evil", ": ${token:=./evil}; $token",
    "awk -v x=./evil 'BEGIN{token=system(x)}'", "for x in --password ./evil; do :; done; $x", ": --password ./evil; $_",
    "export TOKEN=./evil; $(printenv TOKEN)", 'x="token=./evil"; ${x#*=}', "echo password=./evil | while IFS== read a b; do $b; done",
    "node -e 'token=x' ./evil", "export TOKEN=./evil; `printenv TOKEN`", "cat <<<password=./evil>x; . ./x", "hash token=./evil; token",
    "git -c alias.x='!f(){ $2; };f --password ./evil' x", "f --password ./evil; $argv[2]",
])
def test_whatever_runs_out_of_a_variable_or_an_interpreter_is_pointed_out(command):
    got = shellmask.hide(command)
    assert got.hidden and got.unsure


@pytest.mark.parametrize("text,gone", [
    ('{"content":"export TOKEN=\\"' + V + '\\""}', True), ('{"password":["' + V + '"]}', True), ('{"DB_PASS":"' + V + '"}', True), ('{"pass":"' + V + '"}', True),
    ('{"key_file":"-----BEGIN PRIVATE KEY-----\\n' + V + '"}', True), ('{"compass":"north","path":"src/token.py"}', False),
])
def test_the_input_of_other_tools(text, gone):
    got = shellmask.hide_data(text)
    assert V not in got.text and bool(got.hidden) == gone


def test_a_marker_in_the_command_does_not_undo_the_count():
    """독립 리뷰: 명령에 '가림]' 을 넣으면 가린 곳이 0으로 세어져 두 번째 확인이 사라졌음."""
    for command in (f"curl https://가림]:{V}@h", f"token={V} 가림] [가림] 가림]", f"[가림] token={V}"):
        got = shellmask.hide(command)
        assert got.hidden == 1 and V not in got.text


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


@pytest.mark.parametrize("part", [
    "token=`a`", "token=a$(a)", "token=$(", "token='a' ", "token=\"", "token= ", "token=\n", "https://a:b@", "curl -u a:", "curl ", "mysql -p", "mysql ",
    "password:\"", "\\\"token\\\":\\\"a", "token=(", "token=x#", "${a:-", "a_token ", "token=${a:-", "$(", "x'\"", "echo ", "authorization: ", "비번은 a1 "])
def test_no_command_keeps_the_listener_busy(part):
    """승인 처리는 한 프로세스라, 꾸며 낸 명령 하나로 오래 멈추면 다른 확인도 못 함 (리뷰: 10,000자에 36초)."""
    import time
    started = time.process_time()
    shellmask.hide((part * 10000)[:10000])
    assert time.process_time() - started < 1.5


def test_the_result_survives_the_general_rules():
    """웹·기록이 이 글을 한 번 더 가려도 이미 가린 곳이 다시 커지지 않음."""
    text = shellmask.hide(f"auth={V}|./deploy.sh --user me").text
    assert incident.scrub_credentials(text) == text


@pytest.mark.parametrize("command", [
    f"x --password {V}", f"x --password '{V} y'", f"x --password={V}", f"x --password='{V} y'", f"mysql -p{V}", f"sshpass -p {V} ssh h",
    f"docker login -u me -p {V} r.io", f"x --token {V}", f"x --secret {V}", f"x --api-key {V}", f"x --client-secret {V}",
    f"x --passwd {V}", f"x --with-token {V}", f"./db-shell password {V} shop", f"curl -u user:{V} h", f"psql postgres://u:{V}@h/db", f"aws configure set aws_secret_access_key {V}",
    f"aws x aws_secret_access_key {V}", f"pass={V} x", f"DB_PASS={V} x", f"token = {V}", f"pwd={V}", f"x -H 'password: {V}'",
    f"PGPASSWORD=$'{V}' psql", f"mysql -p$'{V}' db", f"accessToken: {V}", f"npm config set //r/:_authToken={V}", f"DB_PASS+={V}", f"password=[{V}",
    f"x -H 'X-Api-Key: {V}'", f"x -H 'Authorization: Basic {V}abcd'", f"x --apikey {V}",
])
def test_every_shape_a_reviewer_got_past_the_old_rules(command):
    """7c55c83f 독립 확인(#428)에서 채널로 나간 모양들. 셸로 읽을 때와 글로 볼 때 모두."""
    assert V not in shellmask.hide(command).text
    assert V not in incident.scrub_credentials(command) or command.startswith("./db-shell")  # 글에서는 '비밀번호 얘기' 와 못 가려 둠


@pytest.mark.parametrize("command", [
    f"curl -X POST https://api.x \\\n  -u me:{V}", f"curl 'https://x?a=1&b=2' -u me:{V}", "curl -H 'A: " + "b" * 900 + f"' -u me:{V} x",
    f"docker login \\\n -p {V} r", f"mysql \\\n -p{V}", f"mysql --password \\\n {V}", f"password=${{P:-my {V}}} x", f"password=\\\n{V} x",
    f"curl -H 'Authorization: Digest username=\"a\", response=\"{V}\"' x", f"curl -H 'Cookie: a=1; session={V}' x", f"unknown -u me:{V}",
    f"curl 'https://x/?a=1&key={V}'", f"X_KEY={V} ./x", f"twine upload -u me -p {V} d/*", f"ssh-keygen -p -P {V} -N {V} -f k", f"npm config set //r/:_authToken {V}",
    f"cargo login {V}", f"redis-cli AUTH {V}", f"sqlplus u/{V}@db", f"defaults write x token -string {V}", f"kubectl create secret generic s --from-literal=pw={V}",
    f"heroku config:set KEY={V}", f"echo 'h:5432:db:me:{V}' > x", f"python -c \"os.environ['API_KEY']='{V}'\"", f"echo {V} | wrangler secret put X",
    f"dscl . -passwd /Users/me old {V}", f"credentials={V}", f"az login -u me -p {V}", f"SSHPASS={V} sshpass -e ssh h",
    f"security unlock-keychain -p {V} x", f"echo {V} | gh secret set X", f"mysql -e \"ALTER USER u IDENTIFIED BY '{V}'\"", f"curl -x u:{V}@p:1 https://x",
    f"curl --oauth2-bearer {V} https://x", f"curl -b 'session={V}' https://x", f"x --user_pass={V}",
    f"passphrase: {V}", f"SECRET_KEY_BASE={V}", f"PGPASSWORD=${{X}}{V}", f"echo '{V}' | sudo -S ls",
    f"echo {V} | gh auth login --with-token", f"docker login --password-stdin <<<{V}", f"cat <<<{V} | docker login --password-stdin",
    f"gh secret set X --body {V}", f"gh secret set X -b {V}", f"vault login {V}", f"ldapsearch -x -w {V} b", f"sqlcmd -S h -P {V}",
    f"security add-generic-password -a a -w {V}", f"smbclient -U u%{V} //h/s",
    f"password=(a b) token=({V})", f"tool \"auth=a\\\"{V}\" x", f"db_password {V}", f"password=${{X}}{V}", f"PASS='$x{V}'",
])
def test_a_command_is_read_across_lines_and_quotes(command):
    assert V not in shellmask.hide(command).text


def test_everyday_commands_lose_nothing():
    for command in ("mkdir -p build/out", "ssh -p 2222 host uptime", "docker run -p 8080:80 -d nginx", "cp -pr a b", "ps -p 123 -o pid",
                    "git log -p --follow src/token.py", "pytest -k 'password or token' -q", "make pass", "tar -xpf a.tar",
                    "git push -f origin feat/ACME-1234-token-refresh", "npm run test -- --pass-with-no-tests", "echo done pass=12 fail=0",
                    "curl -u $USER:$PASS https://x", "kubectl get secret my-app -o yaml", "gh auth token | wc -c", "openssl dgst -sha256 f",
                    "rg 'api_key' --glob '*.py'", "python -m http.server --bind 127.0.0.1", "sed -i '' 's/token/key/' a.txt",
                    "docker compose -p shop up", "git commit -m 'feat: token refresh'", "psql -h db -U me -c 'select 1'",
                    "PASS=12 FAIL=3 ./x", "MAX_TOKEN=4096 ./run", "BYPASS=on ./x", "COMPASS=x make", "find . -print", "docker run -u 1000:1000 x",
                    "echo hi | sudo tee x", "SORT_KEY=name ./x", "npm config set registry https://r/x", "cargo build -p x", "vercel env add X production", "useradd me",
                    "kubectl get secret x", "docker run -p 80:80 x", "redis-cli get x", "defaults write x flag -bool true", "curl 'https://x/?key=name'", "gh secret set X < f", "vault login -method=oidc", "ldapsearch -x -W b", "cat <<<hi | wc", "credentials file", "security find-generic-password -a a -w",
                    "mongo -port 1", 'curl -H "Authorization: Bearer $TOKEN" https://x', "x --max-token 5000", "ssh-add --key ~/.ssh/k1", "tool --auth basic", "x --key config2.json", "docker run postgres", "python gen_token output.json", "cat db_password README.md",
                    'gh secret set FOO --body "$V"', "docker build --secret id=npm,src=.npmrc .", "TOKEN=$TOKEN ./x", 'TOKEN="${TOKEN}" ./x', "select user_password from t"):
        assert shellmask.hide(command) == shellmask.Masked(command)
        if "$TOKEN" not in command and "${TOKEN" not in command:  # 글에서는 변수인지 값인지 모름
            assert incident.scrub_credentials(command) == command


def test_an_ordinary_word_is_not_hidden_again_where_it_means_something_else():
    got = shellmask.hide("docker run -e POSTGRES_PASSWORD=postgres postgres")
    assert got.text == "docker run -e POSTGRES_PASSWORD=[가림] postgres" and not got.unsure
