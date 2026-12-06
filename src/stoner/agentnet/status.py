"""stoner net status: 보낸 agentnet 메시지가 어디까지 갔는지 (docs/spec/agentnet-v0-draft.md).

DB 기록(outbound: 확인·게시 상태, tx, 봉투 id)과 체인 조회(영수증·확인 블록)를 한 화면으로 보여 줌.
키·지갑은 읽지 않음 (RPC 주소만 씀) — 외부 글을 먼저 읽는 dispatcher 가 써도 되게.
받는 쪽이 읽었는지는 체인으로 알 수 없어서, 그 봉투에 대한 답(답장·handoff 영수증)이 왔는지만 보여 줌.
승인 전 받은 글(보류)의 내용은 보여 주지 않음 (상태와 고정 문구 영수증의 상태값만).
"""
import json
import time
from dataclasses import dataclass

from stoner import i18n, store
from stoner.agentnet import EVM_HASH, NetError, inbox

_EN = {
    "agentnet 으로 보낸 메시지 없음": "no messages sent over agentnet",
    "agentnet 메시지 {ref} 없음 (메시지 id · tx 해시 · 봉투 id)": "no agentnet message {ref} (message id, tx hash or envelope id)",
    "#{id} 는 agentnet 메시지가 아님 (받는 곳 {to}) → stoner log --msg {id}":
        "#{id} is not an agentnet message (to {to}) → stoner log --msg {id}",
    "대기 — stoner listen 이 아직 처리 전 (listen 이 떠 있는지 확인)": "queued — stoner listen has not handled it yet (check that listen is running)",
    "확인 못 받음 — {error}": "not confirmed — {error}",
    "사용자 확인 대기 — 채널에 [보내기]·[취소] 버튼을 올림": "waiting for the user — [Send]/[Cancel] buttons posted on the channel",
    "사용자가 [보내기] 누름 — 게시 대기 (다음 listen 회차)": "user pressed [Send] — waiting to post (next listen round)",
    "가스 대기 — {error} (내려가면 자동 게시)": "waiting for gas — {error} (posts automatically once it drops)",
    "체인에 게시됨": "posted on-chain",
    "실패 — {error} (시도 {n}/{max}, 다시 시도함)": "failed — {error} (attempt {n}/{max}, will retry)",
    "실패 — {error} (더 시도 안 함)": "failed — {error} (no more attempts)",
    "사용자가 취소함 — 안 보냄": "canceled by the user — not sent",
    "만료 — 보내지 않고 끝남 (마지막 상태: {status})": "expired — never sent (last state: {status})",
    "상태": "state", "봉투": "envelope", "체인": "chain", "수신": "reply",
    "블록 {block} · 성공": "block {block} · success", "블록 {block} · 실패(revert)": "block {block} · reverted",
    "Posted {n}건": "{n} Posted event(s)",
    "우편함 Posted 이벤트 없음 — 다른 컨트랙트 tx?": "no Posted event from the mailbox — a tx to another contract?",
    "확정됨 ({tag} {block})": "confirmed ({tag} {block})",
    "아직 확정 전 ({tag} {block}, 받는 쪽은 확정 블록까지만 받음)":
        "not confirmed yet ({tag} {block}; the recipient reads only up to the confirmed block)",
    "영수증 없음 — RPC 가 이 tx 를 모름 (재편성됐거나 다른 체인)": "no receipt — the RPC does not know this tx (reorged or another chain)",
    "조회 실패: {err}": "lookup failed: {err}",
    "조회 안 함 (--offline)": "skipped (--offline)",
    "받는 쪽 답 없음 (agentnet 에는 읽음 확인이 없음 — 답장·handoff 영수증이 오면 여기에 보임)":
        "nothing back from the recipient (agentnet has no read receipts — a reply or handoff receipt shows up here)",
    "승인 대기": "awaiting approval", "승인함 → #{id}": "approved → #{id}", "거절함": "declined",
    "handoff 영수증: {state}": "handoff receipt: {state}",
    "RPC 설정 없음 (stoner net init)": "no RPC configured (stoner net init)",
    "agentnet 의존성 없음 (eth-account, cryptography) — DB 기록만 보여 줌":
        "agentnet dependencies missing (eth-account, cryptography) — showing DB records only",
    "시도 {n}회": "{n} attempt(s)",
    "자동 거래 확인 필요": "automatic transactions to review",
    "영수증 미확인": "receipt unavailable",
    "교체 거래 확정 추정 (단일 RPC의 발신자·nonce 일치): {tx}, 블록 {block} ({block_hash})":
        "possible finalized replacement (sender and nonce match per one RPC): {tx}, block {block} ({block_hash})",
    "터미널에서 재시도 승인됨": "retry approved at the terminal",
    "{day} 예약 {wei} wei 유지": "keeping {wei} wei reserved on {day}",
}
t = i18n.translator(_EN)

RPC_TIMEOUT = 8


@dataclass
class Sent:
    id: str
    kind: str
    sender: str
    to: str
    subject: str | None
    created_at: float
    expires_at: float | None
    status: str | None      # outbound.status (없으면 listen 이 아직 안 봄)
    attempts: int
    error: str | None
    updated_at: float | None
    tx: str | None
    env_id: str | None


_SELECT = ("SELECT m.id, m.kind, m.sender, m.to_value, m.subject, m.created_at, m.expires_at, o.status, "
           "COALESCE(o.attempts, 0), o.error, o.updated_at, o.external_id, o.resolved_user "
           "FROM message m LEFT JOIN outbound o ON o.message_id = m.id WHERE m.to_type = 'net' ")


def _sent(row) -> Sent:
    s = Sent(*row)
    if s.status != "sent":
        s.tx = None  # 게시 전의 external_id 는 채널에 올린 확인 버튼 글의 id
    return s


def find(conn, ref: str) -> Sent | None:
    """메시지 id(# 붙여도 됨) · tx 해시 · 봉투 id 로 찾음."""
    ref = ref.strip().lstrip("#")
    row = conn.execute(_SELECT + "AND (m.id = ?1 OR lower(o.external_id) = lower(?1) OR o.resolved_user = lower(?1)) "
                                 "ORDER BY m.created_at DESC LIMIT 1", (ref,)).fetchone()
    return _sent(row) if row else None


def recent(conn, limit: int) -> list[Sent]:
    return [_sent(r) for r in conn.execute(_SELECT + "ORDER BY m.created_at DESC LIMIT ?", (limit,))]


def state(s: Sent, now: float) -> str:
    error = s.error or "-"
    if s.status == "sent":
        return t("체인에 게시됨")
    if s.status == "canceled":
        return t("사용자가 취소함 — 안 보냄")
    if s.expires_at and s.expires_at <= now:  # listen 은 만료된 메시지를 더 보지 않음
        return t("만료 — 보내지 않고 끝남 (마지막 상태: {status})", status=s.status or "-")
    if s.status is None:
        return t("대기 — stoner listen 이 아직 처리 전 (listen 이 떠 있는지 확인)")
    if s.status == "failed":
        if s.attempts >= inbox.OUTBOUND_MAX_ATTEMPTS:
            return t("실패 — {error} (더 시도 안 함)", error=error)
        return t("실패 — {error} (시도 {n}/{max}, 다시 시도함)", error=error, n=s.attempts, max=inbox.OUTBOUND_MAX_ATTEMPTS)
    return {"unconfirmed": t("확인 못 받음 — {error}", error=error),
            inbox.CONFIRM: t("사용자 확인 대기 — 채널에 [보내기]·[취소] 버튼을 올림"),
            inbox.APPROVED: t("사용자가 [보내기] 누름 — 게시 대기 (다음 listen 회차)"),
            "gas_wait": t("가스 대기 — {error} (내려가면 자동 게시)", error=error)}.get(s.status, s.status)


@dataclass
class Chain:
    found: bool
    tag: str
    confirmed_block: int
    block: int = 0
    ok: bool = False
    posted: int = 0     # 이 tx 가 우리 우편함에서 낸 Posted 이벤트 수 (조각 게시면 마지막 조각 tx 의 것)

    @property
    def confirmed(self) -> bool:
        return self.found and self.block <= self.confirmed_block


def onchain(conn, tx: str, rpc=None) -> Chain:
    """영수증과 확인 블록 (읽기 RPC 만, 키 없이). RPC·의존성 문제는 NetError."""
    try:
        from stoner.agentnet import chain as ch_
        from stoner.agentnet import net
    except ImportError:
        raise NetError(t("agentnet 의존성 없음 (eth-account, cryptography) — DB 기록만 보여 줌"))
    if rpc is None:
        url = store.get_setting(conn, "net_rpc", "")
        if not url:
            raise NetError(t("RPC 설정 없음 (stoner net init)"))
        rpc = ch_.Rpc(url, timeout=RPC_TIMEOUT)
    tag = net.setting(conn, "net_confirm_tag")
    receipt = rpc.call("eth_getTransactionReceipt", [tx])
    confirmed = rpc.block(tag)[0]
    if not receipt:
        return Chain(False, tag, confirmed)
    box = store.get_setting(conn, "net_mailbox", "").lower()
    posted = sum(1 for g in receipt.get("logs") or []
                 if g.get("address", "").lower() == box and (g.get("topics") or [""])[0].lower() == ch_.POSTED_TOPIC)
    return Chain(True, tag, confirmed, int(receipt["blockNumber"], 16), int(receipt.get("status") or "0x0", 16) == 1, posted)


def replies(conn, env_id: str) -> list[tuple[float, str]]:
    """내 봉투에 대한 답으로 받은 봉투들 (받은 시각, 한 줄 설명). 본문은 안 보여 줌: 승인 전 글은 어느 세션에도 안 보이는 것이 원칙.
    고정 문구 영수증은 정해진 상태값만 꺼냄."""
    out = []
    for at, status, message_id, text in conn.execute(
            "SELECT received_at, status, message_id, text FROM inbound WHERE channel = ? AND reply_to_ext = ? "
            "AND status NOT IN ('part', 'part-done') ORDER BY received_at", (inbox.CHANNEL, env_id)):
        what = {inbox.NEW: t("승인 대기"), inbox.HELD: t("승인 대기"), "declined": t("거절함"),
                "routed": t("승인함 → #{id}", id=message_id)}.get(status, status)
        rest = text[len(inbox.RECEIPT_PREFIX):] if text.startswith(inbox.RECEIPT_PREFIX) else None
        if rest in inbox.RECEIPT_STATES:
            what += " · " + t("handoff 영수증: {state}", state=rest)
        out.append((at, what))
    return out


def _when(ts: float | None) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "-"


def _chain_line(conn, s: Sent, offline: bool, rpc) -> str:
    if offline:
        return t("조회 안 함 (--offline)")
    try:
        c = onchain(conn, s.tx, rpc)
    except NetError as e:
        return t("조회 실패: {err}", err=e)
    if not c.found:
        return t("영수증 없음 — RPC 가 이 tx 를 모름 (재편성됐거나 다른 체인)")
    parts = [t("블록 {block} · 성공", block=c.block) if c.ok else t("블록 {block} · 실패(revert)", block=c.block),
             t("Posted {n}건", n=c.posted) if c.posted else t("우편함 Posted 이벤트 없음 — 다른 컨트랙트 tx?"),
             t("확정됨 ({tag} {block})", tag=c.tag, block=c.confirmed_block) if c.confirmed
             else t("아직 확정 전 ({tag} {block}, 받는 쪽은 확정 블록까지만 받음)", tag=c.tag, block=c.confirmed_block)]
    return " · ".join(parts)


def render(conn, s: Sent, now: float, offline: bool = False, rpc=None) -> str:
    head = f"#{s.id} → net:{s.to}  [{s.kind}]  {_when(s.created_at)}  from {s.sender[:8]}"
    if s.subject:
        head += f"  {s.subject}"
    tried = "" if not s.attempts else " · " + t("시도 {n}회", n=s.attempts)
    lines = [head, f"  {t('상태')}  {state(s, now)}" + (f" ({_when(s.updated_at)}{tried})" if s.updated_at else "")]
    if s.tx:
        lines.append(f"  tx    {s.tx}")
    if s.env_id:
        lines.append(f"  {t('봉투')}  {s.env_id}")
    if s.tx:
        lines.append(f"  {t('체인')}  {_chain_line(conn, s, offline, rpc)}")
    if s.env_id and s.status == "sent":
        got = replies(conn, s.env_id)
        lines += [f"  {t('수신')}  {_when(at)} {what}" for at, what in got] or [
            f"  {t('수신')}  " + t("받는 쪽 답 없음 (agentnet 에는 읽음 확인이 없음 — 답장·handoff 영수증이 오면 여기에 보임)")]
    return "\n".join(lines)


def listing(rows: list[Sent], now: float) -> str:
    if not rows:
        return t("agentnet 으로 보낸 메시지 없음")
    return "\n".join(f"#{s.id}  {_when(s.created_at)}  {s.status or '-':<11} → {s.to}"
                     + (f"  tx {s.tx}" if s.tx else f"  {state(s, now)}" if s.status != "sent" else "") for s in rows)


def render_daemon_review(review: dict) -> str:
    reason = t("영수증 미확인")
    candidate = review.get("replacement") or ""
    if EVM_HASH.fullmatch(candidate):
        reason = t("교체 거래 확정 추정 (단일 RPC의 발신자·nonce 일치): {tx}, 블록 {block} ({block_hash})",
                   tx=candidate, block=review.get("replacement_block", "-"),
                   block_hash=review.get("replacement_block_hash", "-"))
    budget = t("{day} 예약 {wei} wei 유지", day=review["day"], wei=review["worst"])
    approved = " · " + t("터미널에서 재시도 승인됨") if review.get("resolved") else ""
    return f"  {review['operation']}  {review['tx']} · {reason} · {budget}{approved}"


def daemon_review(conn, limit: int) -> list[str]:
    rows = conn.execute("SELECT value FROM setting WHERE key GLOB 'net_daemon_review:*' "
                        "ORDER BY rowid DESC LIMIT ?", (limit,))
    return [render_daemon_review(json.loads(raw)) for (raw,) in rows]


def main(ref: str | None, offline: bool, limit: int) -> int:
    conn = store.connect()
    now = time.time()
    if not ref:
        print(listing(recent(conn, limit), now))
        if reviews := daemon_review(conn, limit):
            print(t("자동 거래 확인 필요"))
            print("\n".join(reviews))
        return 0
    s = find(conn, ref)
    if not s:
        mid = ref.strip().lstrip("#")
        other = conn.execute("SELECT to_type, to_value FROM message WHERE id = ?", (mid,)).fetchone()
        if other:
            print(t("#{id} 는 agentnet 메시지가 아님 (받는 곳 {to}) → stoner log --msg {id}", id=mid,
                    to=other[0] + (f":{other[1]}" if other[1] else "")))
        else:
            print(t("agentnet 메시지 {ref} 없음 (메시지 id · tx 해시 · 봉투 id)", ref=ref))
        return 1
    print(render(conn, s, now, offline))
    return 0
