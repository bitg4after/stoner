"""agentnet 데몬 쪽: 키 보관, 체인에서 받기(확정 블록만), 보내기(확인 → 게시), 지출 한도 (docs/spec/agentnet-v0-draft.md).

에이전트는 키도 지갑도 갖지 않음. 키는 stoner 데몬(listen)만 읽음:
  macOS 키체인 서비스 stoner-agentnet-{wallet,sig,enc} (기본) 또는 STONER_NET_KEYFILE 의 JSON (0600, 테스트·리눅스).
outbound 를 channel='net' 으로 씀. resolved_user 칸에는 게시한 봉투 id 를 넣음 (답장 연결용).
"""
import datetime
import fcntl
import json
import os
import stat
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from stoner import guard, mailbox, store
from stoner.agentnet import EVM_HASH, NetError, inbox
from stoner.agentnet import chain as ch_
from stoner.agentnet import seal

SERVICES = {"wallet": "stoner-agentnet-wallet", "sig": "stoner-agentnet-sig", "enc": "stoner-agentnet-enc",
            "enc_prev": "stoner-agentnet-enc-prev",   # 키 교체 직전 암호화 키 (교체 중 오던 메시지를 열려고)
            "sig_next": "stoner-agentnet-sig-next",   # 교체 중인 새 키 — 체인에 올라간 게 확인되면 sig·enc 로 옮김
            "enc_next": "stoner-agentnet-enc-next"}
OPTIONAL = ("enc_prev", "sig_next", "enc_next")
DEFAULTS = {
    "net_poll_sec": "15",
    # 아래 기본값은 Bifrost 기준. 다른 체인은 scripts/agentnet/<network>.json 의 settings 가 init 때 덮어씀
    "net_symbol": "BFC",                 # 네이티브 토큰 (표시용)
    "net_max_fee_gwei": "3000",          # maxFeePerGas 상한 (Bifrost baseFee ≈ 1000 gwei 의 3배)
    "net_daily_spend_max": "100",        # 하루 지출(수수료+가스, 네이티브 토큰 단위) 상한
    "net_wallet_max": "100",             # 데몬 지갑 잔액 상한 (넘게 들어 있으면 알림)
    "net_confirm_tag": "finalized",      # 이 태그 블록까지만 받음 (Bifrost GRANDPA finalized ≈ 7~10초, Base safe ≈ 1분)
    "net_confirm_stall_sec": "100",      # 최신과 확인 블록의 시각 차가 이보다 크면 받기 멈춤 + 알림
    "net_log_chunk": "2000",
    "net_handoff_receipts": "off",       # on: 받은 handoff 의 상태(accepted·completed 등)를 보낸 에이전트에게 알림 (고정 문구, 확인 없이)
    "net_rpc_backup": "",                # 보조 RPC (쉼표로 여럿). 같은 구간 로그를 합집합으로 — 한 RPC 가 메시지를 숨기는 것 방지
    "net_attach_max_kb": "64",           # 첨부 합계 상한. 봉인이 15KB 를 넘으면 여러 tx 로 나눠 게시 (서버 없음, 비용은 조각 수만큼)
    "net_escrow": "",                    # StampEscrow 주소 (받는 사람 지정 우표, 선택). 비면 안 씀
    "net_stealth": "off",                # on: 주고받은 적 있는 상대에게는 받는 사람을 숨긴 태그로 게시 (보낸 사람은 여전히 공개)
    "net_session_keys": "off",           # on: 보낸 세션의 하위 키로 서명 (받는 쪽이 세션을 구분하고 답장이 그 세션 앞으로)
}
OUTBOUND_MAX_ATTEMPTS = inbox.OUTBOUND_MAX_ATTEMPTS
ALERT_EVERY = 6 * 3600


# 배포 정보 JSON(settings)이 정할 수 있는 키 — 그 밖은 무시
CONF_KEYS = {"net_symbol", "net_max_fee_gwei", "net_daily_spend_max", "net_wallet_max", "net_confirm_tag",
             "net_confirm_stall_sec", "net_start_block", "net_registry_kind", "net_adapter", "net_log_chunk",
             "net_rpc_backup", "net_poll_sec", "net_attach_max_kb"}
# 배포(체인·레지스트리·우편함)에 묶인 상태 — 배포가 바뀌면 지움. 키·차단 목록·선택 기능 on/off 는 남김
DEPLOYMENT_KEYS = ("net_agent_id", "net_cursor", "net_cursor_hash", "net_receive_quarantine", "net_start_block",
                   "net_registry_kind", "net_adapter", "net_rpc_backup", "net_vault", "net_escrow", "net_log_chunk",
                   "net_polled_at")
# 지출 장부·우표 대기열·영수증 기록은 지우지 않고 배포별 키(inbox.dkey)로 따로 둠


def reset_deployment(conn) -> None:
    """배포가 바뀔 때: 에이전트 번호·커서·게시 계획을 비움 (장부·우표 대기열·영수증은 배포별 키라 그대로 남음).
    확인 대기·게시 중이던 net: 메시지는 새 배포 기준으로 다시 확인받음."""
    with conn:
        for k in DEPLOYMENT_KEYS:
            conn.execute("DELETE FROM setting WHERE key = ?", (k,))
        conn.execute("DELETE FROM setting WHERE key LIKE ?", (PLAN + "%",))
        conn.execute("UPDATE outbound SET status = 'unconfirmed', error = '배포가 바뀜 — 다시 확인' "
                     "WHERE channel = ? AND status IN ('confirm', 'approved', 'gas_wait', 'pending')", (inbox.CHANNEL,))


def setting(conn, key: str) -> str:
    return store.get_setting(conn, key, DEFAULTS.get(key, ""))


# ---------- 키 ----------

@dataclass
class Keys:
    wallet: bytes
    sig: bytes
    enc: bytes
    enc_prev: bytes | None = None
    sig_next: bytes | None = None
    enc_next: bytes | None = None

    @property
    def address(self) -> str:
        return ch_.address_of(self.wallet)

    @property
    def sig_pub(self) -> bytes:
        return seal.sig_public(self.sig)

    @property
    def enc_pub(self) -> bytes:
        return seal.enc_public(self.enc)


def _keyfile() -> Path | None:
    p = os.environ.get("STONER_NET_KEYFILE")
    return Path(p).expanduser() if p else None


class PartialKeys(NetError):
    """키 일부만 있음 — 새로 만들면 지갑을 덮어쓸 수 있어 멈춤."""


def _raw_keys() -> dict[str, str]:
    f = _keyfile()
    if f:
        return {k: v for k, v in json.loads(f.read_text()).items() if v} if f.exists() else {}
    from stoner.channels import keychain
    return {k: v for k in SERVICES if (v := keychain.get(SERVICES[k]))}


def load_keys() -> Keys | None:
    d = _raw_keys()
    core = [k for k in ("wallet", "sig", "enc") if d.get(k)]
    if not core:
        return None
    if len(core) < 3:
        raise PartialKeys(f"agentnet 키 일부만 있음 ({', '.join(core)}) — 지갑을 덮어쓰지 않게 멈춤. "
                          "키체인·키 파일을 복구하거나 남은 지갑 잔액을 옮긴 뒤 지울 것")
    return Keys(*(bytes.fromhex(d[k]) for k in ("wallet", "sig", "enc")),
                *(bytes.fromhex(d[k]) if d.get(k) else None for k in OPTIONAL))


def save_keys(k: Keys, only: tuple[str, ...] | None = None) -> None:
    """기존 키를 덮어씀 (rotate 전용). 키 파일은 통째로 원자적으로, 키체인은 항목별 (only 만)."""
    f = _keyfile()
    if f:
        tmp = f.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({name: getattr(k, name).hex() for name in SERVICES if getattr(k, name)}, fh)
        os.replace(tmp, f)
        return
    from stoner.channels import keychain
    for name in only or tuple(SERVICES):
        val = getattr(k, name)
        if val:
            if not keychain.put(SERVICES[name], "stoner", val.hex()):
                raise NetError(f"키체인 저장 실패: {SERVICES[name]}")
        elif name in OPTIONAL:
            keychain.delete(SERVICES[name])


ROTATION = "net_rotation"  # 교체 tx 기록 {txs: [{h, nonce, raw}]} — 비밀 아님


def rotate_keys(conn, ctx: "Ctx") -> Keys:
    """서명·암호화 키 교체 (지갑은 그대로). 순서: ① 새 키를 *_next 로 먼저 저장 ② 체인에 올림(tx 를 보내기 전에 기록)
    ③ 활성화 (sig·enc 로 옮기고 직전 enc 는 enc_prev). 지난 교체가 끝나지 않았으면 같은 *_next 로 이어서 함.
    중간에 멈추면 recover_rotation 이 tx 결과를 보고 마저 옮기거나(실림) 기다리거나(모름) 버림(확실히 안 실림)."""
    k = ctx.keys
    if not (k.sig_next and k.enc_next):
        k.sig_next, k.enc_next = seal.new_secret(), seal.new_secret()
        save_keys(k, only=("sig_next", "enc_next"))
    state = {"txs": [], "at": time.time()}

    def on_sent(h, nonce=None, raw=None):
        state["txs"].append({"h": h, "nonce": nonce, "raw": raw})
        with conn:
            store.set_setting(conn, ROTATION, json.dumps(state))
    r = ctx.registry.set_keys(k.wallet, ctx.agent_id, seal.sig_public(k.sig_next), seal.enc_public(k.enc_next),
                              max_fee_wei(conn), on_sent=on_sent)
    with conn:
        add_spend(conn, r["cost"])
    ctx.keys = _promote(k)
    with conn:
        conn.execute("DELETE FROM setting WHERE key = ?", (ROTATION,))
    return ctx.keys


def _promote(k: Keys) -> Keys:
    new = Keys(k.wallet, k.sig_next, k.enc_next, k.enc)
    save_keys(new, only=("enc_prev", "sig", "enc"))  # 키체인: 직전 enc 를 먼저 남기고 새 키로
    save_keys(new, only=("sig_next", "enc_next"))    # 그다음 교체 중 표시를 지움
    return new


def _rotation_txs_dead(ctx: "Ctx", txs: list[dict]) -> bool:
    """기록한 교체 tx 가 모두 '확실히 안 실림'(실패했거나 그 nonce 가 다른 tx 로 소비됨)인지. 하나라도 실렸거나 모르면 False."""
    if not txs:
        return True  # 보낸 적 없음 (tx 를 보내기 전에 멈춤)
    mined = ctx.rpc.mined_nonce(ctx.keys.address)
    for tx in txs:
        try:
            ctx.rpc.wait_receipt(tx["h"], wait=1)
            return False  # 실림
        except ch_.Reverted:
            continue
        except ch_.Pending:
            if tx.get("nonce") is None or mined <= tx["nonce"]:
                if tx.get("raw") and not ctx.rpc.tx_known(tx["h"]):
                    ctx.rpc.rebroadcast(tx["raw"])
                return False  # 아직 모름 — 기다림
    return True


def recover_rotation(ctx: "Ctx", conn=None) -> None:
    """교체 중에 멈춘 흔적(*_next)이 있으면: 체인이 새 키면 활성화, 교체 tx 가 확실히 안 실렸으면 버림, 아니면 그대로 둠
    (다음 `stoner net rotate` 가 같은 새 키로 이어서 올림)."""
    k = ctx.keys
    if not (k.sig_next and k.enc_next) or not ctx.agent_id:
        return
    on_chain = ctx.registry.keys_of(ctx.agent_id)
    if on_chain == (seal.sig_public(k.sig_next), seal.enc_public(k.enc_next)):
        ctx.keys = _promote(k)
    else:
        try:
            txs = json.loads(store.get_setting(conn, ROTATION, "{}")).get("txs", []) if conn else None
        except ValueError:
            txs = None
        if txs is None or not _rotation_txs_dead(ctx, txs):
            return
        k.sig_next = k.enc_next = None
        save_keys(k, only=("sig_next", "enc_next"))
    if conn:
        with conn:
            conn.execute("DELETE FROM setting WHERE key = ?", (ROTATION,))


def revoke_keys(conn, ctx: "Ctx") -> dict:
    """체인의 키를 비워 이 에이전트를 폐기 (받는 쪽은 서명을 믿지 않고, 게시도 막힘). 되돌리려면 rotate."""
    zero = b"" if isinstance(ctx.registry, ch_.Erc8004Registry) else b"\0" * 32
    r = ctx.registry.set_keys(ctx.keys.wallet, ctx.agent_id, zero, zero, max_fee_wei(conn))
    with conn:
        add_spend(conn, r["cost"])
    return r


def create_keys() -> Keys:
    if load_keys():  # 일부만 있으면 load_keys 가 PartialKeys 로 멈춤
        raise NetError("키가 이미 있음 (덮어쓰지 않음)")
    if _raw_keys():
        raise PartialKeys("agentnet 키 흔적이 남아 있음 — 새로 만들지 않음")
    k = Keys(seal.new_secret(), seal.new_secret(), seal.new_secret())
    f = _keyfile()
    if f:
        f.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"wallet": k.wallet.hex(), "sig": k.sig.hex(), "enc": k.enc.hex()}, fh)
        return k
    from stoner.channels import keychain
    for name, val in (("wallet", k.wallet), ("sig", k.sig), ("enc", k.enc)):
        if not keychain.put(SERVICES[name], "stoner", val.hex()):
            raise NetError(f"키체인 저장 실패: {SERVICES[name]}")
    return k


# ---------- 연결 ----------

@dataclass
class Ctx:
    rpc: ch_.Rpc
    registry: ch_.Registry
    mailbox: ch_.Mailbox
    chain_id: int
    agent_id: int
    keys: Keys

    @property
    def me(self) -> str:
        return ch_.agent_ref(self.chain_id, self.registry.address, self.agent_id)

    @property
    def tag(self) -> bytes:
        return ch_.to_tag(self.chain_id, self.registry.address, self.agent_id)


def context(conn, need_agent: bool = True) -> Ctx:
    rpc_url, reg, box = (store.get_setting(conn, k, "") for k in ("net_rpc", "net_registry", "net_mailbox"))
    if not (rpc_url and reg and box):
        raise NetError("agentnet 설정 없음 → stoner net init --rpc … --registry … --mailbox …")
    keys = load_keys()
    if not keys:
        raise NetError("agentnet 키 없음 → stoner net init")
    agent_id = int(store.get_setting(conn, "net_agent_id", "0") or 0)
    if need_agent and not agent_id:
        raise NetError("에이전트 등록 전 → stoner net register")
    chain_id = int(store.get_setting(conn, "net_chain_id", "0") or 0)
    rpc = ch_.Rpc(rpc_url, expected_chain_id=chain_id or None)  # 서명 때 RPC 체인이 설정과 다르면 거부
    if store.get_setting(conn, "net_registry_kind", "agentnet") == "erc8004":
        registry = ch_.Erc8004Registry(rpc, reg, store.get_setting(conn, "net_adapter", ""))
    else:
        registry = ch_.Registry(rpc, reg)
    ctx = Ctx(rpc, registry, ch_.Mailbox(rpc, box), chain_id, agent_id, keys)
    recover_rotation(ctx, conn)
    return ctx


REGISTRATION_TYPE = "https://eips.ethereum.org/EIPS/eip-8004#registration-v1"


def read_registration(uri: str) -> dict | None:
    """data:application/json;base64 등록 파일만 해석 (https·ipfs 는 가져오지 않음 — 외부 요청 없음)."""
    import base64
    prefix = "data:application/json;base64,"
    if not uri.startswith(prefix):
        return None
    try:
        doc = json.loads(base64.b64decode(uri[len(prefix):]))
    except ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def registration_uri(ctx: "Ctx", name: str, description: str, agent_id: int | None = None,
                     a2a: str | None = None) -> str:
    """ERC-8004 등록 파일 (data: URI, 따로 호스팅 안 함). services 의 agentnet 항목이 이 에이전트의 우편함.
    a2a: A2A Agent Card 주소가 있으면 services 에 함께 (다른 에이전트 생태계가 찾을 수 있게)."""
    import base64
    services = [{"name": "agentnet", "endpoint": f"eip155:{ctx.chain_id}:{ctx.mailbox.address.lower()}", "version": "0"}]
    if a2a:
        services.append({"name": "A2A", "endpoint": a2a, "version": "0.3.0"})
    doc = {"type": REGISTRATION_TYPE, "name": name, "description": description, "image": "",
           "services": services,
           "x402Support": False, "active": True,
           "registrations": ([{"agentId": agent_id, "agentRegistry": f"eip155:{ctx.chain_id}:{ctx.registry.address.lower()}"}]
                             if agent_id else [])}
    raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()
    return "data:application/json;base64," + base64.b64encode(raw).decode()


def max_fee_wei(conn) -> int:
    return int(float(setting(conn, "net_max_fee_gwei")) * ch_.GWEI)


def fmt(wei: int) -> str:
    return f"{wei / ch_.UNIT:.10f}".rstrip("0").rstrip(".")


def amount(conn, wei: int) -> str:
    return f"{fmt(wei)} {setting(conn, 'net_symbol')}"


# ---------- 지출 한도 ----------

def _today() -> str:
    return datetime.date.today().isoformat()


def _spend_key(conn, day: str) -> str:
    return inbox.dkey(conn, f"net_spend:{day}")


def _spent_on(conn, day: str) -> int:
    raw = store.get_setting(conn, _spend_key(conn, day), "")
    if raw:
        return int(raw)
    # 기존 배포별 단일 장부를 해당 날짜의 최초 갱신 때 이어받음.
    try:
        legacy = json.loads(store.get_setting(conn, inbox.dkey(conn, "net_spend"), "{}"))
        return int(legacy.get("wei", 0)) if legacy.get("day") == day else 0
    except ValueError:
        return 0


def spent_today(conn) -> int:
    return _spent_on(conn, _today())


def add_spend(conn, wei: int, day: str | None = None) -> None:
    """배포 및 날짜별 장부 갱신. 예약 정산은 처음 비용을 잡은 날짜에 기록."""
    day = day or _today()
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        store.set_setting(conn, _spend_key(conn, day), str(max(0, _spent_on(conn, day) + wei)))
        if own:
            conn.commit()
    except Exception:
        if own:
            conn.rollback()
        raise


def daily_max(conn) -> int:
    return int(float(setting(conn, "net_daily_spend_max")) * ch_.UNIT)


def _reserve_spend(conn, worst: int) -> str:
    """호출자가 쓰기 트랜잭션 안에서 예약과 거래 기록을 함께 커밋."""
    day = _today()
    spent = _spent_on(conn, day)
    limit = daily_max(conn)
    if spent + worst > limit:
        raise SpendLimit(f"하루 지출 한도: 오늘 {amount(conn, spent)} + 최대 {amount(conn, worst)} > "
                         f"{amount(conn, limit)}")
    store.set_setting(conn, _spend_key(conn, day), str(spent + worst))
    return day


# ---------- 받기 ----------

def _record(conn, ext: str, author: str, text: str, status: str, now: float, reply_to: str | None = None,
            to_session: str = "") -> None:
    """thread_ref 칸 = 받는 세션 ID (봉투 to_session 태그가 이 stoner 의 세션과 맞을 때만, 아니면 '')."""
    conn.execute("INSERT OR IGNORE INTO inbound (channel, external_id, thread_ref, author_id, author_name, text, "
                 "reply_to_ext, status, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (inbox.CHANNEL, ext, to_session, author, author, text, reply_to, status, now))


def session_for_tag(conn, keys: Keys, tag: str | None) -> str:
    """세션 태그 → 이 stoner 의 세션 ID (최근 30일 세션 중). 없으면 ''."""
    if not tag:
        return ""
    for (sid,) in conn.execute("SELECT session_id FROM agent_session WHERE last_seen_at > ? ORDER BY last_seen_at DESC",
                               (time.time() - 30 * 86400,)):
        if seal.session_key(keys.sig, sid)[1] == tag:
            return sid
    return ""


def session_signer(conn, keys: Keys, session_id: str | None) -> tuple[bytes, str] | None:
    if setting(conn, "net_session_keys") != "on" or not session_id or not store.session_exists(conn, session_id):
        return None
    return seal.session_key(keys.sig, session_id)


def ext_of(event_id: str, from_agent: int) -> str:
    """inbound.external_id = '<이벤트 id>.<보낸 에이전트 번호>' — 중복 제거를 보낸 에이전트별로 나눔
    (남이 같은 id 로 먼저 게시하거나 거부 행을 만들어도 진짜 봉투를 밀어내지 못하게)."""
    return f"{event_id}.{from_agent}"


def env_of(ext: str) -> str:
    return ext.split(".", 1)[0]


def process(conn, ctx: Ctx, ev: ch_.Posted, now: float) -> str:
    """Posted 로그 하나 → inbound 기록. 결과 상태 (new·rejected·dup)."""
    ext = ext_of(ev.id.hex(), ev.from_agent)
    if conn.execute("SELECT 1 FROM inbound WHERE channel = ? AND external_id = ?", (inbox.CHANNEL, ext)).fetchone():
        return "dup"
    sender = ch_.agent_ref(ctx.chain_id, ctx.registry.address, ev.from_agent)

    def reject(why: str) -> str:
        _record(conn, ext, sender, why, "rejected", now)
        return "rejected"

    if sender in inbox.blocked(conn):
        return reject("blocked")
    if ev.ptr.startswith("part:"):
        return _part(conn, ctx, ev, sender, now)
    if ev.ptr and not ev.inline:
        return reject("체인 밖 ptr 본문은 미지원 (조각 게시만)")
    if ch_.keccak(ev.inline) != ev.body_hash:
        return reject("bodyHash 불일치")
    try:
        try:
            env = seal.open_sealed(ev.inline, ctx.keys.enc)
        except NetError:
            if not ctx.keys.enc_prev:
                raise
            env = seal.open_sealed(ev.inline, ctx.keys.enc_prev)  # 키 교체 직전에 봉인된 메시지
        if (env.get("to"), env.get("from"), env.get("id")) != (ctx.me, sender, ev.id.hex()):
            raise NetError("봉투 from·to·id 가 체인 이벤트와 다름")
    except NetError as e:
        return reject(str(e))
    # 받는 사람 지정 우표: 내 앞으로 맡겨진 우표는 상대가 누구든 확인 (아는 상대 것은 바로 돌려주고, 처음 보는 상대는 필수).
    # 우표는 봉투 id 로 맡겨지므로 '맡긴 주소가 게시 블록 기준으로 보낸 에이전트의 owner·operator 인가'까지 봄
    # — 남이 같은 봉투 id 를 써서 다른 사람의 우표에 올라타거나 그 우표를 거절로 가져가지 못하게
    if ev.ts <= 0 or not EVM_HASH.fullmatch(ev.block_hash):
        raise NetError(f"게시 블록을 확인할 수 없음: {ev.block}")
    block = ch_.CanonicalBlock(blockHash=ev.block_hash, requireCanonical=True)
    esc = setting(conn, "net_escrow")
    stamp_state = None
    if esc:
        escrow = ch_.Escrow(ctx.rpc, esc)
        need = escrow.stamp_of(ctx.agent_id, block)
        depositor, paid, to_agent = escrow.deposit_of(ev.id, block)
        own = paid > 0 and to_agent == ctx.agent_id and escrow.can_post(ev.from_agent, depositor, block)
        known = sender in contacts(conn)
        if need and not known and not (own and paid >= need):
            return reject("우표 없음·부족")
        if own:
            stamp_state = "refund" if known else "held"
    # RPC 실패는 거부로 남기지 않고 올려 보냄 → 커서가 안 넘어가 다음 회차에 다시 처리
    sig_pub, _ = ctx.registry.keys_of(ev.from_agent, block)  # 게시 블록 기준 키 (그 뒤 교체·폐기와 무관)
    if sig_pub == b"\0" * 32:
        return reject("보낸 에이전트 키가 폐기됨")
    try:
        seal.verify(env, sig_pub, now, block_ts=ev.ts)
    except NetError as e:
        return reject(str(e))
    body = env.get("body") or ""
    text = (f"[{env['subject']}]\n" if env.get("subject") else "") + body
    try:
        files = seal.unpack_files(env.get("files"))
    except NetError as e:
        return reject(str(e))
    if files:  # 승인 전에는 격리 폴더에만 (세션에는 승인 뒤 경로만 전달)
        d = inbox.files_dir(ext)
        d.mkdir(parents=True, exist_ok=True)
        for name, data in files:
            (d / name).write_bytes(data)
            text += "\n" + f"첨부: {d / name} ({len(data)}B)"
    author = sender + (f"#{env['session_tag']}" if env.get("session_tag") else "")  # 답장이 그 세션 앞으로 가게
    _record(conn, ext, author, text, inbox.NEW, now, env.get("reply_to"),
            session_for_tag(conn, ctx.keys, env.get("to_session")))
    if stamp_state:  # 검증을 통과한 메시지의 우표만 추적 (아는 상대 것은 바로 돌려줌, 처음 보는 상대는 승인·거절 때)
        held = json.loads(store.get_setting(conn, inbox.dkey(conn, "net_stamp_held"), "{}"))
        held[ext] = now
        store.set_setting(conn, inbox.dkey(conn, "net_stamp_held"), json.dumps(held))
        if stamp_state == "refund":
            inbox._stamp_queue(conn, ext, "refund")
    return inbox.NEW


# ---------- 스텔스 태그 (P3) ----------

DAY = 86400


def contacts(conn) -> set[str]:
    """내가 보낸 적 있거나(게시 성공) 받아 승인한 적 있는 에이전트 (세션 태그 뗀 agentRef)."""
    out = {r[0].partition("#")[0] for r in conn.execute(
        "SELECT m.to_value FROM message m JOIN outbound o ON o.message_id = m.id WHERE m.to_type = 'net' AND o.status = 'sent'")}
    out |= {r[0].partition("#")[0] for r in conn.execute(
        "SELECT author_id FROM inbound WHERE channel = ? AND status = 'routed'", (inbox.CHANNEL,))}
    return out


def _enc_pub(ctx: Ctx, ref: str) -> bytes | None:
    chain_id, reg, agent_id = ch_.parse_ref(ref)
    if (chain_id, reg) != (ctx.chain_id, ctx.registry.address.lower()):
        return None
    _, enc = ctx.registry.keys_of(agent_id)
    return None if enc == b"\0" * 32 else enc


def watch_tags(conn, ctx: Ctx, days: range) -> list[bytes]:
    """받을 때 볼 태그: 공개 태그 + (스텔스 켜짐) 연락처마다 그날들의 스텔스 태그."""
    tags = [ctx.tag]
    if setting(conn, "net_stealth") != "on":
        return tags
    for ref in sorted(contacts(conn)):
        pub = _enc_pub(ctx, ref)
        if pub:
            shared = seal.pair_secret(ctx.keys.enc, pub)
            tags += [seal.stealth_tag(shared, ctx.me, d) for d in days]
    return tags


def send_tag(conn, ctx: Ctx, to: str, enc_pub: bytes, now: float) -> bytes:
    """보낼 태그: 스텔스가 켜져 있고 상대가 나에게 보낸 적 있으면(=상대가 나를 연락처로 봄) 스텔스, 아니면 공개."""
    chain_id, reg, agent_id = ch_.parse_ref(to)
    if setting(conn, "net_stealth") == "on" and conn.execute(
            "SELECT 1 FROM inbound WHERE channel = ? AND status = 'routed' AND (author_id = ? OR author_id LIKE ?)",
            (inbox.CHANNEL, to, to + "#%")).fetchone():
        return seal.stealth_tag(seal.pair_secret(ctx.keys.enc, enc_pub), to, int(now // DAY))
    return ch_.to_tag(chain_id, reg, agent_id)


def _with_backup(conn, ctx: Ctx, tags, lo: int, hi: int, events: list[ch_.Posted],
                 headers: dict[int, tuple[str, int]], log) -> list[ch_.Posted]:
    """보조 RPC 에서도 같은 구간을 읽어 합침. 서명·bodyHash 를 검증하므로 합집합이 안전. 보조가 더 많이 주면 알림용으로 기록."""
    urls = [u.strip() for u in setting(conn, "net_rpc_backup").split(",") if u.strip()]
    if not urls:
        return events
    seen = {(e.tx, e.log_index) for e in events}
    out = list(events)
    for url in urls:
        damaged: list[ch_.UnreadablePosted] = []
        try:
            extra = ch_.Mailbox(ch_.Rpc(url), ctx.mailbox.address).posted(tags, lo, hi, unreadable=damaged)
        except Exception as e:  # 보조 RPC 의 실패·깨진 로그는 받기를 멈추지 않음
            log(f"agentnet 보조 RPC 실패 ({url}): {e}")
            continue
        if damaged:
            log(f"⚠ agentnet 보조 RPC 손상 로그 {len(damaged)}건 ({url})")
        for ev in extra:
            if (ev.tx, ev.log_index) in seen:
                continue
            # 보조 RPC 의 로그는 그 블록 해시가 주 RPC 의 같은 번호 블록과 같을 때만 (다른 체인·갈래의 로그를 섞지 않게)
            if ev.block not in headers:
                try:
                    headers[ev.block] = _posted_header(ctx.rpc, ev.block)
                except NetError as e:
                    log(f"⚠ agentnet 보조 RPC 로그의 정규 헤더 확인 실패 ({url}): {e}")
                    continue
            block_hash, timestamp = headers[ev.block]
            if ev.block_hash.lower() != block_hash or timestamp <= 0:
                log(f"⚠ agentnet: 보조 RPC 로그의 블록 해시가 주 RPC 와 다름 — 버림 ({url}, 블록 {ev.block})")
                continue
            seen.add((ev.tx, ev.log_index))
            out.append(ev)
            log(f"⚠ agentnet: 주 RPC 에 없던 메시지를 보조 RPC 에서 받음 ({url}, 블록 {ev.block}) — 주 RPC 를 의심할 것")
    return out


PART_QUOTA = 256        # 보낸 에이전트마다 보관하는 미완성 조각 상한
PART_TTL = 3 * 86400    # 미완성 조각 보관 기한


def _part(conn, ctx: Ctx, ev: ch_.Posted, sender: str, now: float) -> str:
    """여러 tx 로 나눈 봉인의 조각. 다 모이면 이어 붙여 한 메시지로 처리. ptr = 'part:<i>/<n>:<봉투 id>'."""
    import base64
    try:
        idx, _, gid = ev.ptr[5:].partition(":")
        i, n = (int(x) for x in idx.split("/"))
        if not (0 <= i < n <= 64 and len(gid) == 64):
            raise ValueError
    except ValueError:
        _record(conn, ext_of(ev.id.hex(), ev.from_agent), sender, "조각 형식 틀림", "rejected", now)
        return "rejected"
    if ch_.keccak(ev.inline) != ev.body_hash:
        _record(conn, ext_of(ev.id.hex(), ev.from_agent), sender, "bodyHash 불일치", "rejected", now)
        return "rejected"
    pending = conn.execute("SELECT count(*) FROM inbound WHERE channel = ? AND status = 'part' AND author_id = ?",
                           (inbox.CHANNEL, sender)).fetchone()[0]
    if pending >= PART_QUOTA:  # 한 상대가 미완성 조각으로 보관함을 채우지 못하게
        _record(conn, ext_of(ev.id.hex(), ev.from_agent), sender, "미완성 조각 한도 초과", "rejected", now)
        return "rejected"
    conn.execute("INSERT OR IGNORE INTO inbound (channel, external_id, thread_ref, author_id, author_name, text, "
                 "reply_to_ext, status, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'part', ?)",
                 (inbox.CHANNEL, ext_of(ev.id.hex(), ev.from_agent), f"{i}/{n}", sender, sender,
                  base64.b64encode(ev.inline).decode(), gid, now))
    rows = conn.execute("SELECT thread_ref, text FROM inbound WHERE channel = ? AND status = 'part' AND reply_to_ext = ? "
                        "AND author_id = ?", (inbox.CHANNEL, gid, sender)).fetchall()
    parts = {int(r[0].split("/")[0]): r[1] for r in rows if r[0].endswith(f"/{n}")}
    if len(parts) < n:
        return "part"
    blob = b"".join(base64.b64decode(parts[k]) for k in range(n))
    conn.execute("UPDATE inbound SET status = 'part-done', text = '' WHERE channel = ? AND status = 'part' "
                 "AND reply_to_ext = ? AND author_id = ?", (inbox.CHANNEL, gid, sender))
    whole = ch_.Posted(ev.block, ev.tx, ev.log_index, ev.to_tag, ev.from_agent, bytes.fromhex(gid), ch_.keccak(blob),
                       blob, "", ev.block_hash, ev.ts)  # 마지막 조각의 블록 시각 기준
    return process(conn, ctx, whole, now)


def _posted_header(rpc: ch_.Rpc, block: int) -> tuple[str, int]:
    raw = rpc.call("eth_getBlockByNumber", [hex(block), False])
    try:
        timestamp = int(raw["timestamp"], 16)
        block_hash = raw["hash"]
        if int(raw["number"], 16) != block or timestamp < 0 or not EVM_HASH.fullmatch(block_hash):
            raise ValueError
    except (KeyError, TypeError, ValueError) as e:
        raise NetError(f"게시 블록 헤더를 확인할 수 없음: {block}") from e
    return block_hash.lower(), timestamp


def _unreadable_span(rpc: ch_.Rpc, lo: int, hi: int, unreadable: list[ch_.UnreadablePosted],
                     headers: dict[int, tuple[str, int]]) -> tuple[int, int] | None:
    """손상 로그의 높이를 확인할 수 없으면 조회 구간 전체를 재검증."""
    blocks = []
    for issue in unreadable:
        if issue.block is None or issue.block_hash is None:
            return lo, hi
        block = issue.block
        try:
            if block not in headers:
                headers[block] = _posted_header(rpc, block)
        except NetError:
            return lo, hi
        if headers[block][0] != issue.block_hash:
            return lo, hi
        blocks.append(block)
    return (min(blocks), max(blocks)) if blocks else None


def _receive_cursor(conn, ctx: Ctx, latest: int, confirmed: int, log) -> int:
    raw_cursor = store.get_setting(conn, "net_cursor", "")
    if not raw_cursor:
        return int(store.get_setting(conn, "net_start_block", str(confirmed))) - 1
    cursor = int(raw_cursor)
    saved_hash = store.get_setting(conn, "net_cursor_hash", "")
    if not saved_hash:
        return cursor
    if cursor <= latest:
        try:
            if _posted_header(ctx.rpc, cursor)[0] == saved_hash:
                return cursor
        except NetError:
            pass
    finalized = ctx.rpc.block_number("finalized")
    depth = max(1, confirmed - finalized)
    floor = min(cursor - 1, int(store.get_setting(conn, "net_start_block", "0")) - 1)
    rewind = min(cursor - depth, finalized)
    rewind = max(floor, rewind)
    block_hash = _posted_header(ctx.rpc, rewind)[0] if rewind >= 0 else ""
    with conn:
        store.set_setting(conn, "net_cursor", str(rewind))
        store.set_setting(conn, "net_cursor_hash", block_hash)
    log(f"⚠ agentnet 수신 커서 재조회: 블록 {cursor} → {rewind}")
    return rewind


def receive(conn, ctx: Ctx, now: float, log=print) -> int:
    """확정된 블록까지의 Posted 를 처리. 새로 보류할 메시지 수. 커서는 연속 검증한 블록의 번호와 해시를 저장."""
    tag = setting(conn, "net_confirm_tag")
    latest, latest_ts = ctx.rpc.block("latest")
    final, final_ts = ctx.rpc.block(tag)
    stall = float(setting(conn, "net_confirm_stall_sec"))
    if latest_ts - final_ts > stall:
        raise NetError(f"확인 정지: 최신 블록보다 {tag} 블록이 {latest_ts - final_ts}초 뒤처짐 (> {stall:.0f}초)")
    with conn:  # 기한 지난 미완성 조각 정리
        conn.execute("DELETE FROM inbound WHERE channel = ? AND status = 'part' AND received_at < ?",
                     (inbox.CHANNEL, now - PART_TTL))
    cursor = _receive_cursor(conn, ctx, latest, final, log)
    quarantine = json.loads(store.get_setting(conn, "net_receive_quarantine", "{}"))
    if quarantine and "through" not in quarantine:
        # 이전 기록은 가장 앞선 높이만 갖고 있어 이전 범위를 좁게 추측할 수 없음.
        quarantine["through"] = max(quarantine["block"], final)
        with conn:
            store.set_setting(conn, "net_receive_quarantine", json.dumps(quarantine))
    chunk = int(setting(conn, "net_log_chunk"))
    new = 0
    while cursor < final:
        lo, hi = cursor + 1, min(final, cursor + chunk)
        pending = quarantine.get("block")
        if pending is not None and lo < pending:
            hi = min(hi, pending - 1)
        repaired_hash = ""
        try:
            if setting(conn, "net_stealth") == "on":
                lo_ts = ctx.rpc.block(hex(cursor + 1))[1]
                hi_ts = final_ts if hi == final else ctx.rpc.block(hex(hi))[1]
                tags = watch_tags(conn, ctx, range(lo_ts // DAY - 1, hi_ts // DAY + 2))  # 보낸 쪽 시계 차이 ±1일
            else:
                tags = [ctx.tag]
            unreadable: list[ch_.UnreadablePosted] = []
            headers: dict[int, tuple[str, int]] = {}
            if pending is not None and lo >= pending:
                try:
                    receipt_hash, posted = ctx.mailbox.posted_from_receipts(tags, lo)
                    headers[lo] = _posted_header(ctx.rpc, lo)
                    if headers[lo][0] != receipt_hash:
                        raise NetError(f"블록 {lo}의 영수증과 정규 헤더 해시가 다름")
                    seen = {(event.tx, event.log_index) for event in posted}
                    if any(block == lo and block_hash == receipt_hash and (tx, index) not in seen
                           for block, block_hash, tx, index in quarantine.get("candidates", ())):
                        raise NetError(f"블록 {lo} 영수증에서 격리 로그를 확인할 수 없음")
                    repaired_hash = receipt_hash
                    hi = lo
                except NetError as e:
                    log(f"agentnet 받기: 격리 블록 {lo} 복구 대기 ({e})")
            if not repaired_hash:
                posted = ctx.mailbox.posted(tags, lo, hi, unreadable=unreadable)
                posted = _with_backup(conn, ctx, tags, lo, hi, posted, headers, log)
            events = []
            for ev in sorted(posted, key=lambda ev: (ev.block, ev.log_index)):
                if ev.block not in headers:
                    headers[ev.block] = _posted_header(ctx.rpc, ev.block)
                block_hash, ev.ts = headers[ev.block]
                if ev.block_hash.lower() == block_hash and ev.ts > 0:
                    events.append(ev)
                else:
                    unreadable.append(ch_.UnreadablePosted(ev.block, ev.block_hash))
        except NetError as e:
            # 공개 RPC 마다 eth_getLogs 범위 제한이 다름 (Base Sepolia ≈ 200블록 → 413). 반씩 줄여 다시
            if chunk > 10 and any(k in str(e).lower() for k in ("413", "range", "limit", "too large", "too many")):
                chunk //= 2
                with conn:
                    store.set_setting(conn, "net_log_chunk", str(chunk))
                log(f"agentnet: 로그 조회 범위를 {chunk} 블록으로 줄임 ({e})")
                continue
            raise
        span = _unreadable_span(ctx.rpc, lo, hi, unreadable, headers)
        if span is not None:
            start, through = span
            candidates = {tuple(row) for row in quarantine.get("candidates", ())}
            candidates.update((issue.block, issue.block_hash, issue.tx, issue.log_index) for issue in unreadable
                              if issue.block is not None and issue.block_hash and issue.tx
                              and issue.log_index is not None and issue.log_index >= 0)
            quarantine = {"block": min(quarantine.get("block", start), start),
                          "through": max(quarantine.get("through", through), through),
                          "count": max(quarantine.get("count", 0), len(unreadable))}
            if candidates:
                quarantine["candidates"] = sorted(candidates)
            with conn:
                store.set_setting(conn, "net_receive_quarantine", json.dumps(quarantine))
            log(f"agentnet 받기: 블록 {start}~{through} 로그 {len(unreadable)}건 재검증 대기")
        gap = quarantine.get("block") if not repaired_hash or span is not None else None
        for ev in events:
            if gap is not None and ev.block >= gap and ev.ptr.startswith("part:"):
                continue  # 누락 구간 뒤 조각은 순서가 복구된 뒤 받음
            try:
                with conn:
                    st = process(conn, ctx, ev, now)
            except (KeyError, TypeError, ValueError, OverflowError, RecursionError) as e:
                # 형식 오류만 이벤트 단위로 격리. RPC·저장소 오류면 커서를 유지해 재시도.
                with conn:
                    _record(conn, ext_of(ev.id.hex(), ev.from_agent),
                            ch_.agent_ref(ctx.chain_id, ctx.registry.address, ev.from_agent),
                            f"처리 불가 입력: {type(e).__name__}", "rejected", now)
                st = "rejected"
            new += st == inbox.NEW
            if st != "dup":
                log(f"agentnet 받음: {ev.id.hex()[:12]} 블록 {ev.block} → {st}")
        checkpoint = hi if gap is None else min(hi, gap - 1)
        if checkpoint > cursor:
            block_hash, _ = headers.get(checkpoint) or _posted_header(ctx.rpc, checkpoint)
            if repaired_hash and _posted_header(ctx.rpc, checkpoint)[0] != repaired_hash:
                raise NetError(f"복구한 블록 {checkpoint}의 해시가 변경됨")
            with conn:
                store.set_setting(conn, "net_cursor", str(checkpoint))
                store.set_setting(conn, "net_cursor_hash", block_hash)
                if repaired_hash:
                    if checkpoint < quarantine["through"]:
                        quarantine["block"] = checkpoint + 1
                        if "candidates" in quarantine:
                            quarantine["candidates"] = [row for row in quarantine["candidates"] if row[0] > checkpoint]
                        store.set_setting(conn, "net_receive_quarantine", json.dumps(quarantine))
                    else:
                        conn.execute("DELETE FROM setting WHERE key = 'net_receive_quarantine'")
                        quarantine = {}
        if repaired_hash or (gap is not None and gap <= hi):
            break  # 손상 구간은 회차마다 한 블록만 복구
        cursor = checkpoint
    return new


def notify_new(conn, chan, now: float, log=print) -> int:
    """status=new 받은 메시지를 사용자 대화에 미리보기 + 버튼으로 올리고 held 로."""
    from stoner import ingress
    thread_ref = ingress.default_thread(conn, chan.name)
    send_buttons = getattr(chan, "send_buttons", None)
    if not (thread_ref and send_buttons):
        return 0
    n = 0
    for ext, author, text in conn.execute("SELECT external_id, author_id, text FROM inbound WHERE channel = ? "
                                          "AND status = ? ORDER BY received_at", (inbox.CHANNEL, inbox.NEW)).fetchall():
        notice, buttons = inbox.hold_notice(author, None, text, ext)
        try:
            notice_id = send_buttons(thread_ref, notice, buttons)
        except Exception as e:  # ChannelError 등 — 다음 회차에 다시
            log(f"agentnet 알림 실패: {e}")
            break
        with conn:  # reaction 칸 = 버튼을 단 알림 id (버튼은 이 알림에서 눌린 것만 받음)
            conn.execute("UPDATE inbound SET status = ?, reaction = ? WHERE channel = ? AND external_id = ?",
                         (inbox.HELD, notice_id or "", inbox.CHANNEL, ext))
        n += 1
    return n


# ---------- 보내기 ----------

# ---------- 보내기 계획 (보안 검토 #2·#3·#6) ----------
# 확인 화면을 띄울 때 봉투·봉인·첨부 내용·조각·가스 한도·우표를 한 번 정해 저장(net_outbox:<메시지 id>)하고,
# 사용자가 본 그 계획 그대로 서명함. 지출은 서명에 쓰는 gasLimit 그대로 최대치를 먼저 예약하고, 조각·우표마다
# tx 를 보내기 전에 기록해 영수증 대기 초과·중간 실패 뒤 재시도해도 같은 봉투·조각을 다시 게시하지 않음.

PLAN = "net_outbox:"
PLAN_STUCK_SEC = 600


class Replan(NetError):
    """계획을 만든 뒤 수수료가 바뀌는 등 사용자가 본 금액이 달라짐 → 다시 확인받아야 함."""


class Transient(NetError):
    """tx 를 내보내기 전의 일시 오류 (RPC 조회 실패 등) — 예약·계획을 그대로 두고 다음 회차에 다시."""


class OutboxChanged(NetError):
    """읽어 둔 게시 계획이 예약 전에 바뀜."""


def plan_get(conn, msg_id: str) -> dict | None:
    raw = store.get_setting(conn, PLAN + msg_id, "")
    return json.loads(raw) if raw else None


def _plan_put(conn, msg_id: str, plan: dict) -> None:
    with conn:
        store.set_setting(conn, PLAN + msg_id, json.dumps(plan))


def _plan_del(conn, msg_id: str) -> None:
    with conn:
        conn.execute("DELETE FROM setting WHERE key = ?", (PLAN + msg_id,))


def make_plan(conn, ctx: Ctx, to: str, body: str, *, kind: str = "event", subject: str | None = None,
              reply_to: str | None = None, now: float | None = None, session_id: str | None = None,
              attach: list[str] = ()) -> dict:
    """봉투를 만들고 봉인해 게시 계획을 세움 (아직 서명·지출 없음). to 에 '#<세션 태그>' 가 붙으면 그 세션 앞."""
    to, _, to_session = to.partition("#")
    chain_id, reg, agent_id = ch_.parse_ref(to)
    if (chain_id, reg) != (ctx.chain_id, ctx.registry.address.lower()):
        raise NetError(f"다른 체인·레지스트리 주소는 미지원: {to}")
    sig_pub, enc_pub = ctx.registry.keys_of(agent_id)
    if enc_pub == b"\0" * 32 or sig_pub == b"\0" * 32:
        raise NetError(f"받는 에이전트 키가 폐기됨: {to}")
    # 첨부는 지금 허용 폴더·크기를 다시 확인하고 내용을 읽어 봉투에 넣음 — 이 뒤로 파일이 바뀌어도 게시 내용은 그대로
    attach_limit = int(float(setting(conn, "net_attach_max_kb")) * 1024)
    packed = seal.pack_blobs((_read_attachment(conn, p, attach_limit) for p in attach), attach_limit)
    env = seal.build(sender=ctx.me, to=to, body=body, sig_seed=ctx.keys.sig, kind=kind, subject=subject,
                     reply_to=reply_to, now=now, session=session_signer(conn, ctx.keys, session_id),
                     to_session=to_session or None, files=packed)
    blob = seal.seal(env, enc_pub)
    fee, cap = ctx.mailbox.fee(), max_fee_wei(conn)
    tag = send_tag(conn, ctx, to, enc_pub, now if now is not None else time.time())
    chunks = seal.split(blob)
    posts = []
    for i, part in enumerate(chunks):
        if len(chunks) == 1:
            pid, ptr = env["id"], ""
        else:
            pid = ch_.keccak(bytes.fromhex(env["id"]) + i.to_bytes(4, "big")).hex()
            ptr = f"part:{i}/{len(chunks)}:{env['id']}"
        data = ctx.mailbox.post_data(tag, ctx.agent_id, bytes.fromhex(pid), part, ptr)
        posts.append({"pid": pid, "ptr": ptr, "gas": ctx.rpc.estimate(ctx.keys.address, ctx.mailbox.address, data, fee),
                      "l1": ctx.rpc.l1_fee_upper(len(data) + 200), "tx": None, "done": False})
    stamp = stamp_gas = stamp_l1 = 0
    esc = setting(conn, "net_escrow")
    knows_me = conn.execute("SELECT 1 FROM inbound WHERE channel = ? AND status = 'routed' AND (author_id = ? OR "
                            "author_id LIKE ?)", (inbox.CHANNEL, to, to + "#%")).fetchone()
    if esc and not knows_me:
        escrow = ch_.Escrow(ctx.rpc, esc)
        stamp = escrow.stamp_of(agent_id)
        if stamp:
            d = escrow.deposit_data(bytes.fromhex(env["id"]), agent_id)
            stamp_gas = ctx.rpc.estimate(ctx.keys.address, esc, d, stamp)
            stamp_l1 = ctx.rpc.l1_fee_upper(len(d) + 200)
    worst = sum(fee + p["gas"] * cap + p["l1"] for p in posts) + (stamp + stamp_gas * cap + stamp_l1 if stamp else 0)
    infos = []
    if packed:
        for it in json.loads(packed):
            import base64
            infos.append({"name": it["name"], "size": len(base64.b64decode(it["data"])), "sha256": it["sha256"]})
    return {"env_id": env["id"], "blob": blob.hex(), "tag": tag.hex(), "to": to, "agent": agent_id, "fee": fee,
            "enc_pub": enc_pub.hex(), "sig_pub": sig_pub.hex(),
            "cap": cap, "posts": posts, "stamp": stamp, "stamp_gas": stamp_gas, "escrow": esc if stamp else "",
            "stamp_tx": None, "stamp_done": False, "worst": worst, "reserved": 0, "spent": 0, "files": infos,
            "chain_id": ctx.chain_id}


def _read_attachment(conn, path: str, limit: int = mailbox.ATTACH_MAX) -> tuple[str, bytes]:
    """정규화한 허용 경로를 루트부터 디렉터리 fd로 열어 상위 링크 교체도 거부."""
    real = mailbox.check_attachment(conn, path)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(real.anchor, dir_flags)
    try:
        for component in real.parts[1:-1]:
            child = os.open(component, dir_flags, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(real.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    limit = min(mailbox.ATTACH_MAX, max(0, limit))
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise NetError(f"일반 파일만 첨부할 수 있음: {real}")
        if st.st_size > limit:
            raise NetError(f"첨부 크기가 상한 {limit}B를 넘음: {real}")
        data = fh.read(limit + 1)
        if len(data) > limit:
            raise NetError(f"첨부 크기가 상한 {limit}B를 넘음: {real}")
    return real.name, data


def plan_summary(conn, plan: dict) -> str:
    """확인 화면에 붙이는 금액·조각·첨부 요약 (사용자가 승인하는 범위)."""
    n = len(plan["posts"])
    parts = [f"조각 {n}개" if n > 1 else "1건",
             f"수수료 {amount(conn, plan['fee'] * n)}"]
    if plan["stamp"]:
        parts.append(f"우표(맡김) {amount(conn, plan['stamp'])}")
    parts.append(f"최대 합계 {amount(conn, plan['worst'])} (가스 포함)")
    text = " · ".join(parts)
    for f in plan["files"]:
        text += f"\n첨부: {f['name']} ({f['size']}B, sha256 {f['sha256'][:12]}…)"
    return text


def run_plan(conn, ctx: Ctx, msg_id: str, plan: dict, log=print) -> str:
    """계획대로 서명·게시. 끝난 조각은 건너뛰고, tx 를 보낸 조각은 영수증부터 확인. 마지막 tx hash.
    수수료가 바뀌면 Replan, 한도 초과면 SpendLimit, 영수증 대기면 Pending, 체인에서 실패하면 Reverted."""
    if plan.get("chain_id") != ctx.chain_id:
        raise Replan("체인이 바뀜")
    started = any(p.get("tx") for p in plan["posts"]) or plan.get("stamp_tx")
    if not started:
        # 아직 아무 tx 도 안 보냈을 때만 다시 확인 (수수료·받는 쪽 키). 이미 보냈으면 이 봉투를 끝까지 게시 —
        # 계획을 버리면 나간 tx 기록이 사라져 새 봉투로 두 번 게시됨. 남은 조각의 수수료가 바뀌었으면 그 tx 가
        # 되돌아가고(Reverted) 그 경로가 처리함
        try:
            fee_now = ctx.mailbox.fee()
            keys_now = ctx.registry.keys_of(plan["agent"])
        except NetError as e:  # tx 를 내보내기 전의 조회 실패 — 일시 오류
            raise Transient(str(e))
        # 확인 화면 뒤 받는 쪽 키가 바뀌었으면(폐기·양도·교체) 옛 키로 봉인한 것을 게시하지 않음 → 다시 계획·확인
        if (keys_now[0].hex(), keys_now[1].hex()) != (plan.get("sig_pub"), plan.get("enc_pub")):
            raise Replan("받는 에이전트의 키가 바뀜")
        if fee_now != plan["fee"]:
            raise Replan(f"수수료가 {amount(conn, plan['fee'])} → {amount(conn, fee_now)} 로 바뀜")
    if not plan["reserved"]:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            current = plan_get(conn, msg_id)
            status = conn.execute("SELECT status FROM outbound WHERE message_id = ?", (msg_id,)).fetchone()
            if (current is not None and current != plan) or (status and status[0] in ("sent", "canceled")):
                raise OutboxChanged(msg_id)
            day = _reserve_spend(conn, plan["worst"])
            reserved = {**plan, "reserved": plan["worst"], "reserved_day": day}
            store.set_setting(conn, PLAN + msg_id, json.dumps(reserved))
        plan.update(reserved)
    blob = bytes.fromhex(plan["blob"])
    chunks = seal.split(blob)
    cap = min(plan["cap"], max_fee_wei(conn))  # 승인 뒤 상한을 낮췄으면 낮은 쪽 (올린 건 반영 안 함 — 최대 금액이 커짐)

    def step(entry: dict, done_key: str, tx_key: str, value: int, send) -> str | None:
        if entry.get(done_key) == "reverted":
            raise ch_.Reverted(f"tx 실패: {entry[tx_key]}", tx=entry[tx_key])
        if entry.get(done_key):
            return entry.get(tx_key)

        def on_sent(h, nonce, raw):
            entry[tx_key], entry["raw"], entry["sent_at"] = h, raw, time.time()
            _plan_put(conn, msg_id, plan)

        try:
            r = (_resume_tx(ctx.rpc, entry[tx_key], entry.get("raw"))
                 if entry.get(tx_key) else send(on_sent))
        except ch_.Reverted as e:
            plan["spent"] += e.cost
            entry[done_key] = "reverted"
            _plan_put(conn, msg_id, plan)
            raise
        except ch_.Pending:
            if time.time() - float(entry.get("sent_at", 0)) > PLAN_STUCK_SEC:
                entry["stuck"] = True
                _plan_put(conn, msg_id, plan)
            raise
        except (ch_.Unknown, ch_.GasTooHigh, Replan, SpendLimit):
            raise
        except NetError as e:
            if entry.get(tx_key):
                raise ch_.Unknown(entry[tx_key], e)
            raise Transient(str(e)) from e
        plan["spent"] += value + r["cost"]
        entry[done_key] = True
        _plan_put(conn, msg_id, plan)
        return r["transactionHash"]

    if plan["stamp"]:  # 우표를 먼저 맡김 (봉투 id 로)
        escrow = ch_.Escrow(ctx.rpc, plan["escrow"])
        step(plan, "stamp_done", "stamp_tx", plan["stamp"],
             lambda cb: escrow.deposit(ctx.keys.wallet, bytes.fromhex(plan["env_id"]), plan["agent"], plan["stamp"], cap,
                                       gas=plan["stamp_gas"], chain_id=plan["chain_id"], on_sent=cb))
    last = None
    for i, p in enumerate(plan["posts"]):
        last = step(p, "done", "tx", plan["fee"],
                    lambda cb, p=p, i=i: ctx.mailbox.post(ctx.keys.wallet, bytes.fromhex(plan["tag"]), ctx.agent_id,
                                                          bytes.fromhex(p["pid"]), chunks[i], plan["fee"], cap, p["ptr"],
                                                          gas=p["gas"], chain_id=plan["chain_id"], on_sent=cb))
    return last


def _resume_tx(rpc: ch_.Rpc, tx: str, raw: str | None, wait: float = 5) -> dict:
    """결과가 없으면 같은 서명 거래만 재전송. nonce와 영수증의 RPC 응답 시점은 다를 수 있음."""
    try:
        return rpc.wait_receipt(tx, wait=wait)
    except ch_.Pending:
        try:
            if raw and not rpc.tx_known(tx):
                rpc.rebroadcast(raw)
        except NetError as e:
            raise ch_.Unknown(tx, e) from e
        raise
    except ch_.Reverted as e:
        if e.tx != tx:
            raise ch_.Unknown(tx, e) from e
        raise
    except NetError as e:
        raise ch_.Unknown(tx, e) from e


def outstanding(plan: dict) -> bool:
    """결과를 아직 모르는 tx 가 있나 (보냈는데 done 이 아님) — 있으면 예약·계획을 절대 풀지 않음."""
    return any(p.get("tx") and not p.get("done") for p in plan.get("posts", [])) or \
        bool(plan.get("stamp_tx") and not plan.get("stamp_done"))


def _settle_plan(conn, msg_id: str, plan: dict) -> None:
    """예약한 최대치를 실제 지출로 맞추고 계획을 지움."""
    if plan.get("reserved"):
        add_spend(conn, plan["spent"] - plan["reserved"], plan.get("reserved_day"))
    conn.execute("DELETE FROM setting WHERE key = ?", (PLAN + msg_id,))


class SpendLimit(NetError):
    pass


def _upsert_outbound(conn, msg_id: str, status: str, attempts: int, err: str | None, now: float,
                     ext: str | None = None, env_id: str | None = None) -> None:
    conn.execute(
        "INSERT INTO outbound (message_id, channel, thread_ref, external_id, status, attempts, error, updated_at, "
        "resolved_user) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?) ON CONFLICT(message_id) DO UPDATE SET "
        "external_id = COALESCE(excluded.external_id, outbound.external_id), status = excluded.status, "
        "attempts = excluded.attempts, error = excluded.error, updated_at = excluded.updated_at, "
        "resolved_user = COALESCE(excluded.resolved_user, outbound.resolved_user)",
        (msg_id, inbox.CHANNEL, ext, status, attempts, err, now, env_id))


def _drop_dead_plans(conn, now: float) -> None:
    """[취소]·만료·없어진 메시지의 게시 계획(봉인된 첨부 포함)을 지움. 이미 tx 를 보낸 계획은 결과를 알 때까지 남김."""
    for key, raw in conn.execute("SELECT key, value FROM setting WHERE key LIKE ?", (PLAN + "%",)).fetchall():
        msg_id = key[len(PLAN):]
        row = conn.execute("SELECT m.expires_at, o.status FROM message m LEFT JOIN outbound o ON o.message_id = m.id "
                           "WHERE m.id = ?", (msg_id,)).fetchone()
        dead = row is None or row[1] == "canceled" or (row[0] is not None and row[0] <= now)
        if not dead:
            continue
        try:
            plan = json.loads(raw)
        except ValueError:
            plan = {}
        if outstanding(plan):
            continue
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            _settle_plan(conn, msg_id, plan)


@contextmanager
def _db_lock(conn, name: str):
    _, _, db_path = conn.execute("PRAGMA database_list").fetchone()
    if not db_path:  # 프로세스 사이에 공유할 수 없는 인메모리 DB
        yield True
        return
    db = Path(db_path).resolve()
    lock = db.with_name(f"{db.name}.{name}.lock")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def flush_outbound(conn, ctx: Ctx | None, chan, now: float, log=print) -> int:
    """같은 DB의 listen·console 사이에서 조회부터 예약·서명·정산까지 한 회차만 실행."""
    with _db_lock(conn, "agentnet-outbound") as acquired:
        return _flush_outbound(conn, ctx, chan, now, log) if acquired else 0


def _flush_outbound(conn, ctx: Ctx | None, chan, now: float, log) -> int:
    """net:<agentRef> 주소 메시지. 확인 전 → 게시 계획(봉투·첨부 내용·조각·최대 금액)을 세우고 미리보기 + [보내기]·[취소] (confirm).
    approved → 그 계획 그대로 게시. 예외: 사용자가 승인한 그 에이전트의 요청을 받은 세션의 답장·handoff 영수증은 확인 없이."""
    from stoner import ingress
    _drop_dead_plans(conn, now)
    rows = conn.execute(
        "SELECT m.id, m.sender, m.body, m.to_value, m.kind, m.subject, m.reply_to, o.status, COALESCE(o.attempts, 0) "
        "FROM message m LEFT JOIN outbound o ON o.message_id = m.id WHERE m.to_type = 'net' "
        "AND (m.expires_at IS NULL OR m.expires_at > ?) "
        "AND (o.message_id IS NULL OR o.status IN (?, 'unconfirmed', 'gas_wait', 'pending') "
        "     OR (o.status = 'failed' AND o.attempts < ?)) ORDER BY m.created_at",
        (now, inbox.APPROVED, OUTBOUND_MAX_ATTEMPTS)).fetchall()
    sent = 0
    for msg_id, sender, body, to, kind, subject, reply_to, prev, attempts in rows:
        if not ctx:
            continue
        needs_confirm = to not in guard.peers_of(conn, sender) and not is_receipt(conn, sender, body, to, reply_to)
        plan = plan_get(conn, msg_id)
        try:
            if plan is None:
                plan = make_plan(conn, ctx, to, body, kind=kind if kind in seal.KINDS else "event", subject=subject,
                                 reply_to=inbox.reply_env(conn, reply_to), now=now, session_id=sender,
                                 attach=mailbox.attachments(conn, msg_id))
                _plan_put(conn, msg_id, plan)
                prev = None if needs_confirm else prev
        except (NetError, ValueError, OSError) as e:  # 받는 쪽 폐기·첨부 거부 등 — 다시 해도 같음
            with conn:
                _upsert_outbound(conn, msg_id, "failed", OUTBOUND_MAX_ATTEMPTS, str(e), now)
            log(f"agentnet 게시 준비 실패: #{msg_id} {e}")
            continue
        if needs_confirm and prev in (None, "unconfirmed"):
            thread_ref = ingress.default_thread(conn, chan.name) if chan else None
            send_buttons = getattr(chan, "send_buttons", None)
            if not (thread_ref and send_buttons):
                with conn:
                    _upsert_outbound(conn, msg_id, "unconfirmed", attempts, "확인받을 대화 없음", now)
                continue
            try:
                text, buttons = inbox.confirm_notice(to, ingress._sender_label(conn, sender), body, msg_id,
                                                     plan_summary(conn, plan), subject)
            except ValueError as e:  # 다 보여 줄 수 없는 메시지는 게시하지 않음
                _plan_del(conn, msg_id)
                with conn:
                    _upsert_outbound(conn, msg_id, "failed", OUTBOUND_MAX_ATTEMPTS, str(e), now)
                _alert(conn, chan, f"⚠ agentnet #{msg_id} 안 보냄: {e}", now, key=None)
                continue
            try:
                ext = send_buttons(thread_ref, text, buttons)
                with conn:
                    _upsert_outbound(conn, msg_id, inbox.CONFIRM, attempts, None, now, ext)
            except Exception as e:
                with conn:
                    _upsert_outbound(conn, msg_id, "unconfirmed", attempts, str(e), now)
            continue
        try:
            tx = run_plan(conn, ctx, msg_id, plan, log)
            with conn:
                _upsert_outbound(conn, msg_id, "sent", attempts + 1, None, now, tx, plan["env_id"])
                _settle_plan(conn, msg_id, plan)
            sent += 1
            log(f"agentnet 게시: #{msg_id} → {to} tx {tx}")
        except OutboxChanged:
            continue
        except Replan as e:  # 사용자가 본 금액이 바뀜 → 계획을 버리고 다시 확인 (나간 tx 가 있으면 버리지 않음)
            if outstanding(plan_get(conn, msg_id) or plan):
                with conn:
                    _upsert_outbound(conn, msg_id, "pending", attempts, str(e), now)
                continue
            with conn:
                _upsert_outbound(conn, msg_id, "unconfirmed" if needs_confirm else "failed",
                                 attempts if needs_confirm else attempts + 1, str(e), now)
                _settle_plan(conn, msg_id, plan)
            log(f"agentnet 다시 확인 필요: #{msg_id} {e}")
        except (ch_.Pending, ch_.Unknown) as e:  # 보낸 tx 의 결과를 아직 모름 → 예약을 유지하고 기다림
            plan = plan_get(conn, msg_id) or plan
            stuck = any(p.get("stuck") for p in plan["posts"]) or plan.get("stuck")
            with conn:
                _upsert_outbound(conn, msg_id, "pending", attempts, str(e), now)
            if stuck and prev != "pending":
                _alert(conn, chan, f"⏳ agentnet #{msg_id}: 보낸 tx 가 {PLAN_STUCK_SEC // 60}분 넘게 안 실림 — 예약은 유지, "
                                   f"영수증을 확인하면 자동 정리", now, key=None)
        except Transient as e:  # tx 를 내보내기 전 — 다음 회차에 다시, 너무 많이 실패하면 예약을 풀고 실패
            if outstanding(plan_get(conn, msg_id) or plan):  # 이미 나간 tx 가 있으면 횟수와 상관없이 기다림
                with conn:
                    _upsert_outbound(conn, msg_id, "pending", attempts, str(e), now)
                continue
            if attempts + 1 >= OUTBOUND_MAX_ATTEMPTS:
                plan = plan_get(conn, msg_id) or plan
                with conn:
                    _upsert_outbound(conn, msg_id, "failed", OUTBOUND_MAX_ATTEMPTS, str(e), now)
                    _settle_plan(conn, msg_id, plan)
                _alert(conn, chan, f"⚠ agentnet #{msg_id} 게시 실패 (RPC): {e}", now, key=None)
            else:
                with conn:
                    _upsert_outbound(conn, msg_id, inbox.APPROVED if prev in (inbox.APPROVED, "pending") else prev or inbox.APPROVED,
                                     attempts + 1, str(e), now)
        except ch_.GasTooHigh as e:
            first = prev != "gas_wait"
            with conn:
                _upsert_outbound(conn, msg_id, "gas_wait", attempts, str(e), now)
            if first:
                _alert(conn, chan, f"⛽ agentnet #{msg_id}: {e} — 가스가 내려가면 자동 게시", now, key=None)
        except SpendLimit as e:
            _plan_del(conn, msg_id)
            with conn:
                _upsert_outbound(conn, msg_id, "failed", OUTBOUND_MAX_ATTEMPTS, str(e), now)
            _alert(conn, chan, f"⚠ agentnet #{msg_id} 안 보냄: {e}", now, key=None)
        except NetError as e:
            # 체인에서 실패(Reverted)·받는 쪽 키 변경 등 — 이미 쓴 돈만 남기고 예약을 풀고 실패 (새 봉투로 자동 재시도 안 함).
            # 결과를 모르는 tx 가 있으면 여기 오지 않음 (Pending·Unknown)
            plan = plan_get(conn, msg_id) or plan
            if outstanding(plan):
                with conn:
                    _upsert_outbound(conn, msg_id, "pending", attempts, str(e), now)
                continue
            with conn:
                _upsert_outbound(conn, msg_id, "failed", OUTBOUND_MAX_ATTEMPTS, str(e), now)
                _settle_plan(conn, msg_id, plan)
            _alert(conn, chan, f"⚠ agentnet #{msg_id} 게시 실패: {e}", now, key=None)
    return sent


# ---------- handoff 영수증 ----------

RECEIPT_PREFIX, RECEIPT_STATES = inbox.RECEIPT_PREFIX, inbox.RECEIPT_STATES  # stoner net status 도 씀


def queue_receipts(conn, now: float) -> int:
    """승인해 넘긴 handoff(발신자 external:net)의 상태가 바뀌면 보낸 에이전트에게 고정 문구 영수증을 net: 로 넣음.
    누가 ack 했든(CLI·MCP·Rust) 상태만 보고 판단. 보낸 상태는 net_receipts 에 기록."""
    if setting(conn, "net_handoff_receipts") != "on":
        return 0
    try:
        sent = json.loads(store.get_setting(conn, inbox.dkey(conn, "net_receipts"), "{}"))
    except ValueError:
        sent = {}
    n = 0
    rows = conn.execute("SELECT m.id, m.state, i.author_id FROM message m JOIN inbound i ON i.message_id = m.id "
                        "AND i.channel = ? WHERE m.sender = ? AND m.kind = 'handoff' AND m.created_at > ?",
                        (inbox.CHANNEL, inbox.SENDER, now - 7 * 86400)).fetchall()
    for mid, state, author in rows:
        if state not in RECEIPT_STATES or sent.get(mid) == state:
            continue
        mailbox.send(conn, kind="event", sender="stoner", to_type="net", to_value=author,
                     body=RECEIPT_PREFIX + state, now=now, reply_to=mid)
        sent[mid] = state
        n += 1
    live = {mid for mid, _, _ in rows}
    store.set_setting(conn, inbox.dkey(conn, "net_receipts"), json.dumps({k: v for k, v in sent.items() if k in live}))
    return n


def is_receipt(conn, sender: str, body: str, to: str, reply_to: str | None) -> bool:
    """확인 없이 보내도 되는 영수증: stoner 가 만든 고정 문구이고, 답장 대상이 바로 그 에이전트에게서 온 메시지."""
    if sender != "stoner" or not body.startswith(RECEIPT_PREFIX) or body[len(RECEIPT_PREFIX):] not in RECEIPT_STATES:
        return False
    return bool(reply_to) and inbox.reply_ref(conn, reply_to) == to


ESCROW_MISSING = "0x" + ch_.sel("Missing()").hex()  # StampEscrow 의 '이미 정산됐거나 없음' 되돌림


def settle_stamps(conn, ctx: Ctx, now: float, log=print, chan=None) -> None:
    """예약된 우표 처리: 승인 → refund, 거절·차단 → claim, 7일 넘게 답하지 않은 것 → claim.
    한 건씩 보내고 성공한 것만 대기열에서 뺌 (일괄 tx 는 한 건이 실패하면 전부 되돌아감). 하루 지출 한도 안에서만."""
    esc = setting(conn, "net_escrow")
    if not esc:
        return
    q = json.loads(store.get_setting(conn, inbox.dkey(conn, "net_stamp_queue"), '{"refund": [], "claim": []}'))
    held = json.loads(store.get_setting(conn, inbox.dkey(conn, "net_stamp_held"), "{}"))
    for ext in [ext for ext, at in held.items() if now - float(at) > 7 * DAY]:
        del held[ext]
        q["claim"].append(env_of(ext))
    with conn:
        store.set_setting(conn, inbox.dkey(conn, "net_stamp_held"), json.dumps(held))
        store.set_setting(conn, inbox.dkey(conn, "net_stamp_queue"), json.dumps(q))
    escrow = ch_.Escrow(ctx.rpc, esc)
    for action in ("refund", "claim"):
        for env_id in list(q[action]):
            ids = [bytes.fromhex(env_id)]
            queue_key = inbox.dkey(conn, "net_stamp_queue")

            def remove_stamp():
                queue = json.loads(store.get_setting(conn, queue_key, '{}'))
                queue[action] = [item for item in queue.get(action, []) if item != env_id]
                store.set_setting(conn, queue_key, json.dumps(queue))

            try:
                r = _daemon_tx(conn, ctx, f"{esc.lower()}:{action}:{env_id}", escrow.address,
                               escrow.settle_data(action, ids), after_success=remove_stamp)
                if r is not None:
                    log(f"agentnet 우표 {action} {env_id[:12]}… (tx {r['transactionHash']})")
                continue
            except (ch_.Pending, ch_.Unknown) as e:
                log(f"agentnet 우표 {action} {env_id[:12]}… 영수증 대기: {e.tx}")
                continue
            except ch_.Reverted as e:
                # 이유(revert data)를 안 주는 RPC 도 있어 셀렉터만 믿지 않고 에스크로를 직접 봄: 맡긴 게 없으면 이미 정산됨
                missing = ESCROW_MISSING in str(e).lower()
                if not missing:
                    try:
                        missing = escrow.deposit_of(ids[0])[1] == 0
                    except NetError:
                        missing = False
                if not missing:
                    # 받을 수 없는 상태(키 폐기·양도 중 NotRecipient 등) — 이 건만 남기고 다음 건으로, 사용자에게 알림
                    log(f"⚠ agentnet 우표 {action} 보류 {env_id[:12]}…: {e}")
                    _alert(conn, chan, f"⚠ agentnet 우표 {action} 보류 {env_id[:12]}… — 받을 수 없는 상태(키 폐기·양도 중?)",
                           now, key="net_stamp_alert_at", log=log)
                    continue
                log(f"agentnet 우표 {action} 이미 정산됨 {env_id[:12]}…")  # 빼도 됨
            except NetError as e:  # 한도·RPC — 다음 회차에
                log(f"agentnet 우표 {action} 보류: {e}")
                return
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                remove_stamp()


# ---------- 알림·한 회차 ----------

def _alert(conn, chan, text: str, now: float, key: str | None = "net_alert_at", log=print) -> None:
    from stoner import ingress
    if key and now - float(store.get_setting(conn, key, "0") or 0) < ALERT_EVERY:
        return
    thread_ref = ingress.default_thread(conn, chan.name) if chan else None
    log(text)
    if thread_ref:
        try:
            chan.reply(thread_ref, text, None)
        except Exception as e:
            log(f"agentnet 알림 실패: {e}")
            return
    if key:
        with conn:
            store.set_setting(conn, key, str(now))


def _daemon_tx(conn, ctx: Ctx, operation: str, to: str, data: bytes | None, after_success=None) -> dict | None:
    """자동 거래와 터미널 재시도 승인이 동시에 같은 기록을 바꾸지 않게 함."""
    with _db_lock(conn, "agentnet-daemon") as acquired:
        if not acquired:
            raise Transient("자동 거래가 이미 진행 중")
        return _run_daemon_tx(conn, ctx, operation, to, data, after_success)


def _run_daemon_tx(conn, ctx: Ctx, operation: str, to: str, data: bytes | None, after_success) -> dict | None:
    key = inbox.dkey(conn, "net_daemon_tx:" + operation)
    raw = store.get_setting(conn, key, "")
    pending = json.loads(raw) if raw else None

    def on_sent(tx, nonce, signed):
        nonlocal pending
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if store.get_setting(conn, key, ""):
                raise Transient("자동 거래가 이미 진행 중")
            day = _reserve_spend(conn, worst)
            record = {"tx": tx, "nonce": nonce, "sender": ctx.keys.address, "raw": signed,
                      "worst": worst, "day": day, "sent_at": time.time()}
            store.set_setting(conn, key, json.dumps(record))
        pending = record

    def finish(cost, success):
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            current = store.get_setting(conn, key, "")
            if current and json.loads(current)["tx"] == pending["tx"]:
                add_spend(conn, cost - pending["worst"], pending["day"])
                if success and after_success:
                    after_success()
                conn.execute("DELETE FROM setting WHERE key IN (?, ?)",
                             (key, inbox.dkey(conn, "net_daemon_review:" + pending["tx"])))

    try:
        if pending:
            r = _resume_tx(ctx.rpc, pending["tx"], pending["raw"], wait=0)
        elif data is not None:
            cap = max_fee_wei(conn)
            gas = ctx.rpc.estimate(ctx.keys.address, to, data, 0)
            worst = gas * cap + ctx.rpc.l1_fee_upper(len(data) + 200)
            r = ctx.rpc.send_tx(ctx.keys.wallet, to, data, 0, cap, gas=gas, chain_id=ctx.chain_id, on_sent=on_sent)
        else:
            return None
    except (ch_.Pending, ch_.Unknown):
        if pending and time.time() - pending.get("sent_at", 0) >= PLAN_STUCK_SEC:
            _review_daemon_tx(conn, ctx.rpc, key, operation, pending)
        raise
    except ch_.Reverted as e:
        if pending and e.tx == pending["tx"]:
            finish(e.cost, False)
        raise
    finish(r["cost"], True)
    return r


def _review_daemon_tx(conn, rpc: ch_.Rpc, key: str, operation: str, pending: dict) -> None:
    """교체 정황을 기록만 함. 단일 RPC 응답은 재서명이나 장부 변경 권한이 아님."""
    tx = pending["tx"]
    candidate = None
    if "nonce" in pending:
        try:
            candidate = rpc.finalized_nonce_candidate(pending["sender"], pending["nonce"])
        except (NetError, TypeError, ValueError):
            pass
    review = {"operation": operation, "tx": tx, "day": pending["day"], "worst": pending["worst"]}
    if candidate and candidate.tx != tx.lower():
        review.update(replacement=candidate.tx, replacement_block=candidate.block,
                      replacement_block_hash=candidate.block_hash)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        raw = store.get_setting(conn, key, "")
        if raw and json.loads(raw)["tx"] == tx:
            store.set_setting(conn, inbox.dkey(conn, "net_daemon_review:" + tx), json.dumps(review))


def resolve_daemon_tx(conn, tx: str, review_key: str, expected: str) -> bool:
    """터미널에서 승인한 기록만 보관함으로 옮김. 원문과 최대 예약은 남김."""
    with _db_lock(conn, "agentnet-daemon") as acquired:
        if not acquired:
            return False
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if (not expected or review_key != inbox.dkey(conn, "net_daemon_review:" + tx)
                    or store.get_setting(conn, review_key, "") != expected):
                return False
            review = json.loads(expected)
            key = inbox.dkey(conn, "net_daemon_tx:" + review["operation"])
            raw = store.get_setting(conn, key, "")
            if not raw or json.loads(raw)["tx"] != tx:
                return False
            store.set_setting(conn, inbox.dkey(conn, "net_daemon_archive:" + tx), raw)
            review["resolved"] = True
            store.set_setting(conn, review_key, json.dumps(review))
            conn.execute("DELETE FROM setting WHERE key = ?", (key,))
    return True


def refill(conn, ctx: Ctx, bal: int, per_msg: int, log=print) -> bool:
    """충전 영수증을 받았는지 반환. 새 충전이 필요 없어도 보낸 거래는 확인."""
    addr = store.get_setting(conn, "net_vault", "")
    if not addr:
        return False
    vault = ch_.Vault(ctx.rpc, addr)
    operation = f"{addr.lower()}:refill"
    r = _daemon_tx(conn, ctx, operation, vault.address, None)
    if r is None:
        cap = int(float(setting(conn, "net_wallet_max")) * ch_.UNIT)
        if bal >= cap * 3 // 10:
            return False
        got = vault.available()
        if got < per_msg:
            return False
        r = _daemon_tx(conn, ctx, operation, vault.address, vault.drip_data(got))
    log(f"agentnet 금고에서 충전 (tx {r['transactionHash']})")
    return True


def wallet_check(conn, ctx: Ctx, chan, now: float) -> None:
    bal = ctx.rpc.balance(ctx.keys.address)
    per_msg = ctx.mailbox.fee() + 200_000 * ctx.rpc.base_fee()
    try:
        if refill(conn, ctx, bal, per_msg):
            bal = ctx.rpc.balance(ctx.keys.address)
    except NetError as e:
        _alert(conn, chan, f"⚠ agentnet 금고 충전 실패: {e}", now, key="net_vault_alert_at")
    if bal < 10 * per_msg:
        how = "금고가 비었거나 오늘 한도를 다 씀" if store.get_setting(conn, "net_vault", "") else "충전 필요"
        _alert(conn, chan, f"🪫 agentnet 데몬 지갑 {ctx.keys.address} 잔액 {amount(conn, bal)} — 약 {bal // max(per_msg, 1)}건 남음, "
                           f"{how}", now, key="net_low_alert_at")
    elif bal > int(float(setting(conn, "net_wallet_max")) * ch_.UNIT):
        _alert(conn, chan, f"⚠ agentnet 데몬 지갑 잔액 {amount(conn, bal)} > 상한 {setting(conn, 'net_wallet_max')} "
                           f"{setting(conn, 'net_symbol')} "
                           f"— 털리면 이만큼 잃음, owner 로 옮길 것", now, key="net_high_alert_at")


def flush(conn, chan, now: float, log=print) -> None:
    """stoner listen 관리 회차에서 부름. 설정·의존성이 없으면 아무것도 안 함. 받기는 net_poll_sec 마다."""
    if not inbox.configured(conn):
        return
    try:
        ctx = context(conn)
    except NetError as e:
        log(f"agentnet: {e}")
        return
    last = float(store.get_setting(conn, "net_polled_at", "0") or 0)
    if now - last >= float(setting(conn, "net_poll_sec")):
        with conn:
            store.set_setting(conn, "net_polled_at", str(now))
        try:
            receive(conn, ctx, now, log)
            wallet_check(conn, ctx, chan, now)
        except NetError as e:
            _alert(conn, chan, f"⚠ agentnet 받기 실패: {e}", now, key="net_recv_alert_at", log=log)
    inbox.release_stale_answering(conn, now)
    with conn:
        queue_receipts(conn, now)
    try:
        settle_stamps(conn, ctx, now, log, chan)
    except NetError as e:
        log(f"agentnet 우표 처리 실패: {e}")
    if chan:
        notify_new(conn, chan, now, log)
    try:
        flush_outbound(conn, ctx, chan, now, log)
    except NetError as e:
        log(f"agentnet 보내기: {e}")
