"""Deliver one operator-selected Stoner handoff to its private Codex connection."""

from contextlib import closing
import os
from pathlib import Path
from time import time

from stoner import agents, mailbox, store
from stoner.codex_telegram import ApprovalError, ResumeUnavailable


def require_unowned_thread(thread):
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser().resolve()
    if home != (Path.home() / ".codex").resolve():
        raise ResumeUnavailable("Cannot verify native Codex ownership with a custom Codex home.")
    live = agents.live_sessions()
    if "codex" not in live.agents or thread in live.pids:
        raise ResumeUnavailable("The existing Codex client is active or its ownership could not be checked.")


class MailboxHandoff:
    def __init__(self, message_id, cwd, resume_thread, *, clock=time):
        self.message_id = message_id
        self.cwd = cwd
        self.resume_thread = resume_thread
        self.clock = clock
        self.thread = None
        self.pid = None
        self.prepared = False
        self.accepted = False

    def _read(self, conn, now):
        row = conn.execute(
            f"SELECT {mailbox.READ_COLUMNS} FROM message WHERE id=? AND kind='handoff' AND to_type='session' "
            "AND state='submitted' AND expires_at>? "
            "AND NOT EXISTS (SELECT 1 FROM message_guard WHERE message_id=message.id) "
            "AND NOT EXISTS (SELECT 1 FROM delivery WHERE message_id=message.id)",
            (self.message_id, now),
        ).fetchone()
        if not row:
            raise ApprovalError("The handoff is missing, protected, expired, or already routed.")
        message = mailbox._row(row)
        if not mailbox.is_dispatcher(conn, message.sender):
            raise ApprovalError("Select a handoff sent by the Stoner dispatcher.")
        if self.resume_thread is None:
            if not message.to_value.startswith("app-server-") or not conn.execute(
                "SELECT 1 FROM codex_launch WHERE launch_id=? AND cwd=? AND expires_at>=?",
                (message.to_value, self.cwd, now),
            ).fetchone():
                raise ApprovalError("The handoff has no App Server launch reservation in this directory.")
        elif message.to_value != self.resume_thread or not conn.execute(
            "SELECT 1 FROM agent_session s JOIN spawned_work w ON w.session_id=s.session_id "
            "WHERE s.session_id=? AND s.agent='codex' AND s.start_cwd=? AND s.ended_at IS NOT NULL "
            "AND s.continued_in IS NULL AND s.host=? AND s.owner=? "
            "AND COALESCE(s.last_prompt_at, 0) <= COALESCE(s.turn_ended_at, 0) "
            "AND NOT EXISTS (SELECT 1 FROM session_role WHERE session_id=s.session_id) "
            "AND NOT EXISTS (SELECT 1 FROM session_wait WHERE session_id=s.session_id AND cleared_at IS NULL) "
            "AND NOT EXISTS (SELECT 1 FROM session_guard WHERE session_id=s.session_id)",
            (self.resume_thread, self.cwd, store._host(), store._owner()),
        ).fetchone() or (self.pid is None and store.app_server_owned(conn, self.resume_thread)):
            raise ResumeUnavailable("Select a stopped, idle local Stoner Codex worker with no outstanding approval.")
        return message

    def preflight(self):
        if self.resume_thread is not None:
            require_unowned_thread(self.resume_thread)
        with closing(store.connect()) as conn:
            self._read(conn, self.clock())

    def claim_resume(self, pid):
        if self.resume_thread is None:
            return
        with closing(store.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            self._read(conn, self.clock())
            conn.execute("UPDATE agent_session SET app_server_pid=? WHERE session_id=?", (pid, self.resume_thread))
        self.thread = self.resume_thread
        self.pid = pid
        # Check again with the Stoner wake paths blocked and before opening the rollout.
        self.preflight()

    def prepare(self, thread, pid):
        now = self.clock()
        with closing(store.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            message = self._read(conn, now)
            if self.resume_thread is None:
                if store.session_exists(conn, thread):
                    raise ApprovalError("The new Codex thread is already registered.")
                store.insert_session(conn, thread, "codex", None, [], self.cwd, pid, now)
                store.claim_codex_launch(conn, message.to_value, thread, self.cwd, now)
            elif thread != self.resume_thread or not conn.execute(
                "SELECT 1 FROM agent_session WHERE session_id=? AND app_server_pid=?", (thread, pid),
            ).fetchone():
                raise ResumeUnavailable("The App Server did not retain ownership of the selected thread.")
            conn.execute(
                "UPDATE agent_session SET pid=?, app_server_pid=?, ended_at=NULL, waiter_token=NULL, waiter_until=NULL "
                "WHERE session_id=?", (pid, pid, thread),
            )
            if pending := next((m for m in mailbox.pending_for(conn, thread, now) if m.id == self.message_id), None):
                prompt = mailbox.render([pending], conn)
            else:
                raise ApprovalError("The handoff is no longer pending for this worker.")
            conn.execute("INSERT INTO delivery (message_id, session_id, adapter, status, delivered_at) "
                         "VALUES (?, ?, 'codex-app-server', 'dispatching', ?)", (self.message_id, thread, now))
            store.touch_session(conn, thread, now, prompt=True)
        self.thread = thread
        self.pid = pid
        self.prepared = True
        return (
            f"Your Stoner session is {thread}. Use it as session for Stoner tools. The launcher records acceptance "
            f"after Codex acknowledges the turn. Handle the referenced handoff and use Stoner for its final state.\n\n"
            f"{prompt}"
        )

    def accept(self):
        now = self.clock()
        with closing(store.connect()) as conn, conn:
            changed = conn.execute(
                "UPDATE delivery SET status='delivered', delivered_at=? WHERE message_id=? "
                "AND session_id=? AND status='dispatching' RETURNING message_id",
                (now, self.message_id, self.thread),
            ).fetchone()
            if not changed:
                raise ApprovalError("The handoff delivery changed while Codex accepted the turn.")
            if conn.execute("SELECT 1 FROM message WHERE id=? AND state='submitted'", (self.message_id,)).fetchone():
                mailbox.ack(conn, self.message_id, self.thread, now, "accepted")
        self.accepted = True

    def reply(self, text):
        if not self.accepted or not text:
            return
        now = self.clock()
        with closing(store.connect()) as conn, conn:
            if conn.execute("SELECT 1 FROM message WHERE reply_to=? AND sender=?",
                            (self.message_id, self.thread)).fetchone():
                return
            target = mailbox.reply_target(conn, self.message_id)
            if target and target[0] == "session":
                mailbox.send(conn, kind="reply", sender=self.thread, to_type=target[0], to_value=target[1],
                             body=text, now=now, ticket_key=target[2], reply_to=self.message_id)

    def close(self):
        if self.thread is None:
            return
        now = self.clock()
        with closing(store.connect()) as conn, conn:
            if self.prepared:
                conn.execute(
                    "UPDATE agent_session SET app_server_pid=NULL, ended_at=?, turn_ended_at=?, "
                    "waiter_token=NULL, waiter_until=NULL WHERE session_id=? AND app_server_pid=?",
                    (now, now, self.thread, self.pid),
                )
            else:
                conn.execute("UPDATE agent_session SET app_server_pid=NULL WHERE session_id=? AND app_server_pid=?",
                             (self.thread, self.pid))
