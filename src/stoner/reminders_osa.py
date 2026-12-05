"""미리알림 어댑터 (osascript). 패키지에 든 고정 스크립트(reminders.applescript)를 부르고 값은 argv JSON 으로만 넘김.
한 회차 = osascript 두 번 (읽기 1 + 쓰기 1). 항목마다 프로세스를 띄우지 않음. 테스트는 subprocess.run 을 가짜로 바꿈."""
import json
import os
import re
import subprocess
from pathlib import Path

from stoner import reminders

SCRIPT = Path(__file__).with_name("reminders.applescript")
OSASCRIPT = "/usr/bin/osascript"
TIMEOUT = 30.0
_CODE = re.compile(r"\((-?\d+)\)\s*$")
ALLOW_UNDER_PYTEST = False  # subprocess.run 을 가짜로 바꾼 어댑터 테스트만 같은 프로세스 안에서 켬


class OsaAdapter:
    def __init__(self, timeout: float = TIMEOUT):
        self.timeout = timeout

    def _run(self, *args: str):
        if os.environ.get("PYTEST_CURRENT_TEST") and not ALLOW_UNDER_PYTEST:
            # pytest 가 띄운(또는 그 환경을 물려받은) 프로세스는 실제 미리알림 앱에 쓰지 않음 (PR #174 리뷰 ⑨)
            raise reminders.ReminderError("refused-under-pytest")
        try:
            r = subprocess.run([OSASCRIPT, str(SCRIPT), *args], capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            raise reminders.ReminderError("timeout") from None
        except OSError as e:
            raise reminders.ReminderError(f"exec:{e.errno}") from None
        if r.returncode != 0:
            m = _CODE.search((r.stderr or "").strip())
            raise reminders.ReminderError(m[1] if m else f"exit:{r.returncode}")
        try:
            return json.loads(r.stdout)
        except ValueError:
            raise reminders.ReminderError("bad-output") from None

    def snapshot(self, list_name: str, create: bool = True) -> tuple[str, dict[str, reminders.Remote]]:
        """create=False(미리보기): 목록이 없으면 만들지 않고 빈 결과."""
        data = self._run("read" if create else "peek", list_name)
        items = {}
        for e in data.get("entries") or []:
            mod = float(e.get("modified") or 0) or None
            items[str(e["rid"])] = reminders.Remote(str(e["rid"]), str(e.get("title") or ""), str(e.get("notes") or ""),
                                                    bool(e.get("done")), mod)
        return str(data.get("list") or ""), items

    def apply(self, list_name: str, ops: list[reminders.Op]) -> list[reminders.Result]:
        payload = json.dumps([{"op": o.op, "memo": o.memo_id, "rid": o.rid, "title": o.title, "notes": o.notes,
                               "due": -1 if o.due is None else o.due, "done": o.done} for o in ops],
                             ensure_ascii=False)
        out = self._run("write", list_name, payload)
        return [reminders.Result(int(r["memo"]), str(r.get("rid") or ""), bool(r.get("ok")), str(r.get("error") or ""))
                for r in out]
