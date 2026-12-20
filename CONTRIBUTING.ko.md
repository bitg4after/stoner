# stoner 에 기여하기

[English](CONTRIBUTING.md) · **한국어**

stoner 의 메인테이너는 [@Leondon9](https://github.com/Leondon9) 이고, PR 리뷰와 머지·릴리스 결정을 맡음.

## 시작하기 전에

- 작은 수정보다 큰 일이면 먼저 이슈를 열어 주세요.
- 보안 문제는 공개 이슈·PR 말고 [SECURITY.md](SECURITY.md) 경로로.

## 개발

필요한 것: Python 3.12+, git, [uv](https://docs.astral.sh/uv/). `uv run pytest -q` 로 Python 만으로 전체 테스트가 통과해야 함.
CLI 는 표준 라이브러리만 씀 — 실행 의존성 추가 금지. Rust 도 구현한 경로(`native/`, `scanner/`)를 바꾸면 바이너리를 빌드해 `tests/test_native_compare.py` 도 돌릴 것 ([설치 문서](docs/install.ko.md)).

## 브랜치

`main` 에서 `feat/`, `fix/`, `docs/`, `chore/` + 짧은 kebab-case 이름으로 만듦 (예: `fix/watchdog-new-message`). `main` 에 직접 push 하지 않음.

## 커밋 메시지

[Conventional Commits](https://www.conventionalcommits.org/) 형식, 영어: `type(scope): summary` (명령형), 본문엔 왜. scope 는 모듈 이름 (예: `mailbox`, `ingress`, `agentnet`) — `fix(mailbox): expand session ID prefixes when sending`.

## 문서와 PR

사용자용 문서는 영어·한국어 두 벌(`*.md` / `*.ko.md`) — 같은 PR 에서 둘 다 고칠 것.
PR 은 작게 한 가지 일만, PR 템플릿을 채워 주세요.

### 변경 기록 조각

사용자에게 보이는 변경은 같은 PR에 `changelog.d/123-personal-tabs.fixed.toml`처럼 고유한 파일을 추가합니다.
영문 소문자와 숫자를 하이픈으로 연결한 ID 뒤에 `added`(추가), `changed`(변경), `fixed`(수정) 중 하나를 붙입니다.
목록 기호 없이 언어별로 한 줄씩 씁니다. 조각이 필요 없으면 PR에 이유를 적습니다.
저장소 루트에서 `python3 scripts/changelog.py --check`로 검사합니다.

```toml
en = "Keep personal tabs in their original workspace."
ko = "개인 탭을 원래 작업 공간에 유지합니다."
```

두 CHANGELOG는 버전 PR에서만 갱신합니다. 최신 main 기준으로 작업 트리가 깨끗한 상태에서
`python3 scripts/changelog.py X.Y.Z YYYY-MM-DD`로 두 언어를 미리 봅니다. 기존 Unreleased 항목도 한 번씩 포함됩니다.
`--write`를 붙이면 두 파일을 갱신하고 사용한 조각을 삭제합니다. 조각 삭제와 두 문서, 버전 변경을 함께 커밋합니다.
병합 전 새로 들어온 조각을 확인합니다. 이 스크립트는 태그 생성이나 배포를 하지 않습니다.

## 라이선스

기여한 내용은 이 레포의 [LICENSE](LICENSE) 를 따름.
