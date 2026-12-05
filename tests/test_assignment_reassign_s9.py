"""PR #154 review item 4: `--to new` outside the work root asks for an S9 approval card. Combined with `--reassign`
it is refused before any card exists (carrying the reassign through the card is a follow-up), and the task stays
with its current owner."""
from stoner import assignment, mailbox
from tests.test_operation_request import (  # noqa: F401
    DM, T0, dm, env, launcher, requests, send_fails, type_in,
)


def test_out_of_root_launch_with_reassign_is_refused_before_a_card(env, launcher, monkeypatch):  # noqa: F811
    c = env.conn
    type_in(env, dm(101, "review the build report"), T0)
    src, = c.execute("SELECT message_id FROM inbound WHERE external_id = ?", (f"{DM}:101",)).fetchone()
    with c:
        hid = mailbox.send(c, kind="handoff", sender="disp", to_type="session", to_value="agent-1",
                           body="review the build report", refs=[src], now=T0 + 1)
    task_id, = c.execute("SELECT id FROM task WHERE handoff_id = ?", (hid,)).fetchone()
    out = send_fails(monkeypatch, "review the build report", "--kind", "handoff", "--ref", src,
                     "--reassign", "--to", f"new:{env.outside}")
    assert "--reassign" in out, out
    assert requests(env) == [] and launcher == []
    assert assignment.latest(c, task_id)[:2] == (1, "agent-1")
