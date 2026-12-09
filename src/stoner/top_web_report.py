"""Generate and archive weekly HTML reports without blocking the dashboard."""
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
from datetime import date
from pathlib import Path

from stoner import digest, features, i18n, incident, memo, palettes, store, top_web_data, worklog
from stoner.top_web_write import Rejected


SCRIPT_HASH = base64.b64encode(hashlib.sha256(digest.WORK_JS.encode()).digest()).decode()
DOCUMENT_CSP = (f"default-src 'none'; script-src 'sha256-{SCRIPT_HASH}'; style-src 'unsafe-inline'; "
                "img-src data:; base-uri 'none'; form-action 'none'")
REPORT_ID = r"weekly-[0-9]{4}-[0-9]{2}-[0-9]{2}-[A-Za-z0-9_-]{16}"


def _redact(value):
    if isinstance(value, str):
        return incident.scrub_credentials(value)
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()}
    return value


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


class WeeklyReport:
    def __init__(self, directory: Path):
        self.directory = directory
        self.future = None

    def _publish(self, summarize):
        period, document, warning = _build(summarize)
        report_id = f"weekly-{period[:10]}-{secrets.token_urlsafe(12)}"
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
        if not isinstance(payload, dict) or payload.keys() != {"summarize"} or type(payload["summarize"]) is not bool:
            raise ValueError
        if self.future is not None and not self.future.done():
            raise Rejected(409, "reportBusy")
        self.future = future = Future()

        def run():
            try:
                future.set_result(self._publish(payload["summarize"]))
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
        for path in self.directory.glob("weekly-*.html"):
            if not re.fullmatch(REPORT_ID, path.stem) or path.is_symlink():
                continue
            try:
                if path.is_file():
                    reports.append({"id": path.stem, "week": path.stem[7:17], "publishedAt": path.stat().st_mtime})
            except FileNotFoundError:
                continue
        return sorted(reports, key=lambda report: (report["week"], report["publishedAt"]), reverse=True)

    def document(self, report_id):
        path = self.directory / f"{report_id}.html"
        if path.is_symlink():
            raise FileNotFoundError
        return path.read_bytes()
