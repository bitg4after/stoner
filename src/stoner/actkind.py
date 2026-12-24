"""권한 확인이 무슨 종류의 일인지: 명령을 낱말로 나눠(shellscan.parse) 종류별 표로 판정.

쓰는 곳은 '버튼을 바로 보낼지, dispatcher 를 거칠지'와 글에 붙이는 한 줄뿐. remote.DANGER 와 다름:
DANGER 에 걸리면 내용을 가리고 버튼도 달지 않지만, 여기서 걸린 것은 dispatcher 를 거칠 뿐 버튼은 그대로 달림
(npm install·curl -X POST 를 밖에서 허용할 수 없게 되지 않게).

- kinds: 표에서 위험으로 적힌 종류 (여럿일 수 있음)
- known: 모든 부분을 표에서 찾음. False 면 '알아보지 못함' 이라고 적음 — 안전하다는 말이 아님
표에 없는 것을 안전으로 보지 않음. 모르는 명령은 이름·인자의 낱말(deploy·order …)만 한 번 더 봄.
- runs: 스크립트·코드 실행. 무엇을 실행하는지만 말함 (그 안의 동작은 보지 않으므로 안전하다는 말이 아님)
- over: 겹침이나 단계 수가 상한을 넘어 끝까지 보지 못함 → 부르는 쪽이 dispatcher 를 거치게 함. 명령은 작업 세션이 쓰는 글이고
  판정은 listen 관리 스레드에서 돌므로, 어떤 글이 와도 정한 만큼만 일함
완전한 판정이 아님: 스크립트 파일 안의 동작, 별칭·PATH 로 바꿔치기한 이름은 보지 않음."""
import fnmatch
import os
import re
import stat
from dataclasses import dataclass, field

DELETE, DEPLOY, SEND, SECRET = "삭제·덮어쓰기", "배포·게시", "밖으로 보내기", "비밀값 읽기"
CONFIG, HISTORY, INSTALL = "설정·자동 실행 파일", "git 기록 바꾸기", "프로그램 설치"
SYSTEM, REMOTE, FETCHED, MONEY = "권한·시스템 설정", "원격 서버 실행", "받은 코드 실행", "결제·거래"
KINDS = (DELETE, DEPLOY, SEND, SECRET, CONFIG, HISTORY, INSTALL, SYSTEM, REMOTE, FETCHED, MONEY)
EN = {
    DELETE: "deletes or overwrites", DEPLOY: "deploy or publish", SEND: "sends data out", SECRET: "reads secrets",
    CONFIG: "config or autorun files", HISTORY: "rewrites git history", INSTALL: "installs software",
    SYSTEM: "permissions or system settings", REMOTE: "runs on a remote server", FETCHED: "runs downloaded code",
    MONEY: "payment or trading",
}
INSIDE, OUTSIDE, CODE, FILE = "스크립트 실행: {names}", "⚠️ 작업 폴더 밖 스크립트 실행: {names}", "명령에 적힌 코드 실행: {names}", "⚠️ 작업 폴더 밖 파일 쓰기: {names}"
EN |= {INSIDE: "Runs a script: {names}", OUTSIDE: "⚠️ Runs a script outside the work folder: {names}", CODE: "Runs code written in the command: {names}",
       FILE: "⚠️ Writes a file outside the work folder: {names}"}
OK, UNKNOWN = "ok", "?"  # 표의 값: 알려진 보통 일 · 모름
MAX_DEPTH = 5       # 명령 속의 명령 (bash -c · xargs · find -exec …)
MAX_STEPS = 20_000  # 명령 하나에 쓰는 일의 양: 낱말 하나·읽은 글 50자·스크립트 경로 확인 1/10 마다 하나
FILL_MAX = 4_000    # 변수를 채운 낱말의 길이 (a=$a$a 를 되풀이하면 끝없이 커짐)


class _TooMuch(Exception):
    pass


@dataclass
class Verdict:
    kinds: list = field(default_factory=list)
    known: bool = True
    runs: list = field(default_factory=list)  # (INSIDE·OUTSIDE·CODE·FILE, 이름)
    over: bool = False
    steps: int = 0

    def spend(self, steps: int) -> None:
        self.steps += steps
        if self.steps > MAX_STEPS:
            raise _TooMuch

    def ran(self, where: str, name: str) -> None:
        if (where, name) not in self.runs:
            self.runs.append((where, name))

    def add(self, *found) -> None:
        for kind in found:
            if kind == UNKNOWN:
                self.known = False
            elif kind != OK and kind not in self.kinds:
                self.kinds.append(kind)


def _table(**groups) -> dict:
    """{종류: "낱말 낱말 …"} → {낱말: 종류}. 두 낱말짜리 하위 명령은 pr+merge 처럼 + 로 이음."""
    names = {"ok": OK, "delete": DELETE, "deploy": DEPLOY, "send": SEND, "secret": SECRET, "config": CONFIG, "history": HISTORY,
             "install": INSTALL, "system": SYSTEM, "remote": REMOTE, "fetched": FETCHED, "money": MONEY, "unknown": UNKNOWN}
    return {w.replace("+", " "): names[g] for g, words in groups.items() for w in words.split()}


# ---------- 파일 경로 ----------

_HOME = re.compile(r"^(?:\$HOME|\$\{HOME\}|/Users/[^/]+|/home/[^/]+|/root|/var/root)(?=/|$)")
_SECRET_PATH = re.compile(
    r"^~/(?:\.ssh|\.aws|\.gnupg|\.azure|\.kube|\.stoner|\.password-store|\.config/(?:gcloud|gh|stoner|op|hub|rclone)|"
    r"Library/(?:Keychains|Cookies|Application Support/(?:Google/Chrome|Firefox|BraveSoftware|com\.apple\.TCC)))(?:/|$)"
    r"|^~/\.(?:claude\.json|codex/auth\.json|claude/\.credentials\.json|docker/config\.json|cargo/credentials(?:\.toml)?|"
    r"terraform\.d/credentials\S*|boto|s3cfg)$"
    r"|(?:^|/)(?:\.npmrc|\.yarnrc\.yml|\.netrc|_netrc|\.pgpass|\.my\.cnf|\.mylogin\.cnf|\.pypirc|\.git-credentials|\.htpasswd|\.vault-token|"
    r"\.dockercfg|kubeconfig|terraform\.tfstate(?:\.backup)?|\w*\.tfvars|id_(?:rsa|dsa|ecdsa|ed25519)|"
    r"\.env(?:rc)?(?:\.(?!example$|sample$|template$|dist$)[\w.-]+)?|\.\w*_history|credentials(?:\.\w+)?|secrets?\.(?:ya?ml|json|toml|env|txt))$"
    r"|\.(?:pem|p12|pfx|kdbx|keystore|jks|ppk)$"
    r"|^/etc/(?:shadow|gshadow|sudoers|master\.passwd)", re.I)
_CONFIG_PATH = re.compile(
    r"^~/\.(?:zshrc|zshenv|zprofile|zlogin|zlogout|bashrc|bash_profile|bash_login|bash_logout|profile|inputrc|gitconfig|vimrc|"
    r"tmux\.conf|npmrc|mcp\.json|claude\.json|condarc|pythonrc|config/(?:fish|git|gh|stoner|nvim|systemd|autostart)(?:/|$)|"
    r"(?:ssh|claude|codex|stoner|cursor|gnupg|aws|kube|docker|oh-my-zsh)(?:/|$))"
    r"|^~/Library/(?:LaunchAgents|Preferences|Services)(?:/|$)"
    r"|(?:^|/)\.git/(?:hooks/|config$|info/)|(?:^|/)\.(?:husky|githooks|circleci|buildkite)/|(?:^|/)\.github/(?:workflows|actions)/"
    r"|(?:^|/)(?:\.gitlab-ci\.yml|Jenkinsfile|azure-pipelines\.yml|\.pre-commit-config\.yaml|\.envrc|\.mcp\.json|"
    r"\.vscode/(?:tasks|settings)\.json|\.claude/(?:settings(?:\.local)?\.json|hooks/\S+))$")
_SYSTEM_PATH = re.compile(r"^/$|^/(?:etc|System|Library|usr|bin|sbin|boot|opt|lib|Applications|private/etc|var/(?!folders/|tmp/)|"
                          r"private/var/(?!folders/|tmp/))(?:/|$|(?<=/))")
_TEMP = re.compile(r"^(?:(?:/private)?/tmp|(?:/private)?/var/(?:folders|tmp)|\$\{?TMPDIR\}?)(?:/|$)")
_SECRET_VAR = re.compile(r"\$\{?(?:\w*_)?(?:KEY|TOKEN|SECRET|PASS|PASSWD|PASSWORD|CREDENTIALS?|AUTH|PAT|DSN|COOKIE)(?:_\w*)?\b"
                         r"|\$\{?(?:DATABASE|REDIS|MONGO\w*|POSTGRES\w*)_UR[IL]\b", re.I)


def _path(raw: str, cwd: str | None) -> str:
    """비교용 경로: 홈은 ~, 상대 경로는 cwd 를 붙여 . · .. 를 정리."""
    raw = _HOME.sub("~", raw)
    if cwd and raw[:1] not in ("/", "~", "$", ""):
        raw = os.path.join(cwd, raw)
    if raw[:1] in ("/", "~"):
        raw = os.path.normpath(raw)
    return _HOME.sub("~", raw)


def reads(raw: str, cwd: str | None) -> str:
    return SECRET if _SECRET_PATH.search(_path(raw, cwd)) else OK


def writes(raw: str, cwd: str | None) -> str:
    """이 파일을 쓰는 것의 종류."""
    path = _path(raw, cwd)
    if raw.startswith("/dev/") or _TEMP.match(path):
        return OK
    if _CONFIG_PATH.search(path):
        return CONFIG
    if _SECRET_PATH.search(path):
        return SECRET
    if _SYSTEM_PATH.match(path):
        return SYSTEM
    return UNKNOWN if "$" in path else OK


# ---------- 이름만으로 아는 명령 ----------

SIMPLE = _table(
    # 읽기 · 글자 다루기 · 셸 문법
    ok="ls cat head tail wc grep egrep fgrep zgrep rg ag ack pwd echo printf which whereis type file stat du df sort uniq cut tr diff "
       "cmp comm jq yq date cal whoami id groups uname hostname basename dirname realpath readlink test [ [[ ]] true false sleep tree less more "
       "column nl shasum sha1sum sha256sum md5 md5sum cksum ps pgrep lsof seq paste join fold fmt expand unexpand rev tac xxd od hexdump "
       "strings tput clear uptime vm_stat iostat top htop sw_vers system_profiler man help ping dig nslookup host traceroute whois "
       "bat eza exa fd delta tokei cloc scc hyperfine shellcheck shfmt hadolint yamllint markdownlint ffprobe identify mediainfo "
       "for in select case esac done fi } : break continue return exit cd pushd popd dirs local declare typeset readonly unset shift "
       "read mapfile readarray getopts shopt umask alias unalias hash ulimit trap wait jobs fg bg disown let function "
       "mkdir touch zip gzip gunzip bzip2 xz zstd split patch",
    delete="rm rmdir unlink shred srm trash trash-put dropdb wipefs mkfs",
    deploy="twine flyway liquibase cap capistrano gh-pages surge skaffold argocd fluxctl flux nomad kamal eb sam copilot",
    send="sftp ftp nc ncat netcat socat telnet mail mailx mutt msmtp sendmail swaks ngrok localtunnel lt bore croc wormhole rclone gsutil "
         "s3cmd s4cmd azcopy transfer slack-cli telegram-send",
    secret="history fc pass op bw vault keyring sops age",
    system="sudo doas su chmod chown chgrp chflags launchctl systemctl service crontab at security dscl csrutil spctl nvram "
           "networksetup systemsetup scutil diskutil hdiutil mount umount iptables pfctl ufw route ifconfig softwareupdate kextload "
           "passwd chpasswd useradd userdel usermod visudo tccutil shutdown reboot halt poweroff kill pkill killall chsh",
    remote="ssh mosh ansible pdsh pssh fab",
    install="npx uvx bunx pipx mas port apt apt-get yum dnf apk pacman snap installer gem cpan luarocks conda mamba asdf mise rustup nvm",
    money="stripe",
)
# 개발 도구: 시험·형식·빌드 (프로젝트 코드를 돌리지만 흔한 일)
DEV = set("""pytest tox nox ruff black isort flake8 pylint mypy pyright bandit coverage pre-commit tsc tsc-watch eslint prettier biome vitest jest mocha
ava playwright cypress vite webpack rollup esbuild turbo nx next nuxt astro svelte-check storybook stylelint oxlint knip cmake ninja meson gcc g++
clang clang-format clang-tidy rustc rustfmt gofmt golangci-lint staticcheck javac ktlint swiftlint swiftformat xcodebuild rspec rubocop phpunit
protoc buf sqlfluff djlint hatchling tauri""".split())
_DEPLOY_WORDS = {"deploy", "deploys", "deployment", "release", "releases", "publish", "promote", "rollback", "rollout", "ship", "prod", "production",
                 "provision", "destroy", "teardown", "배포", "릴리스"}
_MONEY_WORDS = {"order", "orders", "buy", "sell", "trade", "trades", "trading", "pay", "payment", "payments", "payout", "payouts", "refund", "refunds",
                "withdraw", "withdrawal", "deposit", "charge", "charges", "transfer", "invoice", "checkout", "매수", "매도", "주문", "출금", "송금",
                "결제", "환불"}
_DELETE_WORDS = {"delete", "purge", "wipe", "drop", "flushall", "flushdb", "삭제"}
_SEND_WORDS = {"upload", "send", "tweet", "notify", "webhook", "전송", "발송"}


def _words(text: str) -> list[str]:
    """place_order.py · deployProd · db:migrate → 낱말."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [w for w in re.split(r"[^0-9A-Za-z가-힣]+", text.lower()) if w]


def _by_words(texts) -> list[str]:
    found = {w for x in texts for w in _words(x)}
    return [kind for kind, words in ((DEPLOY, _DEPLOY_WORDS), (MONEY, _MONEY_WORDS), (DELETE, _DELETE_WORDS), (SEND, _SEND_WORDS)) if found & words]


def _named(args: list[str]) -> list[str]:
    """일의 이름일 수 있는 앞쪽 짧은 인자 (글·경로는 뺌)."""
    return [a for a in args[:4] if len(a) < 40 and not re.search(r"[\s/$=]", a)]


def _task(tool: str, name: str, ctx) -> list[str]:
    """프로젝트가 이름 붙인 일 (make 대상·npm run 이름): 이름을 말함. 이름으로 위험한 것은 그 종류."""
    ctx.verdict.ran(INSIDE, f"{tool} {name}")
    return _by_words([name]) or [OK]


# ---------- 하위 명령이 있는 프로그램: (값을 받는 앞 옵션, 하위 명령 표, 표에 없는 하위 명령) ----------

_K8S_OPTS = "-n --namespace --context --kubeconfig --cluster --user -s --server --kube-context"
SUBS = {
    "kubectl": (_K8S_OPTS, _table(
        ok="get describe logs top version explain diff api-resources api-versions cluster-info wait auth+can-i config+get-contexts "
           "config+current-context rollout+status rollout+history kustomize",
        deploy="apply create replace patch scale autoscale set edit rollout expose run annotate label taint cordon uncordon drain",
        delete="delete", remote="exec attach debug", send="cp port-forward proxy", secret="config+view", config="config"), UNKNOWN),
    "helm": (_K8S_OPTS, _table(ok="list ls template lint status get show search dependency repo+list repo+update version history diff env",
                               deploy="install upgrade rollback push", delete="uninstall delete"), UNKNOWN),
    "terraform": ("", _table(ok="plan validate fmt init show version providers graph state+list state+show get test workspace+list workspace+show",
                             deploy="apply import taint untaint state", delete="destroy workspace+delete state+rm", secret="output login"), UNKNOWN),
    "pulumi": ("-C --cwd -s --stack", _table(ok="preview about version stack+ls whoami", deploy="up update import refresh", delete="destroy",
                                             secret="config stack"), UNKNOWN),
    "cdk": ("", _table(ok="synth diff ls list doctor", deploy="deploy bootstrap", delete="destroy"), UNKNOWN),
    "docker": ("--context -H --host -c", _table(
        ok="ps images logs inspect build version info stats top events diff port history search pull create start restart pause unpause tag wait "
           "network+ls network+inspect network+create volume+ls volume+inspect volume+create image+ls image+inspect image+history image+build "
           "container+ls container+logs container+inspect buildx+build buildx+ls context+ls system+df system+info "
           "compose+ps compose+logs compose+build compose+config compose+up compose+start compose+stop compose+restart compose+pull compose+ls "
           "compose+images compose+top stop",
        deploy="push image+push compose+push stack service swarm", delete="rm rmi prune system+prune volume+rm volume+prune image+rm image+prune container+rm "
        "container+prune network+rm network+prune builder+prune compose+rm compose+down", secret="login", system="kill compose+kill"), UNKNOWN),
    "aws": ("--profile --region --output --endpoint-url", {}, UNKNOWN),
    "npm": ("--prefix -w --workspace -C --cwd --dir --filter -F", _table(
        ok="test t ls list outdated view info show audit why explain pack ci prune dedupe root bin fund doctor ping  help search licenses "
           "config+get config+list store+path rebuild",
        deploy="publish unpublish deprecate dist-tag owner access version", secret="login adduser token whoami", config="config set",
        fetched="exec x dlx create init", delete="uninstall remove rm un cache"), UNKNOWN),
    "pip": ("--python", _table(ok="list show freeze check debug help index inspect wheel hash cache", delete="uninstall"), UNKNOWN),
    "uv": ("--directory --project --config-file", _table(
        ok="sync lock tree venv build version python+list python+find python+pin pip+list pip+show pip+freeze pip+check pip+tree pip+compile pip+sync export "
           "init format help cache+dir tool+list",
        deploy="publish", install="add tool python pip+install", delete="remove cache pip+uninstall", system="self"), UNKNOWN),
    "poetry": ("-C --directory", _table(ok="install lock show check build env version update shell sync", deploy="publish", install="add self",
                                        delete="remove cache", config="config"), UNKNOWN),
    "cargo": ("-C --manifest-path --config -Z", _table(
        ok="build b test t check c clippy fmt run r doc d tree metadata bench update clean nextest miri expand version help search fetch vendor fix audit deny "
           "llvm-cov machete outdated tauri generate-lockfile locate-project pkgid init new",
        deploy="publish yank", secret="login logout owner", install="install add binstall", delete="remove uninstall"), UNKNOWN),
    "go": ("-C", _table(ok="build test vet fmt list run version env doc mod generate tool clean work fix", install="install get"), UNKNOWN),
    "brew": ("", _table(ok="list ls info search outdated deps uses leaves config doctor home desc log cat formulae casks --version --prefix --cellar "
                           "services+list services+info",
                        install="install upgrade reinstall tap bundle update", delete="uninstall remove rm cleanup autoremove untap", system="services link unlink pin"),
             UNKNOWN),
    "gh": ("-R --repo --hostname", _table(
        ok="pr+view pr+list pr+checks pr+diff pr+status pr+checkout run+view run+list run+watch run+download issue+view issue+list issue+status repo+view repo+list "
           "repo+clone release+view release+list release+download search auth+status workflow+view workflow+list gist+view gist+list label+list cache+list "
           "ruleset status browse help version secret+list variable+list variable+get project+list project+view",
        deploy="pr+merge release workflow run", send="pr issue gist label repo project discussion", secret="secret auth variable ssh-key gpg-key",
        delete="repo+delete repo+archive cache", system="api", install="extension", config="config alias"), UNKNOWN),
    "vercel": ("--token -t --scope -S --cwd", _table(ok="ls list inspect logs whoami dev build help domains+ls env+ls project+ls link", delete="rm remove", secret="env login"),
               DEPLOY),
    "fly": ("-a --app -c --config", _table(ok="status logs list info version apps+list releases checks doctor", secret="secrets auth", delete="destroy apps",
                                           remote="ssh sftp console"), DEPLOY),
    "netlify": ("", _table(ok="status dev build watch open sites+list", secret="env login", delete="sites"), DEPLOY),
    "firebase": ("-P --project", _table(ok="emulators serve list projects+list help", secret="login"), DEPLOY),
    "wrangler": ("--env -e --config -c", _table(ok="dev tail whoami types build", secret="secret login", delete="delete"), DEPLOY),
    "heroku": ("-a --app", _table(ok="logs ps apps releases status", secret="config auth login", remote="run ps+exec", delete="apps+destroy"), DEPLOY),
    "serverless": ("", _table(ok="package print offline info logs", delete="remove"), DEPLOY),
    "railway": ("", _table(ok="status logs whoami list", secret="variables login"), DEPLOY),
    "supabase": ("", _table(ok="start stop status gen test migration+list migration+new db+diff db+lint projects+list", secret="secrets login", delete="db+reset"),
                 DEPLOY),
    "ansible-playbook": ("", {}, DEPLOY),
    "stoner": ("", _table(
        ok="status inbox log search query report scan who doctor top explain pending send ack memo tag goal task usage close move deliver sync gc clean "
           "watchdog hook-wait hook-notify hook-decide tutorial practice bug summary config version run+list run+status",
        system="config+set config+unset config+approve run remote install uninstall update guard remove setup role listen grant import", send="net"), UNKNOWN),
    "cmux": ("", _table(ok="read-screen identify list-surfaces list-workspaces tree ping", system="send send-key close-surface close-workspace"), UNKNOWN),
    "tmux": ("-L -S -f", _table(ok="ls list-sessions list-windows list-panes capture-pane display-message has-session", system="send-keys kill-session kill-server "
                                "kill-window kill-pane"), UNKNOWN),
    "redis-cli": ("-h -p -a -n -u", _table(ok="get keys scan info ping ttl llen lrange hgetall hget smembers dbsize type exists",
                                           delete="flushall flushdb del unlink set hset", system="config shutdown"), UNKNOWN),
    "launchctl": ("", _table(ok="list print blame print-disabled dumpstate version help"), SYSTEM),
    "systemctl": ("", _table(ok="status list-units list-unit-files show is-active is-enabled cat"), SYSTEM),
    "defaults": ("", _table(ok="read read-type domains find", system="write delete import"), UNKNOWN),
    "pmset": ("", _table(ok="-g"), SYSTEM),
    "sysctl": ("", _table(system="-w"), OK),
    "xattr": ("", _table(system="-d -c -w -r -cr -dr -rd -rc"), OK),
    "mvn": ("-f -P", _table(ok="test compile package verify clean validate install dependency:tree", deploy="deploy release:perform"), UNKNOWN),
    "git-lfs": ("", _table(ok="ls-files status pull fetch track", deploy="push"), UNKNOWN),
}
SAME = {"tofu": "terraform", "terragrunt": "terraform", "pip3": "pip", "flyctl": "fly", "sls": "serverless", "podman": "docker",
        "nerdctl": "docker", "oc": "kubectl", "k": "kubectl", "ntl": "netlify", "pdm": "poetry", "hatch": "poetry", "gradle": "gradlew", "vc": "vercel"}
_DRY = {"kubectl", "helm", "npm", "cargo", "poetry", "uv", "pip"}  # --dry-run 이면 아무것도 바꾸지 않는 것

GIT = _table(
    ok="status log diff show rev-parse ls-files ls-tree ls-remote blame annotate grep describe fetch rev-list merge-base merge-tree show-ref show-branch "
       "for-each-ref cat-file shortlog name-rev diff-tree diff-index diff-files range-diff cherry count-objects var whatchanged help version check-ignore "
       "check-attr check-ref-format verify-commit verify-tag fsck archive bisect notes add init clone mv pull am apply cherry-pick revert format-patch "
       "sparse-checkout commit-graph maintenance stripspace interpret-trailers write-tree hash-object symbolic-ref bundle stage --version --help",
    history="filter-branch filter-repo replace prune update-ref rebase", delete="clean rm restore", deploy="push merge",
    send="send-email request-pull", secret="credential credential-osxkeychain", system="daemon")


def _split(args: list[str], valued: str = "") -> tuple[list[str], list[str]]:
    """(위치 인자, 옵션). valued: 뒤 낱말을 값으로 받는 옵션들."""
    takes, words, opts, skip = set(valued.split()), [], [], False
    for a in args:
        if skip:
            skip = False
        elif a.startswith("-") and a != "-":
            opts.append(a)
            skip = a in takes
        else:
            words.append(a)
    return words, opts


def _lookup(table: dict, words: list[str]) -> str | None:
    for n in (3, 2, 1):
        if len(words) >= n and (hit := table.get(" ".join(words[:n]))):
            return hit
    return None


def _sub(name: str, args: list[str]) -> list[str]:
    valued, table, other = SUBS[name]
    words, opts = _split(args, valued)
    if not words and (not args or set(args) & {"--version", "-V", "-v", "--help", "-h"}) and other != DEPLOY:
        return [OK]
    if set(opts) & {"--version", "--help", "-h"}:
        return [OK]
    if name in _DRY and any(o in ("--dry-run", "--dry-run=client", "--dry-run=server", "--dry-run=true") for o in opts):
        return [OK]
    hit = _lookup(table, words) or next((table[o] for o in opts if o in table), None)
    if hit is None:  # 모르는 앞 옵션의 값을 하위 명령으로 읽었을 수 있음 → 뒤에 위험한 하위 명령이 있으면 그것
        hit = next((table[w] for w in words[1:4] if table.get(w, OK) not in (OK, UNKNOWN)), None)
    return [hit or other]


# ---------- 프로그램마다 따로 보는 것 ----------

def _git(args: list[str], ctx) -> list[str]:
    out, i = [], 0
    while i < len(args) and args[i].startswith("-") and args[i] not in ("--version", "--help"):
        if args[i] == "-c" and i + 1 < len(args) and not re.match(r"(?i)(?:user\.|color\.|advice\.|log\.|init\.|core\.(?:quotepath|abbrev)|commit\.gpgsign)", args[i + 1]):
            out.append(CONFIG)  # 설정으로 다른 프로그램을 실행하게 할 수 있음 (core.sshCommand·core.hooksPath)
            value = args[i + 1].partition("=")[2]
            if args[i + 1].lower().startswith("alias.") and value.startswith("!"):
                ctx.nested(value[1:])
        if args[i].startswith(("--config-env", "--exec-path=")):
            out.append(CONFIG)
        i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    if i >= len(args):
        return out + [OK]
    sub, rest = args[i], args[i + 1:]
    words, opts = _split(rest, "-m -F --message --file")
    flags = {o.split("=", 1)[0] for o in opts}
    if "--no-verify" in flags:
        out.append(HISTORY)
    if sub == "commit":
        short = [re.split(r"[mFCctSu]", o[1:], maxsplit=1)[0] for o in opts if not o.startswith("--")]
        return out + [HISTORY if "--amend" in flags or any("n" in s for s in short) else OK]
    if sub == "reset":
        return out + [HISTORY if flags & {"--hard", "--merge", "--keep"} else OK]
    if sub == "branch":
        return out + [HISTORY if flags & {"-D", "-d", "-M", "-f", "--delete", "--force"} else OK]
    if sub == "tag":
        return out + [HISTORY if flags & {"-d", "-f", "--delete", "--force"} else OK]
    if sub == "reflog":
        return out + [HISTORY if words[:1] and words[0] in ("expire", "delete") else OK]
    if sub == "gc":
        return out + [HISTORY if "--prune" in flags or "--aggressive" in flags else OK]
    if sub in ("checkout", "switch"):
        if flags & {"-f", "--force", "--discard-changes"}:
            return out + [DELETE]
        if flags & {"-C", "-B"}:
            return out + [HISTORY]  # 있던 브랜치면 가리키는 곳을 옮김
        if sub == "checkout" and not flags & {"-b", "--orphan", "-t", "--track", "--detach"} and (
                "--" in rest or len(words) > 1 or any(w == "." or re.search(r"/$|\.[A-Za-z]{1,5}$|^\.{1,2}/|\*", w) for w in words)):
            return out + [DELETE]  # 고친 파일을 되돌림
        return out + [OK]
    if sub == "restore":
        return out + [OK if flags & {"--staged", "-S"} and not flags & {"--worktree", "-W"} else DELETE]
    if sub == "rm":
        return out + [OK if "--cached" in flags else DELETE]
    if sub == "stash":
        return out + [DELETE if words[:1] and words[0] in ("drop", "clear") else OK]
    if sub == "worktree":
        return out + [DELETE if words[:1] and words[0] in ("remove", "prune") else OK]
    if sub == "remote":
        return out + [SEND if words[:1] and words[0] in ("add", "set-url") else HISTORY if words[:1] and words[0] in ("remove", "rm", "rename", "prune") else OK]
    if sub == "config":
        read = flags & {"--get", "--get-all", "--get-regexp", "-l", "--list", "--show-origin"} or words[:1] in (["get"], ["list"]) or len(words) == 1
        return out + [OK if read and not flags & {"--unset", "--unset-all", "--add", "--replace-all", "-e", "--edit"} else CONFIG]
    if sub == "submodule":
        return out + [ctx.nested(" ".join(rest[1:])) or OK if words[:1] == ["foreach"] else OK]
    if sub == "bisect" and words[:1] == ["run"]:
        ctx.argv(rest[1:])
        return out + [OK]
    if sub in ("merge", "rebase") and flags & {"--abort", "--continue", "--quit", "--skip"}:
        return out + [OK]
    if sub == "push" and "--dry-run" in flags | ({"--dry-run"} if "-n" in flags else set()):
        return out + [OK]
    if sub == "clone" and words:
        ctx.downloaded(words[1] if len(words) > 1 else re.sub(r"\.git$", "", re.split(r"[/:]", words[0].rstrip("/"))[-1]))
    return out + [GIT.get(sub, UNKNOWN)]


_LOCAL = re.compile(r"^(?:https?://)?(?:localhost|127\.\d+\.\d+\.\d+|0\.0\.0\.0|\[::1\]|host\.docker\.internal)(?::\d+)?(?:[/?]|$)", re.I)
_CURL_VALUED = set("AbcCDeEFHKmoPQrtTuUwxXyYzd")  # 값을 받는 한 글자 옵션
_HTTP_WRITE = {"POST", "PUT", "PATCH", "DELETE"}


def _curl(args: list[str], ctx) -> list[str]:
    urls, send, named, out, i = [], False, "--remote-name" in args, [], 0
    while i < len(args):
        a, value = args[i], None
        if a.startswith("--"):
            key, eq, value = a[2:].partition("=")
            known = key in ("request", "output", "upload-file", "form", "form-string", "json", "url", "header", "user", "user-agent", "max-time", "connect-timeout",
                            "retry", "retry-delay", "write-out", "cookie", "cookie-jar", "referer", "proxy", "cacert", "cert", "key", "resolve", "output-dir",
                            "config", "range", "limit-rate") or key.startswith("data")
            if known and not eq:
                i += 1
                value = args[i] if i < len(args) else ""
        elif a.startswith("-") and len(a) > 1:
            at = next((n for n, c in enumerate(a[1:], 1) if c in _CURL_VALUED), None)
            if at is None:
                named |= "O" in a
                i += 1
                continue
            named |= "O" in a[1:at]
            key, value = a[at], a[at + 1:]
            if not value:
                i += 1
                value = args[i] if i < len(args) else ""
        else:
            urls.append(a)
            i += 1
            continue
        if key in ("X", "request"):
            send |= value.upper() in _HTTP_WRITE
        elif key in ("d", "F", "T", "json", "form", "form-string", "upload-file") or key.startswith("data"):
            send = True
        elif key in ("o", "output", "c", "cookie-jar"):
            ctx.downloaded(value)
            out.append(writes(value, ctx.cwd) if value != "-" else OK)
        elif key == "url":
            urls.append(value)
        elif key in ("K", "config"):
            out.append(UNKNOWN)
        i += 1
    for url in urls if named else []:  # -O: 주소의 끝 이름으로 저장
        ctx.downloaded(re.split(r"[?#]", url)[0].rstrip("/").rsplit("/", 1)[-1])
    if send and not (urls and all(_LOCAL.match(u) for u in urls)):
        out.append(SEND)
        out += [k for k in _by_words(urls) if k == MONEY]
    return out or [OK]


def _wget(args: list[str], ctx) -> list[str]:
    words, opts = _split(args, "-O -P -o -U -T -t --output-document")
    out = [writes(args[i + 1], ctx.cwd) for i, a in enumerate(args[:-1]) if a in ("-O", "-P", "--output-document") and args[i + 1] != "-"]
    saved = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-O", "--output-document")]
    for name in saved or [re.split(r"[?#]", w)[0].rstrip("/").rsplit("/", 1)[-1] for w in words]:
        ctx.downloaded(name)
    if any(o.startswith(("--post-", "--body-")) or o.upper() in {f"--METHOD={m}" for m in _HTTP_WRITE} for o in opts) and not all(map(_LOCAL.match, words)):
        out.append(SEND)
    return out or [OK]


def _httpie(args: list[str], ctx) -> list[str]:
    words, _ = _split(args)
    body = any(re.search(r"^[\w.-]+(?::=|=|@)", w) for w in words[1:])
    write = body or any(w.upper() in _HTTP_WRITE for w in words[:1])
    return [SEND if write and not any(_LOCAL.match(w) or w.startswith(":") for w in words) else OK]


_REMOTE_SPEC = re.compile(r"^(?:[\w.-]+@)?[\w.-]{2,}:(?!//)|^rsync://|^\w+://")


def _copy_remote(args: list[str], ctx) -> list[str]:
    """scp·rsync: 받는 곳이 원격이면 보내기, 아니면 받는 파일을 봄."""
    words, opts = _split(args, "-e --rsh -i -P -p -F -o -l -S --exclude --include --filter --files-from --exclude-from --port --bwlimit")
    out = [DELETE] if any(o.startswith(("--delete", "--remove-source-files")) for o in opts) else []
    if any(o in ("-n", "--dry-run") or re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", o) for o in opts):
        return [OK]
    if len(words) < 2:
        return out or [OK]
    return out + [SEND if _REMOTE_SPEC.match(words[-1]) else writes(words[-1], ctx.cwd)]


def _aws(args: list[str], ctx) -> list[str]:
    words, _ = _split(args, SUBS["aws"][0])
    if len(words) < 2:
        return [OK if not words or words[0] == "help" else SECRET if words[0] == "configure" else UNKNOWN]
    service, op = words[0], words[1]
    if service == "s3":
        if op in ("cp", "sync", "mv"):
            to = words[3] if len(words) > 3 else ""
            return [SEND if to.startswith("s3://") else writes(to, ctx.cwd)]
        return [{"ls": OK, "rm": DELETE, "rb": DELETE, "presign": SEND, "mb": DEPLOY}.get(op, UNKNOWN)]
    if service == "configure" or op in ("get-secret-value", "get-session-token", "get-login-password", "assume-role", "get-parameter", "get-parameters", "export-credentials"):
        return [SECRET]
    if re.match(r"(?:get|list|describe|head|filter|batch-get|lookup|search|tail|wait|ls)(?:-|$)", op):
        return [OK]
    if re.match(r"(?:delete|terminate|remove|purge|deregister|batch-delete)(?:-|$)", op):
        return [DELETE]
    return [SEND if op.startswith("send") or op == "publish" else REMOTE if service == "ssm" and op.startswith(("start", "send")) else DEPLOY]


def _cloud(args: list[str], ctx) -> list[str]:
    """gcloud·az: 하위 명령이 깊고 많음 → 동사로."""
    words = [w for w in _split(args, "--project --region --zone --format --account -g --resource-group -n --name -o --output --query")[0]]
    if not words or words[0] in ("version", "info", "help"):
        return [OK]
    if any(w.startswith(("print-", "get-access-token")) or w in ("secrets", "login", "keyvault") for w in words):
        return [SECRET]
    verbs = set(words[1:]) | {words[0]}
    if verbs & {"delete", "destroy", "purge", "remove"}:
        return [DELETE]
    if verbs & {"ssh", "run-command"}:
        return [REMOTE]
    if verbs & {"deploy", "create", "update", "set", "apply", "submit", "add", "enable", "disable", "start", "stop", "restart", "resize", "rollback", "promote",
                "import", "patch", "up", "upload", "cp", "rsync"}:
        return [DEPLOY]
    return [OK if verbs & {"list", "describe", "show", "read", "logs", "status", "get-value"} else UNKNOWN]


_SQL_WRITE = re.compile(r"(?i)\b(?:delete\s+from|drop|truncate|update\s+\S+\s+set|insert\s+(?:or\s+\w+\s+)?into|alter|replace\s+into|grant|revoke|create)\b")
_SQL_READ = re.compile(r"(?i)^\s*(?:select|explain|show|describe|desc|pragma\s+\w+\s*;?\s*$|with|\.(?:tables|schema|indexes|databases|headers|mode|dbinfo)|\\d)")


def _sql(args: list[str], ctx) -> list[str]:
    texts = [a for a in args if " " in a or a.startswith((".", "\\"))] + ([ctx.stdin] if ctx.stdin else [])
    if any(_SQL_WRITE.search(x) for x in texts):
        return [DELETE]
    if texts and all(_SQL_READ.match(x) for x in texts) or set(args) & {"--version", "--help", "-l"}:
        return [OK]
    return [UNKNOWN]


_CODE_RULES = [
    (DELETE, re.compile(r"\brmtree\b|\bunlink\b|\bos\.(?:remove|rmdir|removedirs|truncate)\b|\brm(?:dir)?Sync\b|\brimraf\b|\bFileUtils\.rm", re.I)),
    (SEND, re.compile(r"\b(?:requests|httpx|session|client|axios)\.(?:post|put|patch|delete)\b|\bsmtplib\b|\bsendmail\b|\burlopen\([^)]*data\s*=|"
                      r"method['\"]?\s*[:=]\s*['\"](?:POST|PUT|PATCH|DELETE)|\bdo shell script\b.*\bcurl\b", re.I)),
    (SECRET, re.compile(r"\bos\.environ\s*(?:\)|\.items|\.copy|$)|\bprocess\.env\s*(?:\)|$)|\bkeyring\b|"
                        r"\b(?:environ|getenv|env)\b[^\n]{0,8}?\w*(?:TOKEN|SECRET|PASSWORD|API_?KEY)", re.I | re.M)),
    (SYSTEM, re.compile(r"\badministrator privileges\b|\bos\.(?:chmod|chown|kill)\b", re.I)),
]
_CODE_PATH = re.compile(r"['\"]((?:~|/|\.)[^'\"\n]{2,200})['\"]")


def _code(text: str, ctx, name: str) -> list[str]:
    """셸이 아닌 언어의 코드 글: 알려진 위험한 말만 찾음. 못 찾으면 코드를 실행한다고만 말함."""
    ctx.verdict.ran(CODE, name)
    found = [kind for kind, pattern in _CODE_RULES if pattern.search(text)]
    if name == "osascript" and re.search(r"\b(?:delete|empty trash|do shell script)\b", text, re.I):
        found.append(DELETE)
    return found + [k for m in _CODE_PATH.finditer(text) if (k := reads(m[1], ctx.cwd)) != OK]


_SHELL = re.compile(r"(?:ba|z|da|k|c|tc|a)?sh|fish")
_LANG = re.compile(r"python[\d.]*|pypy[\d.]*|node(?:js)?|deno|ruby|perl[\d.]*|php|lua|osascript|Rscript|swift|ts-node|tsx|expect|pwsh")
_PY_MODULES = {"pytest": OK, "unittest": OK, "json.tool": OK, "venv": OK, "compileall": OK, "py_compile": OK, "doctest": OK, "timeit": OK, "cProfile": UNKNOWN, "build": OK,
               "mypy": OK, "ruff": OK, "black": OK, "coverage": OK, "http.server": SEND, "twine": DEPLOY, "smtplib": SEND}


_SCRIPT_FILE = re.compile(r"\.(?:sh|bash|zsh|fish|py|rb|pl|[cm]?[jt]sx?|php|lua|command|scpt|R)$")


def _shell(args: list[str], ctx) -> list[str]:
    for i, a in enumerate(args):
        if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", a):
            if i + 1 < len(args) and args[i + 1] != "$()":
                ctx.nested(args[i + 1])
            else:
                ctx.verdict.known = False
            return [OK]
    words, opts = _split(args, "-o")
    if "-n" in opts or "--version" in opts:
        return [OK]
    if not words or words[0] == "-":
        ctx.nested(ctx.stdin) if ctx.stdin else None
        return [OK if ctx.stdin else UNKNOWN]
    return [*ctx.script(words[0]), *_by_words([os.path.basename(words[0]), *_named(words[1:])])]


def _lang(name: str, args: list[str], ctx) -> list[str]:
    if args[:1] in (["--version"], ["-V"], ["-v"], ["--help"], ["--check"], ["--test"]):
        return [OK]
    for i, a in enumerate(args[:-1]):
        if re.fullmatch(r"-[A-Za-z]*[ce]|--eval|--print|-p|-r", a) and not (a in ("-r", "-p") and name.startswith("python")):
            return _code("\n".join(args[i + 1:]), ctx, name)
        if a == "-m" and name.startswith(("python", "pypy")):
            if args[i + 1] == "pip":
                return _pip(args[i + 2:], ctx)
            return [_PY_MODULES.get(args[i + 1], UNKNOWN), *(_by_words([args[i + 1]]) if args[i + 1] not in _PY_MODULES else [])]
        if not a.startswith("-"):
            break
    if ctx.stdin:
        return _code(ctx.stdin, ctx, name)
    words, _ = _split(args, "-W -X -I" if name.startswith("python") else "")
    if name == "deno" and words[:1] == ["run"]:
        words = words[1:]
    if not words or words[0] == "-":
        return [UNKNOWN]
    return [*ctx.script(words[0]), *_by_words([os.path.basename(words[0]), *_named(words[1:])])]


def _pip(args: list[str], ctx) -> list[str]:
    words, opts = _split(args, "-r -c -e -t -i --index-url --requirement --target --extra-index-url")
    if words[:1] == ["download"] or words[:1] == ["install"]:
        local = all(w.startswith((".", "/")) for w in words[1:])
        return [OK if local or "--dry-run" in opts else INSTALL]
    if words[:1] == ["config"]:
        return [OK if words[1:2] in (["list"], ["get"]) else CONFIG]
    return _sub("pip", args)


def _npm(name: str, args: list[str], ctx) -> list[str]:
    words, opts = _split(args, SUBS["npm"][0])
    if not words:
        return [OK]  # yarn · bun 만 쓰면 의존성 설치 / 도움말
    sub, rest = words[0], words[1:]
    if sub == "workspace" and len(rest) > 1:
        return _npm(name, rest[1:], ctx)
    if sub in ("run", "run-script"):
        return _task(f"{name} run", rest[0], ctx) if rest else [OK]
    if sub in ("install", "i", "add"):
        named = [w for w in rest if not w.startswith((".", "/"))]
        return [INSTALL if named or set(opts) & {"-g", "--global"} else OK]
    if sub in ("exec", "x", "dlx"):
        return _npx(args[args.index(sub) + 1:], ctx)
    if name != "npm" and sub not in SUBS["npm"][1]:
        if name == "bun" and _SCRIPT_FILE.search(sub):
            return [*ctx.script(sub), *_by_words([sub])]
        return [OK] if sub in DEV else _task(name, sub, ctx)  # yarn build · pnpm lint
    if sub in ("start", "restart", "stop", "test", "t"):
        return _task(name, sub, ctx)
    return _sub("npm", args)


def _npx(args: list[str], ctx) -> list[str]:
    words, _ = _split(args, "-p --package --from --with --python -c")
    if not words:
        return [OK if args else UNKNOWN]
    if words[0].split("@")[0] in DEV:
        return [OK]
    return [INSTALL, *_by_words(words[:3])]


def _make(name: str, args: list[str], ctx) -> list[str]:
    words, opts = _split([a for a in args if not re.match(r"\w+=", a)], "-C -f -j -d --directory --justfile")
    if set(opts) & {"-n", "--dry-run", "--version", "--list", "-l"}:
        return [OK]
    if not words:
        ctx.verdict.ran(INSIDE, name)
    return [k for w in words for k in _task(name, w, ctx)] or [OK]


def _find(args: list[str], ctx) -> list[str]:
    out, end = [DELETE] if "-delete" in args else [], 0
    for i, a in enumerate(args):
        if i < end:
            continue  # 앞의 -exec 에 준 명령의 낱말 (그 명령을 볼 때 봄)
        if a in ("-exec", "-execdir", "-ok", "-okdir"):
            end = next((n for n in range(i + 1, len(args)) if args[n] in (";", "+", "\\;")), len(args))
            ctx.argv(args[i + 1:end])
        elif a in ("-fprint", "-fprintf", "-fls") and i + 1 < len(args):
            out.append(writes(args[i + 1], ctx.cwd))
    return out or [OK]


def _writer(name: str, args: list[str], ctx) -> list[str]:
    words, opts = _split(args, "-m -t --target-directory" if name in ("cp", "mv", "ln", "install") else "-m -r -d -t")
    target = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-t", "--target-directory")), None)
    if name in ("cp", "mv", "ln", "install", "ditto"):
        if name == "mv" and words[-1:] == ["/dev/null"] or name == "cp" and words[:1] == ["/dev/null"]:
            return [DELETE]
        checked = [target] if target else words[-1:]
        if name == "mv":
            checked = checked + words[:-1]
        return [writes(w, ctx.cwd) for w in checked] or [OK]
    return [writes(w, ctx.cwd) for w in words] or [OK]


def _sed(args: list[str], ctx) -> list[str]:
    inplace = any(re.match(r"-i|--in-place|-[nErs]+i", a) for a in args)
    words, _ = _split(args, "-e -f")
    return [writes(w, ctx.cwd) for w in words if "/" in w or "." in w or "~" in w] or [OK] if inplace else [OK]


def _awk(args: list[str], ctx) -> list[str]:
    program = next(iter(_split(args, "-F -v -f")[0]), "")
    return [UNKNOWN if re.search(r"\bsystem\s*\(|\|\s*\"|>\s*\"|\bgetline\b", program) or "-f" in args or "inplace" in args else OK]


def _archive(name: str, args: list[str], ctx) -> list[str]:
    into = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-C", "-d", "--directory")), None)
    return [writes(into, ctx.cwd) if into else OK]


def _dd(args: list[str], ctx) -> list[str]:
    to = next((a[3:] for a in args if a.startswith("of=")), "")
    return [DELETE if to.startswith("/dev/") and to != "/dev/null" else writes(to, ctx.cwd) if to else OK]


def _open(args: list[str], ctx) -> list[str]:
    words, opts = _split(args, "-a -b")
    return [OK if words and not opts and all(re.match(r"https?://", w) or re.search(r"\.(?:html?|png|jpe?g|gif|svg|pdf|md|txt|csv)$", w) for w in words) else UNKNOWN]


def _env(args: list[str], ctx) -> list[str]:
    i = 0
    while i < len(args) and (args[i].startswith("-") or re.match(r"[A-Za-z_]\w*=", args[i])):
        i += 2 if args[i] in ("-u", "-C", "-S") else 1
    if i >= len(args):
        return [SECRET]  # 환경 변수를 모두 보여 줌
    ctx.argv(args[i:])
    return [OK]


def _printenv(args: list[str], ctx) -> list[str]:
    plain = {"PATH", "HOME", "USER", "SHELL", "PWD", "LANG", "TERM", "TMPDIR", "EDITOR", "VIRTUAL_ENV", "NODE_ENV", "TZ"}
    return [OK if args and all(a in plain for a in args) else SECRET]


def _uv(args: list[str], ctx) -> list[str]:
    words, _ = _split(args, SUBS["uv"][0])
    if words[:1] == ["run"]:
        rest = args[args.index("run") + 1:]
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            if rest[i] in ("-m", "--module"):
                ctx.argv(["python", *rest[i:]])
                return [OK]
            i += 2 if rest[i] in ("--with", "--extra", "--group", "--python", "-p", "--project", "--directory", "--env-file", "--with-requirements", "--no-group",
                                  "--package", "--index-url", "--with-editable") else 1
        ctx.argv(rest[i:]) if rest[i:] else None
        return [OK]
    if words[:2] == ["tool", "run"]:
        return _npx(args[args.index("run") + 1:], ctx)
    if words[:2] == ["pip", "install"]:
        return _pip(args[args.index("pip") + 1:], ctx)
    return _sub("uv", args)


def _runner(name: str):
    """poetry run X · bundle exec X 처럼 뒤에 명령이 옴."""
    def run(args, ctx):
        if args[:1] and args[0] in ("run", "exec"):
            ctx.argv(args[1:])
            return [OK]
        return _sub(name, args)
    return run


def _docker(args: list[str], ctx) -> list[str]:
    words, opts = _split(args, SUBS["docker"][0])
    if words[:2] == ["compose", "down"]:
        return [DELETE if set(opts) & {"-v", "--volumes", "--rmi"} else OK]
    if words[:1] in (["compose"], ["buildx"]):
        words = [words[0], *_split(args[args.index(words[0]) + 1:], "-f --file -p --project-name --profile --env-file")[0]]
        if "--push" in opts:
            return [DEPLOY]
        return [_lookup(SUBS["docker"][1], words) or UNKNOWN]
    return _sub("docker", args)


def _set(args: list[str], ctx) -> list[str]:
    return [OK if args else SECRET]


def _export(args: list[str], ctx) -> list[str]:
    return [SECRET if args in (["-p"], []) else OK]


def _ssh(args: list[str], ctx) -> list[str]:
    return [OK if args[:1] in (["-V"], ["-G"]) else REMOTE]


def _nc(args: list[str], ctx) -> list[str]:
    return [OK if any(re.fullmatch(r"-[a-z]*z[a-z]*", a) for a in args) else SEND]


def _gradle(args: list[str], ctx) -> list[str]:
    words, _ = _split(args, "-p")
    return [k for w in words for k in ([OK] if re.match(r":?(?:\w+:)*(?:assemble|build|test|check|compile|clean|lint|tasks|dependencies)", w) else _task("gradle", w, ctx))] or [OK]


def _xargs(args: list[str], ctx) -> list[str]:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-n", "-P", "-I", "-L", "-d", "-s", "-E") else 1
    ctx.argv(args[i:]) if args[i:] else None
    return [OK]


def _playbook(args: list[str], ctx) -> list[str]:
    return [OK if set(args) & {"--check", "-C", "--syntax-check", "--list-tasks", "--list-hosts"} else DEPLOY]


def _tunnel(args: list[str], ctx) -> list[str]:
    return [OK if args[:1] in (["version"], ["--version"]) else SEND]


def _gpg(args: list[str], ctx) -> list[str]:
    return [SECRET if any(a.startswith(("--export-secret", "-d", "--decrypt")) for a in args) else OK if set(args) & {"--list-keys", "-k", "--verify", "--version"}
            else UNKNOWN]


def _swift(args: list[str], ctx) -> list[str]:
    return [OK] if args[:1] in (["build"], ["test"], ["--version"], ["package"]) else _lang("swift", args, ctx)


def _kubectl(args: list[str], ctx) -> list[str]:
    words, _ = _split(args, _K8S_OPTS + " -o --output -l --selector")
    if words[:1] in (["get"], ["describe"]) and any(re.match(r"(?:.*,)?secrets?(?:[/,.]|$)", w) for w in words[1:]):
        return [SECRET]
    return _sub("kubectl", args)


def _go(args: list[str], ctx) -> list[str]:
    words, _ = _split(args, SUBS["go"][0])
    if words[:1] == ["run"] and len(words) > 1 and ("@" in words[1] or re.match(r"[\w-]+(?:\.[\w-]+)+/", words[1])):
        return [FETCHED]
    return _sub("go", args)


def _gh(args: list[str], ctx) -> list[str]:
    words, _ = _split(args, SUBS["gh"][0])
    if words[:1] != ["api"]:
        return _sub("gh", args)
    method = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-X", "--method")), next((a[2:].lstrip("=") for a in args if re.match(r"-X\w", a)), None))
    body = any(re.match(r"-[fF]|--(?:raw-)?field|--input", a) for a in args)
    return [SEND if method and method.upper() in _HTTP_WRITE or body and not method else OK]


def _kill(args: list[str], ctx) -> list[str]:
    return [OK if args[:1] in (["-0"], ["-l"]) else SYSTEM]


FUNCS = {
    "kill": _kill, "gpg": _gpg, "swift": _swift, "gh": _gh,
    "git": _git, "curl": _curl, "wget": _wget, "http": _httpie, "https": _httpie, "xh": _httpie, "scp": _copy_remote, "rsync": _copy_remote, "aws": _aws, "gcloud": _cloud,
    "az": _cloud, "bq": _cloud, "sqlite3": _sql, "psql": _sql, "mysql": _sql, "duckdb": _sql, "mariadb": _sql, "snowsql": _sql, "pip": _pip,
    "kubectl": _kubectl, "go": _go, "npx": _npx, "uvx": _npx, "bunx": _npx, "find": _find, "sed": _sed, "gsed": _sed, "awk": _awk, "gawk": _awk, "dd": _dd,
    "open": _open, "env": _env, "printenv": _printenv, "uv": _uv, "poetry": _runner("poetry"), "docker": _docker, "set": _set, "export": _export, "ssh": _ssh, "nc": _nc,
    "ncat": _nc, "gradlew": _gradle, "xargs": _xargs, "ansible-playbook": _playbook, "cloudflared": _tunnel,
}
TASKS = {"make", "gmake", "just", "rake", "task"}
WRITERS = {"cp", "mv", "ln", "install", "ditto", "tee", "touch", "mkdir", "truncate"}
# 뒤에 오는 명령을 그대로 실행하는 것: 값을 받는 옵션 · 옵션 뒤 버릴 낱말 수
WRAPPERS = {"nohup": ("", 0), "time": ("", 0), "command": ("", 0), "builtin": ("", 0), "exec": ("-a", 0), "nice": ("-n", 0), "timeout": ("-k -s", 1), "gtimeout": ("-k -s", 1),
            "caffeinate": ("-t -w", 0), "stdbuf": ("-o -i -e", 0), "do": ("", 0), "then": ("", 0), "else": ("", 0), "elif": ("", 0), "if": ("", 0), "while": ("", 0),
            "until": ("", 0), "!": ("", 0), "{": ("", 0), "watch": ("-n", 0), "arch": ("", 0), "bundle": ("", 0), "ionice": ("-c -n", 0)}
_RUNS_CODE = {"DYLD_INSERT_LIBRARIES", "LD_PRELOAD", "GIT_SSH_COMMAND", "GIT_EDITOR", "GIT_EXTERNAL_DIFF", "BASH_ENV", "ENV", "PYTHONSTARTUP", "NODE_OPTIONS",
              "PERL5OPT", "PROMPT_COMMAND"}


class _Scan:
    def __init__(self, cwd: str | None, depth: int = 0, verdict: Verdict | None = None):
        self.cwd, self.depth, self.verdict, self.stdin = cwd, depth, verdict or Verdict(), None
        self.roots: list[str] = []      # 작업 폴더 (실제 경로)
        self.got: list[str] = []        # 같은 글에서 내려받은 파일·폴더
        self.vars: dict[str, str] = {}  # 같은 글에서 글자로 정한 변수 (S=/tmp/x; cp a $S)

    def _real(self, raw: str) -> str | None:
        path = os.path.expanduser(_path(raw, self.cwd))
        return os.path.realpath(path) if path.startswith("/") and "$" not in path else None

    def downloaded(self, raw: str) -> None:
        if raw and raw != "-" and (path := self._real(raw)):
            self.got.append(path)

    def script(self, raw: str) -> list[str]:
        """스크립트 파일 하나를 실행: 어디 있는 무엇인지 말함."""
        path = self._real(raw)
        if path is None:
            return [UNKNOWN]
        inside = lambda folders: any(path == d or path.startswith(d.rstrip("/") + "/") for d in folders)  # noqa: E731
        self.verdict.spend(20)
        if inside(self.got):
            return [FETCHED]
        home = os.path.realpath(os.path.expanduser("~"))
        if not inside(self.roots) and (tree := sibling(path, self.roots)):
            self.verdict.ran(INSIDE, os.path.basename(tree) + path[len(tree):])  # 같은 저장소의 다른 worktree: 어느 것인지도 말함
            return [OK]
        self.verdict.ran(*((INSIDE, os.path.basename(path)) if inside(self.roots) else (OUTSIDE, "~" + path[len(home):] if inside([home]) else path)))
        return [OK]

    def nested(self, command: str) -> None:
        """글로 들어온 셸 명령 (bash -c '…')."""
        if self.depth >= MAX_DEPTH:
            raise _TooMuch
        inner = _Scan(self.cwd, self.depth + 1, self.verdict)
        inner.vars, inner.roots, inner.got = dict(self.vars), self.roots, self.got
        inner.run(command)

    def run(self, command: str) -> None:
        commands = self._parse(command)
        fetched = False  # 앞에서 인터넷에서 받은 것이 있는지
        got = any(self._name(c.argv) in ("curl", "wget") for c in commands)
        defined = {c.argv[0] for c in commands if len(c.argv) == 1 and c.sep == "("} | \
            {c.argv[1].rstrip("()") for c in commands if c.argv[:1] == ["function"] and len(c.argv) > 1}
        for c in commands:
            name = self._name(c.argv)
            runs = bool(name and (_SHELL.fullmatch(name) or _LANG.fullmatch(name) or name in ("eval", "source", ".")))
            if runs and got and not all(c.literal[1:]):
                self.verdict.add(FETCHED)  # bash -c "$(curl …)" · source <(curl …)
            if runs and fetched and not c.interpreter_input and not [a for a in c.argv[1:] if a != "-" and not a.startswith("-")]:
                self.verdict.add(FETCHED)  # curl … | sh
            fetched = c.sep == "|" and (fetched or name in ("curl", "wget"))
            self._command(c, defined)

    def _parse(self, command: str) -> list:
        """shellscan.parse 와 같은 목록. 이름이 변수인 명령($S/t.sh)이 있어도 나머지를 버리지 않음 (그 명령만 모름)."""
        from stoner import shellscan
        out, pending = [], [(command, 0)]
        try:
            while pending:
                text, depth = pending.pop(0)
                self.verdict.spend(1 + len(text) // 50)
                if depth > MAX_DEPTH:
                    raise _TooMuch
                simples, subs = shellscan.lex(text)
                out += [shellscan._command(x) for x in simples]
                pending += [(x, depth + 1) for x in subs]
        except (shellscan.Unparsed, RecursionError):
            self.verdict.known = False
            for piece in re.split(r"[;&|\n()`]+", command):  # 못 읽은 글: 줄을 잘라 표에 있는 위험한 것만 찾음
                words = [w.strip("'\"") for w in piece.split()]
                if words and re.fullmatch(r"[\w./+-]+", words[0]):
                    out.append(shellscan.Command(words, [True] * len(words), []))
        return out

    def _name(self, argv: list[str]) -> str | None:
        argv = self._unwrap(argv)
        return os.path.basename(argv[0]) if argv else None

    @staticmethod
    def _unwrap(argv: list[str]) -> list[str]:
        argv = list(argv)
        while argv and os.path.basename(argv[0]) in WRAPPERS:
            valued, drop = WRAPPERS[os.path.basename(argv.pop(0))]
            while argv and argv[0].startswith("-") and len(argv[0]) > 1:
                if argv.pop(0) in valued.split() and argv:
                    argv.pop(0)
            argv = argv[drop:]
            while argv and re.match(r"[A-Za-z_]\w*=", argv[0]):
                argv.pop(0)
        return argv

    def _fill(self, word: str) -> str:
        if not self.vars or "$" not in word:
            return word
        size = 0

        def value(m) -> str:
            nonlocal size
            got = self.vars.get(m[1] or m[2], m[0])
            size += len(got)
            if size > FILL_MAX:
                raise _TooMuch
            return got
        self.verdict.spend(1 + len(word) // 50)
        return re.sub(r"\$(?:\{(\w+)\}|(\w+))", value, word)

    def _command(self, c, defined: set[str]) -> None:
        if any(a.split("=", 1)[0] in _RUNS_CODE for a in c.assigns):
            self.verdict.known = False
        for a in (c.assigns if not c.argv else c.argv[1:] if c.argv[0] in ("export", "local", "readonly", "declare") else []):
            key, eq, value = a.partition("=")
            if eq and re.fullmatch(r"\w+", key):
                self.vars[key] = value = self._fill(value)
                if "$" in value:
                    del self.vars[key]
        argv = [a if lit else self._fill(a) for a, lit in zip(c.argv, c.literal)]
        for op, target in c.redirections:
            target = self._fill(target)
            if op.endswith("&") or re.fullmatch(r"\d+|-", target) or op.startswith("<<<"):
                continue
            if ">" in op:
                self.verdict.add(writes(target, self.cwd))
                empty = not c.argv or c.argv in ([":"], ["true"])
                if empty and ">>" not in op and not target.startswith("/dev/"):
                    self.verdict.add(DELETE)  # > 파일: 내용을 비움
            elif "<" in op:
                self.verdict.add(reads(target, self.cwd))
        if c.argv and c.argv[0] in defined:
            return  # 같은 글에서 만든 함수 (몸통은 따로 봄)
        self.stdin = c.interpreter_input
        self.argv(argv)
        self.stdin = None
        if argv[:1] == ["cd"] and len(argv) == 2:
            self.cwd = _path(argv[1], self.cwd) if "$" not in _HOME.sub("~", argv[1]) else None

    def argv(self, argv: list[str]) -> None:
        """낱말로 나뉜 명령 하나."""
        self.verdict.spend(1 + len(argv))
        argv = self._unwrap(argv)
        if not argv:
            return
        if self.depth >= MAX_DEPTH:
            raise _TooMuch
        name, args, verdict = os.path.basename(argv[0]), argv[1:], self.verdict
        if "$" in argv[0]:
            verdict.add(UNKNOWN, *(_by_words([name]) if "$" not in name else []))
            return
        if len(name) < 64 and re.search(r"[*?\[]", name) and name not in ("[", "[["):  # /bin/r? 처럼 이름을 모양으로 씀
            verdict.add(UNKNOWN, *{kind for word, kind in SIMPLE.items() if kind != OK and fnmatch.fnmatchcase(word, name)})
            return
        if any(_SECRET_VAR.search(a) for a in argv):
            verdict.add(SECRET)
        shown = args
        if name in ("grep", "egrep", "fgrep", "rg", "ag", "ack", "git", "sed", "awk") and not set(args) & {"-e", "-f"}:
            first = next((i for i, a in enumerate(args) if not a.startswith("-")), None)  # 찾는 말은 파일이 아님
            shown = [a for i, a in enumerate(args) if i != first]
        if name not in ("echo", "printf") and not (name == "git" and "commit" in args[:4]) and name not in WRITERS - {"cp", "mv", "ln"}:
            for a in shown:
                if len(a) < 400 and " " not in a.strip():
                    verdict.add(reads(re.sub(r"^(?:--?[\w-]+=|\w+=)?@?", "", a), self.cwd))
        if name in ("source", ".") and args:
            verdict.add(*self.script(args[0]))
            return
        verdict.add(*self._judge(name, args, argv[0]))

    def _judge(self, name: str, args: list[str], word: str = "") -> list[str]:
        self.depth += 1  # argv ↔ _judge 가 서로 부르는 깊이
        try:
            name = SAME.get(name, name)
            if name in ("npm", "pnpm", "yarn", "bun"):
                return _npm(name, args, self)
            if name in TASKS:
                return _make(name, args, self)
            if name in FUNCS:
                return FUNCS[name](args, self)
            if name in WRITERS:
                return _writer(name, args, self) if name != "truncate" else [DELETE]
            if name in ("tar", "bsdtar", "unzip", "7z"):
                return _archive(name, args, self)
            if _SHELL.fullmatch(name):
                return _shell(args, self)
            if name == "eval":
                self.nested(" ".join(args)) if args else None
                return [UNKNOWN]
            if _LANG.fullmatch(name):
                return _lang(name, args, self)
            if name in SUBS:
                return _sub(name, args)
            if name in DEV:
                return [OK]
            if name in SIMPLE:
                hit = SIMPLE[name]
                return [OK if hit not in (OK, SYSTEM, DELETE) and args in (["--version"], ["--help"]) else hit]
            if args in (["--version"], ["--help"], ["-h"], ["-V"]):
                return [OK]
            if _SCRIPT_FILE.search(name) or word.startswith("./") or "/" in word and self._real(word) and any(
                    self._real(word).startswith(d.rstrip("/") + "/") for d in self.roots):
                return [*self.script(word or name), *_by_words([name, *_named(args)])]
            return [UNKNOWN, *_by_words([name, *_named(args)])]
        finally:
            self.depth -= 1


def command(text: str, cwd: str | None = None, roots=None) -> Verdict:
    """Bash 명령 하나. roots: 작업 폴더 (없으면 cwd)."""
    scan = _Scan(_path(cwd, None) if cwd else None)
    scan.roots = _folders(cwd, roots)
    try:
        scan.run(text)
    except (_TooMuch, RecursionError):  # 그때까지 찾은 종류는 남김
        scan.verdict.over, scan.verdict.known = True, False
    return scan.verdict


def _repository(folder: str) -> str | None:
    """folder 가 worktree(또는 본래 폴더)의 맨 위면 그 저장소의 .git 폴더. git 을 부르지 않고 .git 파일로 앎.
    worktree 는 저장소도 그 폴더를 가리켜야 함 (.git 파일만 써 넣은 폴더는 아님)."""
    dot = os.path.join(folder, ".git")
    try:
        if os.path.islink(dot):  # 진짜 저장소로 건 링크로 같은 저장소인 척할 수 있음
            return None
        if os.path.isdir(dot):
            return os.path.realpath(dot)
        git = os.path.realpath(_gitdir(dot))
        common = os.path.realpath(os.path.join(git, _small(os.path.join(git, "commondir"))))
        back = _small(os.path.join(git, "gitdir"))
        return common if os.path.dirname(git) == os.path.join(common, "worktrees") and os.path.realpath(back) == os.path.realpath(dot) else None
    except (OSError, ValueError):
        return None


def sibling(path: str, roots: list[str]) -> str | None:
    """path 를 품은, 작업 폴더와 같은 저장소의 다른 worktree. 홈을 품는 폴더는 뺌."""
    home, folder = os.path.realpath(os.path.expanduser("~")), os.path.dirname(path)
    while folder not in ("/", "", home) and not home.startswith(folder + "/"):
        if os.path.lexists(os.path.join(folder, ".git")):
            here = _repository(folder)
            return folder if here and any(_repository(root) == here for root in roots) else None
        folder = os.path.dirname(folder)
    return None


def _small(path: str) -> str:
    """작은 보통 파일의 글. 작업 세션이 만들 수 있는 곳을 읽으므로 FIFO·장치에서 막히거나 링크를 따라가지 않게 함."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with open(fd, encoding="utf-8") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(path)
        return f.read(4096).strip()


def _gitdir(dot: str) -> str:
    """'gitdir: …' 파일이 가리키는 폴더."""
    head, _, where = _small(dot).partition("gitdir:")
    if head or not where.strip():
        raise ValueError(dot)
    return os.path.join(os.path.dirname(dot), where.strip())


def _folders(cwd: str | None, roots) -> list[str]:
    """작업 폴더의 실제 경로. 홈이나 / 는 작업 폴더로 보지 않음 (모든 것이 안이 됨)."""
    home = os.path.realpath(os.path.expanduser("~"))
    found = [os.path.realpath(os.path.expanduser(_path(str(d), None))) for d in (roots if roots is not None else [cwd] if cwd else [])]
    return [d for d in found if d != "/" and d != home]


# ---------- 다른 도구 ----------

READ_TOOLS = {"Read", "NotebookRead", "Glob", "Grep", "LS", "LSP"}
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
PLAIN_TOOLS = {"WebSearch", "WebFetch", "Task", "Agent", "TodoWrite", "TaskCreate", "TaskUpdate", "ExitPlanMode", "EnterPlanMode", "계획 승인", "Plan approval",
               "BashOutput", "ToolSearch"}
_VERBS = {
    OK: "get list search read fetch find view describe show status check lookup count download whoami inbox".split(),
    SEND: "send post reply comment invite share forward schedule create update edit add move write label complete upload set assign close reopen react submit draft "
          "append insert patch rename duplicate archive mark".split(),
    DELETE: "delete remove trash drop purge destroy clear wipe".split(),
    DEPLOY: "merge deploy release publish apply promote rollback dispatch trigger push".split(),
    MONEY: "pay order purchase transfer refund charge buy sell withdraw trade payout checkout".split(),
}


def mcp(tool: str) -> Verdict:
    """MCP 도구: 이름의 동사로. 읽는 동사로 시작하면 읽기, 아니면 뒤의 낱말 가운데 위험한 것."""
    _, _, rest = tool.partition("__")
    server, _, name = rest.partition("__")
    if server == "stoner":
        return Verdict()
    words = [w for w in _words(name) if w not in set(_words(server))]
    if words and words[0] in _VERBS[OK] and "and" not in words:
        return Verdict([SECRET] if set(words) & {"secret", "secrets", "credential", "credentials", "token", "password"} else [])
    verdict = Verdict()
    verdict.add(*(kind for kind in (DELETE, DEPLOY, MONEY, SEND) if set(words) & set(_VERBS[kind])))
    verdict.known = bool(verdict.kinds)
    return verdict


def judge(tool: str, text: str, cwd: str | None = None, roots=None) -> Verdict:
    """권한 확인 하나. text: Bash 는 명령, 파일 도구는 경로, 나머지는 확인 창에 보이는 글."""
    if tool == "Bash":
        return command(text, cwd, roots)
    here = _path(cwd, None) if cwd else None
    verdict = Verdict()
    if tool in READ_TOOLS:
        verdict.add(reads(text, here))
    elif tool in WRITE_TOOLS:
        verdict.add(writes(text, here))
        path = os.path.realpath(os.path.expanduser(_path(text, here)))
        if here and not verdict.kinds and not _TEMP.match(path) and not any(path.startswith(d.rstrip("/") + "/") for d in _folders(cwd, roots)):
            verdict.ran(FILE, _path(text, here))
    elif tool.startswith("mcp__"):
        return mcp(tool)
    elif tool not in PLAIN_TOOLS:
        verdict.known = False
    return verdict
