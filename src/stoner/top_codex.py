"""A foreground Top can own one ephemeral Codex App Server thread.

Only the process that opened the stdio connection can answer its requests. No DB
row, mailbox event, CLI session ID or Telegram token is an App Server capability.
The HTTP loop and the frame consumer run on the same thread.
"""

import json
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import threading
import time

from stoner import codex_telegram as rpc, guard_exception, i18n, incident, readonly, top_message, top_risk, top_web, top_web_write

t = i18n.translator(
    {
        "Codex 실행 파일을 찾지 못했습니다.": "Could not find the Codex executable.",
        "Codex 연결을 열지 못했습니다. 작업 폴더와 Codex 설정을 확인하세요.": "Could not connect to Codex. Check the working directory and Codex settings.",
        "Stoner DB를 열지 못했습니다. stoner status로 확인하세요.": "Cannot open the Stoner database. Check stoner status.",
        "Ctrl+C로 이 창과 임시 Codex 대화를 종료합니다.": "Press Ctrl+C to close this dashboard and its temporary Codex thread.",
    }
)

ENDPOINT = "/api/codex"
SCOPE_TTL = 15 * 60
SCOPE_USES = 3
ASK_FIELDS = ("token", "kind", "summary", "options", "details", "other", "tool", "path", "repeatable", "cancelsTurn", "until", "danger", "unknown")


def repeatable(command, cwd):
    """Only simple, literal local inspections. Check again on every use, including path policy."""
    # The local CLI renders argv as e.g. /bin/zsh -lc pwd or /bin/zsh -lc 'ls -la'.
    # Check the literal payload. Store and compare the entire original invocation on every use.
    wrapper = re.fullmatch(r"/bin/(?:bash|zsh|sh) -l?c (?:'([^']+)'|([a-z]+))", command)
    if wrapper:
        command = wrapper[1] or wrapper[2]
    return bool(
        re.fullmatch(r"(?:pwd|ls(?: -[al]+)?(?: [a-zA-Z0-9_][a-zA-Z0-9_./-]*)?|wc -l [a-zA-Z0-9_][a-zA-Z0-9_./-]*)", command)
        and ".." not in command
        and readonly.command(command, cwd)
    )


def stale():
    raise top_web_write.Rejected(409, "targetChanged")


class Thread:
    def __init__(self, cwd, send):
        self.cwd, self.send = cwd, send
        self.thread = self.turn = self.queued = self.scope = None
        self.closed = False
        self.sandbox = self.model = None
        self.revision = 0
        self.generation = 0
        self.history = []
        self.requests = {}
        self.pending = {}
        self.seen = set()
        self.resolving = {}
        self.commands = {}

    def _request(self, method, params, item=None):
        rid = secrets.token_hex(12)
        self.requests[rid] = (method, item, time.monotonic() + 30)
        self.send({"method": method, "id": rid, "params": params})
        self.revision += 1

    def initialize(self):
        self._request(
            "initialize",
            {"clientInfo": {"name": "stoner", "title": "Stoner Top", "version": "1"}, "capabilities": {"experimentalApi": True}},
        )

    def _record(self, text, stage, mine=False):
        item = {
            "id": secrets.token_hex(8),
            "subject": incident.scrub_credentials(text)[:8000],
            "time": time.time(),
            "mine": mine,
            "stage": stage,
            "kind": "message",
        }
        self.history.append(item)
        self.history = self.history[-60:]
        self.revision += 1
        return item

    def target(self):
        return {"to": self.thread, "turn": self.turn, "generation": self.generation}

    def _turn(self, item, body, steer=False, plan=False):
        params = {"threadId": self.thread, "input": [{"type": "text", "text": body}]}
        if steer:
            params["expectedTurnId"] = self.turn
        elif self.model:
            params["collaborationMode"] = {"mode": "plan" if plan else "default", "settings": {"model": self.model}}
        item["stage"] = "pending"
        self._request("turn/steer" if steer else "turn/start", params, item)

    def post(self, data):
        self.expire(time.time())
        if self.closed or not self.thread:
            stale()
        if not isinstance(data, dict):
            raise ValueError
        if data.keys() == {"revoke"}:
            if not self.scope or data["revoke"] != self.scope["id"]:
                stale()
            self.scope = None
            self.revision += 1
            return {"id": self.thread}
        if data.keys() == {"cancelQueued"}:
            if not self.queued or data["cancelQueued"] != self.queued[0]["id"]:
                stale()
            self.queued[0]["stage"] = "held"
            self.queued = None
            self.revision += 1
            return {"id": self.thread}
        if data.keys() == {"token", "text"} and all(isinstance(v, str) for v in data.values()):
            item = self._answer(data["token"], "text", text=data["text"].strip())
            return {"id": item["id"]}
        if data.keys() - {"confirm"} == {"token", "answer"} and all(isinstance(v, str) for v in data.values()):
            if data["answer"] == "scoped":
                raise ValueError
            card = self.pending.get(data["token"])
            if card and card["kind"] == "permission" and data["answer"] != "n" and top_risk.needs_word(card) and not top_risk.given(data):
                raise top_web_write.Rejected(400, "confirmDanger")
            self._answer(data["token"], data["answer"])
            return {"id": self.thread, "result": "✓"}
        if data.keys() - {*top_message.WRITER} != {"to", "turn", "generation", "mode", "body"} \
                or any(data.get(key, True) is not True for key in top_message.WRITER):
            raise ValueError
        if type(data["generation"]) is not int or any(data[k] != v for k, v in self.target().items()) or self.requests:
            stale()
        body, mode = data["body"], data["mode"]
        if not isinstance(body, str) or not body.strip() or len(body) > 4000:
            raise ValueError
        if top_message.decides(body):  # sent or queued, it would be read after the answer
            if any(card["kind"] == "permission" for card in self.pending.values()):
                raise top_web_write.Rejected(409, "decideInPrompt")
            if "prompted" in data:
                raise top_web_write.Rejected(409, "promptClosed")
        elif "sure" not in data and top_message.brief(body.strip()) and any(card["kind"] == "permission" for card in self.pending.values()):
            raise top_web_write.Rejected(409, "maybeDecision")
        can_start = not self.turn and (mode == "start" or (mode == "plan" and self.model))
        can_steer = mode == "steer" and self.turn and not self.pending
        if mode == "queue" and self.turn and not self.queued:
            item = self._record(body, "queued", True)
            asked = any(card["kind"] == "permission" for card in self.pending.values())  # it is read after the answer, also after a denial
            self.queued = (item, f"[{top_message.not_the_answer()}]\n{body}" if asked else body)
        elif can_start or can_steer:
            item = self._record(body, "pending", True)
            self._turn(item, body, steer=mode == "steer", plan=mode == "plan")
        else:
            stale()
        return {"id": item["id"]}

    def _answer(self, token, choice, *, text=None):
        card = self.pending.get(token)
        if not card or card["turn"] != self.turn:
            stale()
        if text is not None and not (card.get("other") and rpc.question_text(text.replace("\n", " "), 2000)):
            raise ValueError
        if card["kind"] == "choice":
            if text is None:
                if choice not in [str(i + 1) for i in range(len(card["options"]))]:
                    raise ValueError
                text = card["options"][int(choice) - 1]
            result = {"answers": {card["question"]: {"answers": [text]}}}
        else:
            if choice == "scope":
                if not card["repeatable"] or not repeatable(card["command"], self.cwd):
                    stale()
                self.scope = {
                    "id": secrets.token_hex(12),
                    "command": card["command"],
                    "left": SCOPE_USES,
                    "until": time.time() + SCOPE_TTL,
                    "deadline": time.monotonic() + SCOPE_TTL,
                    "turn": self.turn,
                }
                choice = "scoped"
            if choice == "scoped":
                if not self.scope or self.scope["command"] != card["command"] or self.scope["turn"] != self.turn:
                    stale()
                self.scope["left"] -= 1
                if not self.scope["left"]:
                    self.scope = None
            if choice == "n" and self.scope and self.scope["command"] == card["command"]:
                self.scope = None
            if choice not in ("y", "n", "scoped"):
                raise ValueError
            result = {"decision": card["negative"] if choice == "n" else "accept"}
        del self.pending[token]
        self.send({"id": card["rid"], "result": result})
        self.resolving[card["rid"]] = card["item"]
        if card["kind"] == "choice":
            return self._record(text, "decided", True)
        return self._record(card["summary"], "denied" if choice == "n" else "scoped" if choice == "scoped" else "decided")

    def _offer(self, frame):
        method, rid, params = frame["method"], frame["id"], frame.get("params")
        if type(rid) not in (int, str) or rid in self.seen:
            return
        self.seen.add(rid)
        token = secrets.token_urlsafe(18)
        now = time.time()
        card = {
            "id": secrets.token_hex(8),
            "rid": rid,
            "turn": self.turn,
            "until": now + rpc.TTL,
            "deadline": time.monotonic() + rpc.TTL,
            "token": token,
            "path": ENDPOINT,
        }
        if method == rpc.APPROVAL:
            choices = params.get("availableDecisions") if isinstance(params, dict) else None
            negative = rpc.negative_decision(choices)
            preview = rpc.command_preview(frame, self.thread, self.turn, self.cwd)
            if not preview or not negative or choices is not None and "accept" not in choices or len(self.pending) >= rpc.MAX_CARDS:
                if negative:
                    self.send({"id": rid, "result": {"decision": negative}})
                else:
                    self.send({"id": rid, "error": {"code": -32602, "message": "Unsupported decision"}})
                self._record(method, "declined")
                return
            command = params["command"]
            self.commands[params["itemId"]] = json.dumps(command, ensure_ascii=True)
            card.update(
                kind="permission",
                tool="Codex",
                summary=preview.split("\n", 1)[1],
                command=command,
                repeatable=repeatable(command, self.cwd),
                negative=negative,
                cancelsTurn=negative == "cancel",
                options=[],
                **top_risk.of_command("Bash", command if isinstance(command, str) else shlex.join(command), self.cwd),
            )
        elif method == rpc.QUESTION:
            question = rpc.question_preview(params, self.thread, self.turn)
            if not question or len(self.pending) >= rpc.MAX_CARDS:
                self.close()  # An error response can be interpreted as an empty answer.
                return
            qid, _, options = question
            prompt = params["questions"][0]
            summary = prompt["header"] + "\n" + prompt["question"]
            self._record(summary, "question")
            card.update(
                kind="choice",
                tool="Codex",
                summary=summary,
                question=qid,
                options=options,
                details=[option["description"] for option in prompt["options"]],
                other=prompt.get("isOther", False),
            )
        elif method in rpc.OTHER_APPROVAL:
            self.send({"id": rid, "result": rpc.OTHER_APPROVAL[method]})
            self._record(method, "declined")
            return
        else:
            self.send({"id": rid, "error": {"code": -32601, "message": "Unsupported request"}})
            return
        card["item"] = params["itemId"]
        self.pending[token] = card
        self.revision += 1
        if (
            card.get("repeatable")
            and self.scope
            and self.scope["turn"] == self.turn
            and self.scope["command"] == card["command"]
            and self.scope["until"] > now
        ):
            self._answer(token, "scoped")

    def _response(self, frame):
        previous = self.requests.pop(frame["id"], None)
        if not previous:
            return
        method, item, _ = previous
        result = frame.get("result")
        self.revision += 1
        if not isinstance(result, dict) or "error" in frame:
            if item:
                item["stage"] = "held"
            else:
                self.close()
        elif method == "initialize":
            self.send({"method": "initialized", "params": {}})
            self._request("thread/start", {"cwd": self.cwd, "ephemeral": True, "approvalsReviewer": "user"})
        elif method == "thread/start":
            try:
                self.thread = rpc.checked_thread(result, self.cwd)
            except rpc.ApprovalError:
                self.close()
                return
            self.sandbox = result["sandbox"]["type"]
            if isinstance(result.get("model"), str):
                self.model = result["model"]
        elif method == "turn/start":
            turn = (result.get("turn") or {}).get("id")
            if not isinstance(turn, str) or not turn:
                item["stage"] = "held"
                self.close()
                return
            self.turn = turn
            self.generation += 1
            item["stage"] = "started"
        elif method == "turn/steer":
            item["stage"] = "steered" if self.turn and result.get("turnId") == self.turn else "held"

    def read(self, frame):
        if self.closed:
            return
        self.expire(time.time())
        if self.closed:
            return
        if "id" in frame:
            if "method" in frame:
                self._offer(frame)
            else:
                self._response(frame)
            return
        method, params = frame.get("method"), frame.get("params", {})
        if not self.turn or params.get("threadId") != self.thread:
            return
        if method == "serverRequest/resolved":
            rid = params.get("requestId")
            item = self.resolving.pop(rid, None)
            for token, card in list(self.pending.items()):
                if card["rid"] == rid:
                    item = card["item"]
                    del self.pending[token]
                    break
            if item:
                self._record(self.commands.get(item, item), "resolved")
        elif method == "item/completed" and params.get("turnId") == self.turn:
            item = params.get("item", {})
            if item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                self._record(item["text"], "reply")
            if item.get("type") == "commandExecution" and item.get("status") in rpc.COMMAND_RESULTS:
                ref = item.get("id", "")
                self._record(self.commands.pop(ref, ref), item["status"])
        elif method == "turn/completed" and params.get("turn", {}).get("id") == self.turn:
            completed = params["turn"].get("status") == "completed"
            self._record(self.turn[:8], "turnDone" if completed else "turnStopped")
            self.turn = self.scope = None
            self.pending.clear()
            self.commands.clear()
            self.resolving.clear()
            self.generation += 1
            self.revision += 1
            if self.queued:
                item, body = self.queued
                self.queued = None
                if completed and not self.requests:
                    self._turn(item, body)
                else:
                    item["stage"] = "held"

    def expire(self, now):
        if self.scope and (self.scope["until"] <= now or self.scope["deadline"] <= time.monotonic()):
            self.scope = None
            self.revision += 1
        if any(deadline <= time.monotonic() for _, _, deadline in self.requests.values()):
            self.close()
            return
        for token, card in list(self.pending.items()):
            if card["until"] <= now or card["deadline"] <= time.monotonic():
                if card["kind"] == "choice":
                    self.close()
                    return
                self._answer(token, "n")

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.scope = self.turn = None
        self.pending.clear()
        self.commands.clear()
        self.resolving.clear()
        if self.queued:
            self.queued[0]["stage"] = "held"
            self.queued = None
        for _, item, _ in self.requests.values():
            if item:
                item["stage"] = "held"
        self.requests.clear()
        self.revision += 1

    def overlay(self, view, lang):
        """Project one connection into the existing list views, never into SQLite."""
        if not self.thread or view not in ("tasks", "sessions", "responses"):
            return []
        en = lang == "en"
        title = "Codex · " + (Path(self.cwd).name or self.cwd)
        if self.closed:
            state, label, tone = "failed", "Disconnected" if en else "연결 종료", "muted"
        elif self.pending:
            state, label, tone = "waiting-user", "Needs you" if en else "내 답 필요", "warn"
        elif self.turn or self.requests:
            state, label, tone = "working", "Running" if en else "진행 중", "accent"
        else:
            state, label, tone = "idle", "Ready" if en else "입력 대기", "muted"
        source = "Temporary thread" if en else "임시 대화"
        short_id = self.thread[:8]
        managed = {
            "history": self.history,
            "closed": self.closed,
            "busy": bool(self.requests),
            "plan": bool(self.model),
            "queued": self.queued[0]["id"] if self.queued else None,
            "scope": {k: self.scope[k] for k in ("id", "left", "until", "command")} if self.scope else None,
        }
        rows = []
        cards = list(self.pending.values())
        for card in cards if view == "responses" else [next(iter(cards), None)]:
            key = "codex:" + (card["id"] if view == "responses" else self.thread)
            if view == "tasks":
                cells = [label, "" if self.closed else "LIVE", title, "Codex", ""]
            elif view == "sessions":
                cells = [short_id, "codex", title, source, label, "", ""]
            else:
                kind = ("Permission" if en else "권한") if card["kind"] == "permission" else ("Choice" if en else "선택")
                cells = [kind, title, "Codex", ""]
            row = {
                "id": key,
                "cells": cells,
                "state": state,
                "tone": tone,
                "managed": managed,
                "links": [],
                "references": [],
                "filters": ["codex", label],
                "reason": source,
                "facts": [["Sandbox", self.sandbox], ["Folder" if en else "폴더", self.cwd]],
                "recipient": title,
                "message": self.target(),
                "pending": len(cards),
            }
            if card:
                row["ask"] = {k: card[k] for k in ASK_FIELDS if k in card}
                if not en and card["kind"] == "permission":
                    row["ask"]["summary"] = card["summary"].replace("Directory:", "폴더", 1).replace("\nCommand:", "\n명령", 1)
            rows.append(row)
        return rows


def _frames(stream, events):
    try:
        for line in stream:
            frame = json.loads(line)
            if not isinstance(frame, dict):
                break
            events.put(frame)
    except (ValueError, OSError, RecursionError):
        pass
    finally:
        events.put(None)


def _serve(web, proc, cwd):
    def send(frame):
        try:
            proc.stdin.write(json.dumps(frame) + "\n")
            proc.stdin.flush()
        except OSError:
            owner.close()
            raise

    events = Queue(maxsize=512)
    threading.Thread(target=_frames, args=(proc.stdout, events), daemon=True).start()
    owner = Thread(cwd, send)
    web.codex = owner
    web.timeout = 0.1
    owner.initialize()
    opened = False
    stopped = False
    while not web.stopping:
        for _ in range(128):
            try:
                frame = events.get(timeout=0 if opened else 0.1)
            except Empty:
                break
            if frame is None:
                owner.close()
                break
            try:
                owner.read(frame)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                owner.close()
            if owner.closed:
                break
        owner.expire(time.time())
        if owner.closed and not stopped:
            if not opened:
                raise OSError
            # Close the connection immediately, keeping the last known state visible to the operator.
            if proc.poll() is None:
                proc.terminate()
            stopped = True
        if owner.thread and not opened:
            url = f"{web.origin}/#{web.token}"
            if not top_web.open_browser(url):
                print(top_web.t("웹 열기: {url}", url=url), flush=True)
            print(t("Ctrl+C로 이 창과 임시 Codex 대화를 종료합니다."), flush=True)
            opened = True
        if opened:
            web.handle_request()


def run(root, interval):
    """Foreground-only. Do not resume a thread or expose the connection to the ordinary Top daemon."""
    if reason := guard_exception.blocker():
        raise SystemExit(reason)
    executable = shutil.which("codex")
    if not executable:
        raise SystemExit(t("Codex 실행 파일을 찾지 못했습니다."))
    try:
        cwd = str(Path(root or Path.cwd()).expanduser().resolve(strict=True))
        with top_web.Server(cwd, min(interval, 2), top_web.startup_language(), writable=True) as web:
            web.dashboard.get("tasks", "")
            with subprocess.Popen(
                [executable, "app-server", "--listen", "stdio://"],
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                start_new_session=True,
            ) as proc:
                try:
                    _serve(web, proc, cwd)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
    except KeyboardInterrupt:
        pass
    except (top_web.Unavailable, sqlite3.Error):
        raise SystemExit(t("Stoner DB를 열지 못했습니다. stoner status로 확인하세요.")) from None
    except (OSError, RuntimeError):
        raise SystemExit(t("Codex 연결을 열지 못했습니다. 작업 폴더와 Codex 설정을 확인하세요.")) from None
