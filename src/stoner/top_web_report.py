"""Generate and archive weekly reports and work receipts as HTML without blocking the dashboard."""
import base64
import hashlib
import os
import re
import secrets
import tempfile
import threading
import time
from concurrent.futures import Future
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from stoner import digest, features, i18n, incident, memo, palettes, store, top_web_data, worklog
from stoner.top_web_write import Rejected


SCRIPT_HASH = base64.b64encode(hashlib.sha256(digest.WORK_JS.encode()).digest()).decode()
DOCUMENT_CSP = (f"default-src 'none'; script-src 'sha256-{SCRIPT_HASH}'; style-src 'unsafe-inline'; "
                "img-src data:; base-uri 'none'; form-action 'none'")
REPORT_ID = r"weekly-[0-9]{4}-[0-9]{2}-[0-9]{2}-[A-Za-z0-9_-]{16}"
RECEIPT_ID = r"receipt-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{4}-[0-9]{2}-[0-9]{2}-[A-Za-z0-9_-]{16}"
# The receipt is a fixed template without scripts.
RECEIPT_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'"
RECEIPT_MAX_DAYS = 366


def _redact(value):
    if isinstance(value, str):
        return incident.scrub_credentials(value)
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()}
    return value


def _open_report(conn, summarize):
    """Check that reports can run and pick the summary command: (language, command)."""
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
    return language, command


def _build(summarize, day=None):
    """day 가 든 주(월~일)의 리포트. None 이면 이번 주."""
    with closing(store.connect_readonly(timeout=0.4)) as conn:
        language, command = _open_report(conn, summarize)
        with i18n.using_language(language):
            now = time.time()
            start, end, label = digest.period("weekly", day or date.fromtimestamp(now), False)
            data = worklog.build(conn, "weekly", start, end, label, now, read_only=True)
            vis_memos = f"NOT {memo.APPROVED_SQL} AND NOT EXISTS (SELECT 1 FROM inbound WHERE memo_id = memo.id)"
            visible_memos = {mid for (mid,) in conn.execute(f"SELECT id FROM memo WHERE {vis_memos}")}
            data["memos"] = [item for item in data["memos"] if item["id"] in visible_memos and item["body"].strip()]
            for session in data["sessions"]:
                session["memos"] = [body.splitlines()[0] for (body,) in conn.execute(
                    f"SELECT body FROM memo WHERE author = ? AND created_at >= ? AND created_at < ? AND {vis_memos} "
                    "ORDER BY created_at", (session["id"], start, end),
                ) if body.strip()]
            jira_base = (os.environ.get("STONER_JIRA_URL") or store.get_setting(conn, "jira_url", "")).rstrip("/")
            items = [item for group in data["groups"] for item in group["items"]]
            data["references"] = top_web_data._related_urls(
                [pr["url"] for item in items for pr in item["merged"] + item["open_now"]],
                [item["ticket"] for item in items], jira_base,
            )
            name, css = palettes.pick(conn)
    with i18n.using_language(language):
        data = _redact(data)
        warning = "reportSummaryFailed" if command and not worklog.summarize(data, command) else None
        data["palette"] = {"name": name, "css": css}
        document = digest.render_work_html(_redact(data), external_fonts=False).replace(
            "<head>", f'<head><meta http-equiv="Content-Security-Policy" content="{DOCUMENT_CSP}">'
            '<meta name="referrer" content="no-referrer"><base target="_blank">', 1,
        )
        return label, document, warning


def receipt_options(payload):
    """Check a receipt request: (first day or None, last day or None, summarize, short prompts).
    No dates means the last 30 days; otherwise both days, at most RECEIPT_MAX_DAYS apart."""
    if (not isinstance(payload, dict) or not {"summarize", "shortPrompts"} <= payload.keys() <= {
            "summarize", "shortPrompts", "from", "to"}
            or type(payload["summarize"]) is not bool or type(payload["shortPrompts"]) is not bool):
        raise ValueError
    days = [payload.get("from"), payload.get("to")]
    if days == [None, None]:
        return None, None, payload["summarize"], payload["shortPrompts"]
    if not all(isinstance(day, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day) for day in days):
        raise ValueError
    first, last = (date.fromisoformat(day) for day in days)
    if first > last or last - first >= timedelta(days=RECEIPT_MAX_DAYS):
        raise Rejected(400, "receiptPeriod")
    return first, last, payload["summarize"], payload["shortPrompts"]


def _build_receipt(first, last, summarize, short_prompts):
    from stoner import receipt
    with closing(store.connect_readonly(timeout=0.4)) as conn:
        language, command = _open_report(conn, summarize)
    with i18n.using_language(language):
        first, last = receipt.period(first, last, None, date.today())
        data, summarized = receipt.collect(first, last, command, short_prompts=short_prompts)
        document = receipt.render_html(_redact(data)).replace(
            "<head>", f'<head><meta http-equiv="Content-Security-Policy" content="{RECEIPT_CSP}">'
            '<meta name="referrer" content="no-referrer">', 1,
        )
        return f"{first.isoformat()}-{last.isoformat()}", document, "reportSummaryFailed" if summarized is False else None


class _Reports:
    """One background job at a time; finished HTML files stay in directory as history."""
    kind = ""
    pattern = ""
    sort_field = ""

    def __init__(self, directory: Path):
        self.directory = directory
        self.future = None

    def _options(self, payload):
        raise NotImplementedError

    def _build(self, *options):
        raise NotImplementedError

    def _entry(self, path):
        raise NotImplementedError

    def _publish(self, options):
        period, document, warning = self._build(*options)
        report_id = f"{self.kind}-{period}-{secrets.token_urlsafe(12)}"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        # A report becomes visible in history only after the entire file is saved.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, delete=False) as file:
            pending = Path(file.name)
            try:
                file.write(document)
                file.close()
                pending.replace(self.directory / f"{report_id}.html")
            finally:
                pending.unlink(missing_ok=True)
        return {"state": "published", "id": report_id, "warning": warning}

    def start(self, payload):
        options = self._options(payload)
        if self.future is not None and not self.future.done():
            raise Rejected(409, "reportBusy")
        self.future = future = Future()

        def run():
            try:
                future.set_result(self._publish(options))
            except Exception as exc:
                future.set_exception(exc)

        threading.Thread(target=run, daemon=True).start()
        return {"state": "generating"}

    def status(self):
        if self.future is None:
            return None
        if not self.future.done():
            return {"state": "generating"}
        try:
            return self.future.result()
        except Rejected as exc:
            return {"state": "failed", "error": exc.code}
        except OSError:
            return {"state": "failed", "error": "reportSaveFailed"}
        except Exception:
            return {"state": "failed", "error": "reportGenerateFailed"}

    def history(self):
        reports = []
        for path in self.directory.glob(f"{self.kind}-*.html"):
            if not re.fullmatch(self.pattern, path.stem) or path.is_symlink():
                continue
            try:
                if path.is_file():
                    reports.append(self._entry(path))
            except FileNotFoundError:
                continue
        return sorted(reports, key=lambda report: (report[self.sort_field], report["publishedAt"]), reverse=True)

    def document(self, report_id):
        path = self.directory / f"{report_id}.html"
        if path.is_symlink():
            raise FileNotFoundError
        return path.read_bytes()


class WeeklyReport(_Reports):
    kind = "weekly"
    pattern = REPORT_ID
    sort_field = "week"

    def _options(self, payload):
        """summarize 와, 고른 주에 든 아무 날 week (YYYY-MM-DD, 없으면 이번 주). 앞날·1년보다 먼 주는 거절."""
        if (not isinstance(payload, dict) or not {"summarize"} <= payload.keys() <= {"summarize", "week"}
                or type(payload["summarize"]) is not bool):
            raise ValueError
        week = payload.get("week")
        if week is None:
            return payload["summarize"], None
        if not isinstance(week, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", week):
            raise ValueError
        day, today = date.fromisoformat(week), date.today()
        if day > today or today - day >= timedelta(days=RECEIPT_MAX_DAYS):
            raise Rejected(400, "weeklyPeriod")
        return payload["summarize"], day

    def _build(self, summarize, day):
        period, document, warning = _build(summarize, day)
        return period[:10], document, warning

    def _entry(self, path):
        return {"id": path.stem, "week": path.stem[7:17], "publishedAt": path.stat().st_mtime}


class ReceiptReport(_Reports):
    kind = "receipt"
    pattern = RECEIPT_ID
    sort_field = "end"

    def _options(self, payload):
        return receipt_options(payload)

    def _build(self, first, last, summarize, short_prompts):
        return _build_receipt(first, last, summarize, short_prompts)

    def _entry(self, path):
        return {"id": path.stem, "start": path.stem[8:18], "end": path.stem[19:29], "publishedAt": path.stat().st_mtime}
