# stoner 에 기여하기

[English](CONTRIBUTING.md) · **한국어**

stoner 의 메인테이너는 [@Leondon9](https://github.com/Leondon9) 이고, PR 리뷰와 머지·릴리스 결정을 맡음.

## 시작하기 전에

- 작은 수정보다 큰 일이면 먼저 이슈를 열어 주세요.
- 보안 문제는 공개 이슈·PR 말고 [SECURITY.md](SECURITY.md) 경로로.

## 개발

필요한 것: Python 3.12+, git, [uv](https://docs.astral.sh/uv/). `uv run pytest -q` 로 Python 만으로 전체 테스트가 통과해야 함.
CLI 는 표준 라이브러리만 씀 — 실행 의존성 추가 금지. Rust 도 구현한 경로(`native/`, `scanner/`)를 바꾸면 바이너리를 빌드해 `tests/test_native_compare.py` 도 돌릴 것 ([설치 문서](docs/install.ko.md)).

worktree 안에서 Git 저장소 탐색을 검증할 때는 저장소 루트에서 아래 명령을 실행합니다.
각 fixture가 테스트 저장소를 격리하므로 Git 탐색 설정은 해당 fixture에만 적용합니다.

```sh
mkdir -p .stoner-tmp
TMPDIR="$PWD/.stoner-tmp" uv run --locked pytest -q tests/test_updates.py tests/test_readonly.py tests/test_readonly_subst.py
```

실패를 비교할 때는 기준 브랜치에서도 같은 명령을 실행합니다. 이 명령은 나열한 모듈만 검사합니다.
일부 보호 규칙 테스트는 `stoner`가 없는 경로나 설치된 소스 저장소 밖의 디렉터리가 필요합니다.

## 브랜치

`main` 에서 `feat/`, `fix/`, `docs/`, `chore/` + 짧은 kebab-case 이름으로 만듦 (예: `fix/watchdog-new-message`). `main` 에 직접 push 하지 않음.

병렬 PR 통합 전 GitHub CLI에 로그인하고 `merge-tree --write-tree --merge-base`를 지원하는 Git으로 `python3 scripts/pr_conflicts.py`를 실행합니다.
GitHub origin의 main 대상 열린 PR을 최대 100개까지 main 및 서로 대조합니다. 브랜치를 전환하지 않고 필요한 Git 객체를 가져옵니다.
Markdown, reStructuredText, 변경 기록 TOML만 충돌하면 문서로 분류합니다. main과 충돌하는 PR은 제외하고 코드·혼합 충돌 수, 문서 충돌 수, PR 번호가 작은 순으로 추천합니다.
검사 중 커밋이 바뀌면 한 번 다시 계산합니다. 두 개씩 비교하므로 병합할 때마다 다시 실행하고 리뷰와 CI는 따로 확인합니다.

## 커밋 메시지

[Conventional Commits](https://www.conventionalcommits.org/) 형식, 영어: `type(scope): summary` (명령형), 본문엔 왜. scope 는 모듈 이름 (예: `mailbox`, `ingress`, `agentnet`) — `fix(mailbox): expand session ID prefixes when sending`.

## 문서와 PR

사용자용 문서는 영어·한국어 두 벌(`*.md` / `*.ko.md`, CHANGELOG 포함) — 같은 PR 에서 둘 다 고칠 것.
PR 은 작게 한 가지 일만, PR 템플릿을 채워 주세요.

## 라이선스

기여한 내용은 이 레포의 [LICENSE](LICENSE) 를 따름.
