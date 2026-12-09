"""Build a weekly Slack draft, then send that exact draft on explicit confirmation."""
import os
import secrets
import threading
import time
from concurrent.futures import Future
from contextlib import closing
from datetime import date

from stoner import digest, features, i18n, incident, memo, store, top_web_data, worklog
from stoner.top_web_write import Rejected


def _build(summarize):
    with closing(store.connect_readonly(timeout=0.4)) as conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] != store.SCHEMA_VERSION:
            raise Rejected(503, "schema")
        if not features.is_enabled(conn, "report"):
            raise Rejected(403, "reportDisabled")
        language = top_web_data.language(conn)
        with i18n.using_language(language):
            try:
                command = worklog.summarizer(conn, read_only=True) if summarize else None
            except SystemExit:
                raise Rejected(400, "reportSummaryUnapproved") from None
            if summarize and not command:
                raise Rejected(400, "reportNoSummaryCommand")
            now = time.time()
            start, end, label = digest.period("weekly", date.fromtimestamp(now), False)
            data = worklog.build(conn, "weekly", start, end, label, now, read_only=True)
            visible_memos = {
                mid for (mid,) in conn.execute(
                    f"SELECT id FROM memo WHERE NOT {memo.APPROVED_SQL} "
                    "AND NOT EXISTS (SELECT 1 FROM inbound WHERE memo_id = memo.id)"
                )
            }
    with i18n.using_language(language):
        data["memos"] = [item for item in data["memos"] if item["id"] in visible_memos and item["body"].strip()]
        warning = "reportSummaryFailed" if command and not worklog.summarize(data, command) else None
        return incident.scrub_credentials(digest.render_work_slack(data)), warning


def _publish(text):
    with closing(store.connect_readonly(timeout=0.4)) as conn:
        if not features.is_enabled(conn, "report"):
            raise Rejected(403, "reportDisabled")
        if not (os.environ.get("STONER_SLACK_WEBHOOK") or store.get_setting(conn, "slack_webhook", "")):
            raise Rejected(400, "reportNoWebhook")
        try:
            digest.post_slack(conn, {}, text)
        except SystemExit:
            raise Rejected(502, "reportSlackFailed") from None


class WeeklyReport:
    """One outstanding draft per server. Publishing consumes its confirmation."""

    def __init__(self):
        self.id = None
        self.state = None
        self.future = None
        self.text = None
        self.warning = None
        self.error = None

    def _start(self, state, action, argument):
        self.state = state
        self.future = future = Future()

        def run():
            try:
                future.set_result(action(argument))
            except Exception as exc:
                future.set_exception(exc)

        threading.Thread(target=run, daemon=True).start()

    def _result(self):
        if self.future is None or not self.future.done():
            return
        previous = self.state
        future, self.future = self.future, None
        try:
            result = future.result()
        except Rejected as exc:
            self.state, self.error = "failed", exc.code
        except Exception:
            self.state, self.error = "failed", "reportSlackFailed" if previous == "sending" else "reportGenerateFailed"
        else:
            if previous == "generating":
                self.state = "ready"
                self.text, self.warning = result
            else:
                self.state = "published"

    def preview(self, payload):
        if not isinstance(payload, dict) or payload.keys() != {"summarize"} or type(payload["summarize"]) is not bool:
            raise ValueError
        self._result()
        if self.future is not None:
            raise Rejected(409, "reportBusy")
        self.id = secrets.token_urlsafe(18)
        self.text = self.warning = self.error = None
        self._start("generating", _build, payload["summarize"])
        return self.status(self.id)

    def status(self, draft_id):
        if draft_id != self.id:
            raise Rejected(404, "reportMissing")
        self._result()
        return {"id": self.id, "state": self.state, "text": self.text, "warning": self.warning, "error": self.error}

    def publish(self, draft_id, payload):
        if payload != {"confirm": True} or payload.get("confirm") is not True:
            raise ValueError
        self.status(draft_id)
        if self.state in ("sending", "published"):
            return self.status(draft_id)
        if self.state != "ready":
            raise Rejected(409, "reportNotReady")
        self._start("sending", _publish, self.text)
        return self.status(draft_id)
