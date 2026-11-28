# update 뒤 옛 코드 프로세스 v1

`stoner update` 는 소스를 받고 hook·MCP 등록·Rust 바이너리를 맞추지만, 이미 떠 있는 프로세스는 옛 코드를 계속 쓴다.
2026-11-12 에 11-08 부터 떠 있던 `stoner top` 이 DB 를 열 때마다 스키마 버전을 옛 값으로 되돌려, Rust hook·MCP 가 모든 요청을 Python 으로 넘기고 새 Python 이 다시 올리는 일이 반복됐다.
코드: `src/stoner/stale.py`, `store.connect`, `top.App.restart_due`, `lifecycle.update`.

## 대상별 처리

| 프로세스 | 처리 | 이유 |
|---|---|---|
| `stoner listen` (launchd) | update 가 다시 띄움 (전부터) | 상시 실행 |
| `stoner top` | 스스로 다시 실행 | 대화형이라 강제 종료하면 보던 화면을 잃음 |
| `stoner-mcp`·`stoner mcp` (세션마다) | 목록에 안내만 | 에이전트의 자식이라 죽이면 그 세션의 MCP 연결이 끊김. 세션을 다시 시작하면 정리 |
| `stoner-wait` (Claude Stop 대기자) | 목록에 안내만 | 죽이면 그 세션을 깨울 수 없음. 세션이 다음에 멈출 때 새 대기자가 뜸 |
| hook·hook-notify | 없음 | 매번 새로 뜸 |

## 옛 코드 판정 (`stale.py`)

- `ps -axo pid=,ppid=,lstart=,command=` 에서 stoner 프로세스만 고름 (Rust 바이너리 이름, 또는 `stoner <하위 명령>`)
- Python: 시작 시각이 패키지 `*.py` 의 가장 늦은 수정 시각보다 이르면 옛 코드
- Rust: 시작 시각이 실행 중인 그 바이너리 파일의 수정 시각보다 이르면 옛 코드. 파일이 지워졌으면(Rust 없이 Python 으로 바뀜) 옛 것
- 실행 파일이 지금 설치(`~/.stoner`) 밖 절대 경로면 `옛 설치` (예전 uv tool 설치 등)
- mcp·wait 는 부모 pid 로 `agent_session.pid` 를 찾아 세션 ID 를 붙임

`stoner update` 는 끝에 목록을 보여 주고(listen 재시작 뒤), `stoner status` 는 있으면 한 줄 `⚠ 옛 코드 프로세스 N개` 를 붙인다.

## 스키마 버전 되돌림 방지 (`store.connect`)

스키마 버전(`PRAGMA user_version`)은 CRC 라 크기로 신구를 가릴 수 없다. 그래서 버전을 쓴 코드의 `store.py` 수정 시각을 설정 `schema_code_time` 에 같이 남긴다.

- 버전이 내 것과 다를 때 `schema_code_time` 이 내 `store.py` 보다 새것이면 → 마이그레이션·버전 쓰기를 건너뛰고 그대로 씀 (스키마 변경은 표·열 추가뿐이라 옛 코드도 읽고 쓸 수 있음)
- 아니면 지금처럼 맞추고 버전과 시각을 남김
- `stoner update`(받은 코드로 새 프로세스에서)와 `stoner setup` 은 `own_schema=True` 로 지금 코드 기준으로 다시 맞춤 — 소스를 되돌려 다시 설치했거나, 개발 폴더처럼 더 늦게 수정된 코드가 실제 DB 를 연 뒤에도 회복되게
- 이 방어는 이 코드부터 적용된다. 그 전 코드로 이미 떠 있는 프로세스는 목록 안내로 정리

## top 자기 재실행

- 시작 때 패키지 코드 시각을 기억하고, 갱신 주기마다 비교
- 바뀌었으면 상태 줄에 "새 버전 받음 → 입력이 없으면 다시 실행". 입력창·편집·sync 중이 아니고 마지막 입력 뒤 5초(상세 화면을 보는 중이면 60초)가 지나면 curses 를 정리하고 같은 인자로 `os.execv`
- 탭·선택·설정 하위 화면은 환경 변수 `STONER_TOP_RESUME` 로 넘겨 이어받음 (상세 화면은 닫힘)
