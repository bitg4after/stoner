"""agentnet (docs/spec/agentnet-v0-draft.md): 봉투·봉인 단위 테스트 + anvil 위 두 stoner 간 왕복.

anvil·forge 가 없으면 왕복 테스트는 건너뜀. 의존성(stoner[agentnet])이 없으면 전부 건너뜀.
"""
import json
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

pytest.importorskip("eth_account")
pytest.importorskip("cryptography")

from stoner import mailbox, store  # noqa: E402
from stoner.agentnet import NetError, inbox, net, seal  # noqa: E402
from stoner.agentnet import chain as ch_  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CONTRACTS = ROOT / "contracts" / "agentnet"
ANVIL_KEY = bytes.fromhex("ac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80")
FEE = 367879441171442321
CHAT = "1"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """테스트가 실제 데이터 폴더(~/.stoner·~/.local/share/stoner)에 쓰지 않게: STONER_HOME 과 그 아래 data/ 를 미리 만듦
    (data/ 가 없으면 store.data_dir() 가 예전 위치로 넘어감)."""
    home = tmp_path / "stoner-home"
    (home / "data").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STONER_HOME", str(home))


# ---------- 봉투·봉인 ----------

def _pair():
    sig, enc = seal.new_secret(), seal.new_secret()
    return sig, enc, seal.sig_public(sig), seal.enc_public(enc)


def test_envelope_sign_verify_and_tamper():
    sig, _, sig_pub, _ = _pair()
    env = seal.build(sender="eip155:1:0x" + "11" * 20 + "/1", to="eip155:1:0x" + "11" * 20 + "/2", body="안녕",
                     sig_seed=sig, now=1000)
    seal.verify(env, sig_pub, now=1001)
    bad = dict(env, body="안녕!")
    with pytest.raises(NetError, match="서명"):
        seal.verify(bad, sig_pub, now=1001)
    other_sig, _, other_pub, _ = _pair()
    with pytest.raises(NetError, match="서명"):
        seal.verify(env, other_pub, now=1001)
    with pytest.raises(NetError, match="만료"):
        seal.verify(env, sig_pub, now=1000 + seal.DEFAULT_TTL + 1)


def test_canonical_is_order_independent_and_rejects_floats():
    sig, *_ = _pair()
    env = seal.build(sender="a", to="b", body="x", sig_seed=sig, now=1)
    assert seal.canonical(env) == seal.canonical(dict(reversed(list(env.items()))))
    with pytest.raises(NetError):
        seal.canonical(dict(env, created_at=1.5))


def test_seal_only_recipient_can_open():
    sig, enc, _, enc_pub = _pair()
    env = seal.build(sender="a", to="b", body="비밀", sig_seed=sig)
    blob = seal.seal(env, enc_pub)
    assert seal.open_sealed(blob, enc) == env
    assert "비밀".encode() not in blob
    _, other_enc, _, _ = _pair()
    with pytest.raises(NetError, match="열 수 없음"):
        seal.open_sealed(blob, other_enc)
    with pytest.raises(NetError):
        seal.open_sealed(blob[:-1] + bytes([blob[-1] ^ 1]), enc)


def test_ref_roundtrip():
    ref = ch_.agent_ref(3068, "0x" + "Ab" * 20, 42)
    assert ref == "eip155:3068:0x" + "ab" * 20 + "/42"
    assert ch_.parse_ref(ref) == (3068, "0x" + "ab" * 20, 42)
    with pytest.raises(NetError):
        ch_.parse_ref("eip155:3068:0x12/1")


def test_net_buttons_are_not_peer_buttons():
    from stoner import peer
    for b in (inbox.APPROVE, inbox.DECLINE, inbox.BLOCK, inbox.SEND, inbox.CANCEL):
        assert inbox.is_button(f"{b}:x") and not peer.is_button(f"{b}:x")


# ---------- anvil 왕복 ----------

class FakeChannel:
    name = "telegram"

    def __init__(self):
        self.buttons, self.replies = [], []

    def send_buttons(self, thread_ref, text, buttons):
        for row in buttons:  # Telegram callback_data 상한 (BUTTON_DATA_INVALID)
            for _, data in row:
                assert len(data.encode()) <= 64, data
        self.buttons.append((thread_ref, text, buttons))
        return f"{thread_ref}:{len(self.buttons)}"

    def reply(self, thread_ref, text, reply_to_ext, footer=None, files=()):
        self.replies.append(text)
        return f"{thread_ref}:r{len(self.replies)}"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _anvil_proc():
    if not (shutil.which("anvil") and shutil.which("forge")):
        pytest.skip("anvil·forge 없음")
    if not (CONTRACTS / "lib" / "openzeppelin-contracts").exists():
        pytest.skip("contracts/agentnet/lib 없음 (forge install …)")
    subprocess.run(["forge", "build", "--quiet"], cwd=CONTRACTS, check=True)
    return _start_anvil()


def _start_anvil(extra=()):
    """빈 포트에 anvil 을 띄우고, 그 포트의 노드가 '내' anvil 인지(고유 체인 id) 확인. 다른 프로세스가 포트를 먼저
    잡았으면(포트 경합 — 같은 맥의 다른 세션 테스트 등) 다른 포트로 다시."""
    import random
    for _ in range(5):
        port, chain = _free_port(), random.randint(100_000, 9_999_999)
        proc = subprocess.Popen(["anvil", "--port", str(port), "--silent", "--slots-in-an-epoch", "1",
                                 "--chain-id", str(chain), *extra])
        rpc = ch_.Rpc(f"http://127.0.0.1:{port}")
        for _ in range(100):
            if proc.poll() is not None:
                break  # 포트를 못 잡고 끝남
            try:
                if rpc.chain_id() == chain:
                    return proc, rpc
                break  # 남의 노드
            except NetError:
                time.sleep(0.1)
        proc.terminate()
        proc.wait(5)
    pytest.skip("anvil 을 띄우지 못함 (포트 경합)")


@pytest.fixture
def time_travel_pair(tmp_path, monkeypatch):
    """체인 시각을 앞으로 돌리는 테스트 전용 (공유 anvil 의 시각을 흐트러뜨리지 않게)."""
    proc, rpc = _anvil_proc()
    try:
        reg = _deploy(rpc, "AgentRegistry")
        admin = ch_.address_of(ANVIL_KEY)
        box = _deploy(rpc, "Mailbox", ("address", "address", "address", "uint256", "uint256"),
                      (reg, admin, admin, FEE, 2718281828459045235))
        dep = (rpc, reg, box)
        yield Side("alice", tmp_path, monkeypatch, dep), Side("bob", tmp_path, monkeypatch, dep), dep
    finally:
        proc.terminate()
        proc.wait(5)


@pytest.fixture(scope="module")
def anvil():
    if not (shutil.which("anvil") and shutil.which("forge")):
        pytest.skip("anvil·forge 없음")
    if not (CONTRACTS / "lib" / "openzeppelin-contracts").exists():
        pytest.skip("contracts/agentnet/lib 없음 (forge install …)")
    subprocess.run(["forge", "build", "--quiet"], cwd=CONTRACTS, check=True)
    proc, rpc = _start_anvil()
    try:
        yield rpc
    finally:
        proc.terminate()
        proc.wait(5)


def _deploy(rpc, name: str, args_types=(), args=()) -> str:
    from eth_abi import encode
    art = json.loads((CONTRACTS / "out" / f"{name}.sol" / f"{name}.json").read_text())
    code = bytes.fromhex(art["bytecode"]["object"].removeprefix("0x")) + (encode(list(args_types), list(args))
                                                                         if args_types else b"")
    r = rpc.send_tx(ANVIL_KEY, None, code, 0, 100 * ch_.GWEI)
    return r["contractAddress"]


@pytest.fixture(scope="module")
def deployed(anvil):
    reg = _deploy(anvil, "AgentRegistry")
    admin = ch_.address_of(ANVIL_KEY)
    box = _deploy(anvil, "Mailbox", ("address", "address", "address", "uint256", "uint256"),
                  (reg, admin, admin, FEE, 2718281828459045235))
    return anvil, reg, box


class Side:
    """한 사람의 stoner (DB + 키 파일). 쓰기 전에 use() 로 환경변수를 그 사람 것으로 바꿈."""

    def __init__(self, name, tmp, monkeypatch, deployed, extra=()):
        self.name, self.tmp, self.mp = name, tmp, monkeypatch
        home = tmp / f"{name}-home"  # setup.sh 와 같은 배치: DB·키 파일을 STONER_HOME 아래에
        (home / "data").mkdir(parents=True, exist_ok=True)  # 없으면 data_dir() 가 실제 예전 폴더로 넘어감
        self.db, self.keyfile = home / "stoner.db", home / "net-keys.json"
        self.chan = FakeChannel()
        rpc, reg, box = deployed
        self.rpc = rpc
        self.use()
        self.conn = store.connect()
        keys = net.create_keys()
        with self.conn:
            for k, v in (("net_rpc", rpc.url), ("net_registry", reg.lower()), ("net_mailbox", box.lower()),
                         ("net_chain_id", str(rpc.chain_id())), ("telegram_chat", CHAT),
                         ("net_max_fee_gwei", "100"), ("net_poll_sec", "0"), *extra):
                store.set_setting(self.conn, k, v)
        rpc.send_tx(ANVIL_KEY, keys.address, b"", 10 * ch_.UNIT, 100 * ch_.GWEI)
        ctx = net.context(self.conn, need_agent=False)
        uri = net.registration_uri(ctx, name, "test") if isinstance(ctx.registry, ch_.Erc8004Registry) \
            else f"https://{name}.example/agent.json"
        agent_id, r = ctx.registry.register(keys.wallet, uri, keys.sig_pub,
                                            keys.enc_pub, keys.address, net.max_fee_wei(self.conn))
        with self.conn:
            store.set_setting(self.conn, "net_agent_id", str(agent_id))
            store.set_setting(self.conn, "net_start_block", str(int(r["blockNumber"], 16)))
        self.ref = ch_.agent_ref(rpc.chain_id(), reg, agent_id)

    def use(self):
        self.mp.setenv("STONER_DB", str(self.db))
        self.mp.setenv("STONER_NET_KEYFILE", str(self.keyfile))
        self.mp.setenv("STONER_HOME", str(self.tmp / f"{self.name}-home"))
        return self

    def flush(self):
        self.use()
        self.rpc.call("anvil_mine", ["0x3"])  # 확정 블록이 게시 블록을 넘게
        net.flush(self.conn, self.chan, time.time(), log=lambda *_: None)

    def press(self, data):
        self.use()
        return inbox.answer_button(self.conn, data, time.time(), "dispatcher")


@pytest.fixture
def pair(tmp_path, monkeypatch, deployed):
    a = Side("alice", tmp_path, monkeypatch, deployed)
    b = Side("bob", tmp_path, monkeypatch, deployed)
    return a, b


def _send(side, to, body, reply_to=None):
    side.use()
    with side.conn:
        return mailbox.send(side.conn, kind="event", sender="user", to_type="net", to_value=to, body=body,
                            now=time.time(), reply_to=reply_to)


def test_roundtrip_with_confirm_approve_and_reply(pair):
    a, b = pair
    msg = _send(a, b.ref, "회의 자료 공유 부탁해요")
    a.flush()
    # 보내기 전 확인 버튼만 올라가고 체인엔 아직 없음
    assert len(a.chan.buttons) == 1 and b.ref in a.chan.buttons[0][1]
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (msg,)).fetchone()[0] == inbox.CONFIRM
    b.flush()
    assert not b.chan.buttons
    a.press(f"{inbox.SEND}:{msg}")
    a.flush()
    status, tx, env_id = a.conn.execute("SELECT status, external_id, resolved_user FROM outbound WHERE message_id = ?",
                                        (msg,)).fetchone()
    assert status == "sent" and tx.startswith("0x") and len(env_id) == 64
    assert net.spent_today(a.conn) > FEE
    # stoner net status: 키 없이 영수증·Posted 이벤트·확인 블록을 읽음
    from stoner.agentnet import status as net_status
    seen = net_status.onchain(a.conn, tx)
    assert seen.found and seen.ok and seen.posted == 1 and seen.tag == "finalized"

    # 받는 쪽: 확정 뒤 보류 + 승인 버튼, 승인 전엔 우편함에 없음
    b.flush()
    assert len(b.chan.buttons) == 1
    a.use()
    assert net_status.onchain(a.conn, tx).confirmed                    # 받는 쪽이 받았으면 확인 블록을 지난 것
    shown = net_status.render(a.conn, net_status.find(a.conn, msg), time.time())
    assert tx in shown and env_id in shown and "Posted 1" in shown and "받는 쪽 답 없음" in shown
    text, buttons = b.chan.buttons[0][1], b.chan.buttons[0][2]
    assert a.ref in text and "회의 자료" in text
    approve = buttons[0][0][1]
    assert approve == f"{inbox.APPROVE}:{inbox.button_key(env_id)}"
    assert not b.conn.execute("SELECT 1 FROM message WHERE sender = ?", (inbox.SENDER,)).fetchone()
    toast, _ = b.press(approve)
    delivered = b.conn.execute("SELECT id, body, to_type, to_value FROM message WHERE sender = ?",
                               (inbox.SENDER,)).fetchone()
    assert delivered[2:] == ("role", "dispatcher") and "회의 자료 공유 부탁해요" in delivered[1]
    assert b.conn.execute("SELECT peer FROM message_guard WHERE message_id = ?", (delivered[0],)).fetchone()[0] == a.ref
    assert b.press(approve)[0] == inbox.t("이미 처리됨")

    # 답장: reply_target 이 보낸 에이전트를 찾고, 받는 쪽에서 원래 메시지에 이어짐
    assert mailbox.reply_target(b.conn, delivered[0])[:2] == ("net", a.ref)
    back = _send(b, a.ref, "네, 보냈습니다", reply_to=delivered[0])
    b.flush()
    b.press(f"{inbox.SEND}:{back}")
    b.flush()
    a.flush()
    a.press(a.chan.buttons[-1][2][0][0][1])
    got = a.conn.execute("SELECT id, body, reply_to FROM message WHERE sender = ?", (inbox.SENDER,)).fetchone()
    assert "네, 보냈습니다" in got[1] and got[2] == msg
    shown = net_status.render(a.conn, net_status.find(a.conn, msg), time.time(), offline=True)
    assert f"승인함 → #{got[0]}" in shown and "네, 보냈습니다" not in shown


def test_cancel_and_block(pair):
    a, b = pair
    m1 = _send(a, b.ref, "취소할 것")
    a.flush()
    a.press(f"{inbox.CANCEL}:{m1}")
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m1,)).fetchone()[0] == "canceled"

    m2 = _send(a, b.ref, "스팸")
    a.flush()
    a.press(f"{inbox.SEND}:{m2}")
    a.flush()
    b.flush()
    b.press(b.chan.buttons[-1][2][0][2][1])  # [차단]
    assert a.ref in inbox.blocked(b.conn)
    m3 = _send(a, b.ref, "또 스팸")
    a.flush()
    a.press(f"{inbox.SEND}:{m3}")
    a.flush()
    n = len(b.chan.buttons)
    b.flush()
    assert len(b.chan.buttons) == n  # 차단한 상대는 알림 없이 버림
    assert b.conn.execute("SELECT text FROM inbound WHERE channel = 'net' AND status = 'rejected'").fetchone()[0] == "blocked"


def test_revoked_keys(pair):
    a, b = pair
    m = _send(a, b.ref, "폐기 전 서명")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    # 게시 블록 기준 키로 검증 → 게시 뒤에 폐기해도 그 메시지는 유효
    a.use()
    ctx = net.context(a.conn)
    ctx.registry.set_keys(ctx.keys.wallet, ctx.agent_id, b"\0" * 32, b"\0" * 32, net.max_fee_wei(a.conn))
    b.flush()
    assert b.chan.buttons and "폐기 전 서명" in b.chan.buttons[-1][1]
    # 폐기된 에이전트는 더 게시할 수 없음 (컨트랙트가 거부)
    m2 = _send(a, b.ref, "폐기 뒤")
    a.flush()
    a.press(f"{inbox.SEND}:{m2}")
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m2,)).fetchone()[0] == "failed"
    # 폐기된 받는 사람에게는 보내지 않음 (영구 실패)
    m4 = _send(b, a.ref, "폐기된 상대")
    b.flush()
    b.press(f"{inbox.SEND}:{m4}")
    b.flush()
    st, err = b.conn.execute("SELECT status, error FROM outbound WHERE message_id = ?", (m4,)).fetchone()
    assert st == "failed" and "폐기" in err


def test_daily_spend_limit(pair):
    a, b = pair
    b.use()
    with b.conn:
        store.set_setting(b.conn, "net_daily_spend_max", "0.1")
    m3 = _send(b, a.ref, "한도 초과")
    b.flush()
    b.press(f"{inbox.SEND}:{m3}")
    b.flush()
    st, err = b.conn.execute("SELECT status, error FROM outbound WHERE message_id = ?", (m3,)).fetchone()
    assert st == "failed" and "한도" in err and any("한도" in r for r in b.chan.replies)


def test_gas_cap_waits(pair):
    a, b = pair
    m = _send(a, b.ref, "가스 대기")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    a.use()
    with a.conn:
        store.set_setting(a.conn, "net_max_fee_gwei", "0.000000001")
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "gas_wait"
    with a.conn:
        store.set_setting(a.conn, "net_max_fee_gwei", "100")
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "sent"


def test_rpc_failure_is_retried_not_rejected(pair, monkeypatch):
    a, b = pair
    m = _send(a, b.ref, "RPC 장애 중 도착")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    a.flush()

    def boom(self, agent_id, block="latest"):
        raise NetError("RPC eth_call: connection refused")
    monkeypatch.setattr(ch_.Registry, "keys_of", boom)
    b.flush()
    assert not b.chan.buttons
    assert not b.conn.execute("SELECT 1 FROM inbound WHERE channel = 'net'").fetchone()
    monkeypatch.undo()
    b.use()
    with b.conn:
        store.set_setting(b.conn, "net_polled_at", "0")
    b.flush()
    assert b.chan.buttons and "RPC 장애 중 도착" in b.chan.buttons[-1][1]


def test_console_approves_in_tty(pair, monkeypatch, capsys):
    import sys
    from stoner import guard_exception
    from stoner.agentnet import cli as net_cli
    a, b = pair
    m = _send(a, b.ref, "콘솔로 승인")
    monkeypatch.setattr(guard_exception, "agent_markers", lambda: [])
    monkeypatch.setattr(guard_exception.secrets, "randbelow", lambda _: 1234)

    def run(side, feed):
        side.use()
        with side.conn:  # 테스트 프로필: 실제 채널이 연결되지 않은 DB
            side.conn.execute("DELETE FROM setting WHERE key = 'telegram_chat'")
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            monkeypatch.setattr(stream, "isatty", lambda: True, raising=False)
        monkeypatch.setattr("builtins.input", lambda _: next(feed))

        def sleep(_):
            side.rpc.call("anvil_mine", ["0x3"])
            raise KeyboardInterrupt
        monkeypatch.setattr(net_cli.time, "sleep", sleep)
        net_cli.console(side.conn, 0)

    run(a, iter(["1", "0000"]))  # 메뉴를 골라도 확인 숫자가 틀리면 대기
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == inbox.CONFIRM
    run(a, iter(["1", "1234"]))
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "sent"
    b.rpc.call("anvil_mine", ["0x3"])
    run(b, iter(["1", "1234"]))
    got = b.conn.execute("SELECT body FROM message WHERE sender = ?", (inbox.SENDER,)).fetchone()
    assert got and "콘솔로 승인" in got[0]
    assert "an send --reply" in capsys.readouterr().out


def test_console_refuses_without_tty(pair):
    from stoner.agentnet import cli as net_cli
    a, _ = pair
    a.use()
    with pytest.raises(SystemExit):
        net_cli.console(a.conn, 0)


def test_log_range_limit_shrinks_chunk(pair, monkeypatch):
    a, b = pair
    b.rpc.call("anvil_mine", ["0x40"])
    b.use()
    with b.conn:  # 확인 블록보다 50블록 뒤에서 시작 → 64 → 32 → 16 → 8 로 줄어야 함
        store.set_setting(b.conn, "net_log_chunk", "64")
        store.set_setting(b.conn, "net_cursor", str(b.rpc.block_number("finalized") - 50))
    m = _send(a, b.ref, "범위 제한 RPC")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    real = ch_.Rpc.logs

    def limited(self, address, topics, lo, hi):
        if hi - lo + 1 > 12:
            raise NetError("RPC eth_getLogs: HTTP Error 413: Payload Too Large")
        return real(self, address, topics, lo, hi)
    monkeypatch.setattr(ch_.Rpc, "logs", limited)
    b.use()
    b.flush()
    assert int(store.get_setting(b.conn, "net_log_chunk", "0")) <= 12
    assert b.chan.buttons and "범위 제한 RPC" in b.chan.buttons[-1][1]



# ---------- ERC-8004: Base Sepolia 를 fork 한 anvil 위 실제 IdentityRegistry ----------

ERC8004_BASE_SEPOLIA = "0x8004A818BFB912233c491871b3d84c89A494BD9e"


@pytest.fixture(scope="module")
def fork8004():
    if not (shutil.which("anvil") and shutil.which("forge")):
        pytest.skip("anvil·forge 없음")
    if not (CONTRACTS / "lib" / "openzeppelin-contracts").exists():
        pytest.skip("contracts/agentnet/lib 없음")
    subprocess.run(["forge", "build", "--quiet"], cwd=CONTRACTS, check=True)
    port = _free_port()
    proc = subprocess.Popen(["anvil", "--port", str(port), "--silent", "--fork-url", "https://sepolia.base.org",
                             "--slots-in-an-epoch", "1"])
    rpc = ch_.Rpc(f"http://127.0.0.1:{port}", timeout=60)
    try:
        for _ in range(100):
            if proc.poll() is not None:  # 포트를 못 잡았으면 남의 노드에 붙지 않게 건너뜀
                pytest.skip("fork anvil 이 바로 끝남 (포트 경합 등)")
            try:
                rpc.chain_id()
                break
            except NetError:
                time.sleep(0.2)
        else:
            pytest.skip("Base Sepolia fork 실패 (네트워크)")
        # 내 fork 인지: 방금 정한 잔액이 보이는지로 확인 (같은 포트의 다른 fork 노드면 다름)
        probe = "0x" + __import__("os").urandom(20).hex()
        rpc.call("anvil_setBalance", [probe, hex(12345)])
        if rpc.balance(probe) != 12345:
            pytest.skip("다른 노드가 포트를 씀")
        if len(rpc.call("eth_getCode", [ERC8004_BASE_SEPOLIA, "latest"])) < 10:
            pytest.skip("fork 에 ERC-8004 레지스트리 없음")
        rpc.call("anvil_setBalance", [ch_.address_of(ANVIL_KEY), hex(100 * ch_.UNIT)])
        adapter = _deploy(rpc, "Erc8004Adapter", ("address",), (ERC8004_BASE_SEPOLIA,))
        admin = ch_.address_of(ANVIL_KEY)
        box = _deploy(rpc, "Mailbox", ("address", "address", "address", "uint256", "uint256"),
                      (adapter, admin, admin, 3678794411714, 27182818284590))
        yield rpc, ERC8004_BASE_SEPOLIA, box, adapter
    finally:
        proc.terminate()
        proc.wait(5)


def test_erc8004_roundtrip_on_fork(tmp_path, monkeypatch, fork8004):
    import base64
    rpc, identity, box, adapter = fork8004
    extra = (("net_registry_kind", "erc8004"), ("net_adapter", adapter.lower()))
    a = Side("alice", tmp_path, monkeypatch, (rpc, identity, box), extra)
    b = Side("bob", tmp_path, monkeypatch, (rpc, identity, box), extra)
    assert a.ref.startswith(f"eip155:84532:{identity.lower()}/")
    # 키는 ERC-8004 metadata 에서 읽힘
    a.use()
    ctx = net.context(a.conn)
    assert ctx.registry.keys_of(ctx.agent_id) == (ctx.keys.sig_pub, ctx.keys.enc_pub)
    m = _send(a, b.ref, "ERC-8004 신원으로 보냄")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "sent"
    b.flush()
    assert b.chan.buttons and "ERC-8004 신원으로 보냄" in b.chan.buttons[-1][1]
    # 등록 파일(agentURI): services 에 agentnet 우편함, registrations 에 자기 번호
    uri = ctx.registry.token_uri(ctx.agent_id)
    doc = json.loads(base64.b64decode(uri.split(",", 1)[1]))
    assert doc["type"] == net.REGISTRATION_TYPE
    assert doc["services"][0] == {"name": "agentnet", "endpoint": f"eip155:84532:{box.lower()}", "version": "0"}
    # Side 는 cli 를 거치지 않으므로 registrations 는 여기서 채워 확인
    ctx.registry.set_uri(ctx.keys.wallet, ctx.agent_id, net.registration_uri(ctx, "a", "b", ctx.agent_id),
                         net.max_fee_wei(a.conn))
    doc = json.loads(base64.b64decode(ctx.registry.token_uri(ctx.agent_id).split(",", 1)[1]))
    assert doc["registrations"] == [{"agentId": ctx.agent_id, "agentRegistry": f"eip155:84532:{identity.lower()}"}]
    # 폐기: sigKey 를 비우면 게시 불가
    ctx.registry.set_keys(ctx.keys.wallet, ctx.agent_id, b"", b"", net.max_fee_wei(a.conn))
    m2 = _send(a, b.ref, "폐기 뒤")
    a.flush()
    a.press(f"{inbox.SEND}:{m2}")
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m2,)).fetchone()[0] == "failed"


def test_vault_auto_refill(pair):
    a, _ = pair
    a.use()
    ctx = net.context(a.conn)
    owner = ch_.address_of(ANVIL_KEY)
    with a.conn:
        store.set_setting(a.conn, "net_wallet_max", "1")
    vault = _deploy(a.rpc, "RefillVault", ("address", "address", "uint256", "uint256"),
                    (owner, ctx.keys.address, ch_.UNIT // 2, ch_.UNIT))
    a.rpc.send_tx(ANVIL_KEY, vault, b"", 5 * ch_.UNIT, 100 * ch_.GWEI)
    # 데몬 잔액을 0.1 로 (상한 1 의 30% 아래)
    a.rpc.call("anvil_setBalance", [ctx.keys.address, hex(ch_.UNIT // 10)])
    with a.conn:
        store.set_setting(a.conn, "net_vault", vault.lower())
    a.flush()
    bal = a.rpc.balance(ctx.keys.address)
    assert ch_.UNIT // 2 < bal <= ch_.UNIT // 10 + ch_.UNIT // 2  # 하루 한도 0.5 만큼 (가스 뺌)
    assert ch_.Vault(a.rpc, vault).available() == 0
    # 오늘 한도를 다 써서 다시 낮아져도 더 안 꺼냄 → 저잔액 알림
    a.rpc.call("anvil_setBalance", [ctx.keys.address, hex(ch_.UNIT // 10 ** 6)])
    with a.conn:
        store.set_setting(a.conn, "net_polled_at", "0")
    a.flush()
    assert any("금고가 비었거나" in r for r in a.chan.replies)


# ---------- 실제 listen 경로: Telegram 버튼 → ingress.route → agentnet ----------

def test_telegram_buttons_through_ingress_route(tmp_path, monkeypatch):
    from stoner import ingress
    from stoner.ingress import Inbound
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    conn = store.connect()
    owner, stranger = "111", "999"
    ref = "eip155:84532:0x8004a818bfb912233c491871b3d84c89a494bd9e/7"
    E = "ab" * 32 + ".7"  # inbound.external_id = '<봉투 id>.<보낸 에이전트>' — 버튼에는 봉투 id 32바이트 base64url
    with conn:
        store.set_setting(conn, "telegram_allowed_users", owner)
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, author_name, text, status, "
                     "received_at, reaction) VALUES ('net', ?, '', ?, ?, '<b>안녕</b> 회의?', 'held', 0, '55:9')",
                     (E, ref, ref))

    def press(n, data, author=owner):
        return Inbound("telegram", f"cb:{n}", "55", author, "me", data, "55:9", False, True, callback_id=f"q{n}")

    # 허용 사용자가 아닌 사람이 누른 버튼은 무시
    r = ingress.route(conn, press(1, f"{inbox.APPROVE}:{inbox.button_key(E)}", author=stranger), time.time())
    assert r.status == "rejected"
    assert conn.execute("SELECT status FROM inbound WHERE external_id = ?", (E,)).fetchone()[0] == "held"
    r = ingress.route(conn, press(2, f"{inbox.APPROVE}:{inbox.button_key(E)}"), time.time())
    assert r.status == "command" and "승인" in r.callback
    row = conn.execute("SELECT id, sender, to_value, body FROM message WHERE sender = ?", (inbox.SENDER,)).fetchone()
    assert row[2] == "dispatcher" and "<b>안녕</b> 회의?" in row[3]
    # 답장 주소: --reply 하면 그 에이전트
    assert mailbox.reply_target(conn, row[0])[:2] == ("net", ref)
    # 같은 버튼 두 번
    assert "이미 처리됨" in ingress.route(conn, press(3, f"{inbox.APPROVE}:{inbox.button_key(E)}"), time.time()).callback


def test_telegram_render_escapes_foreign_html():
    from stoner.channels.telegram.bot import render
    text, _ = inbox.hold_notice("eip155:1:0x" + "1" * 40 + "/1", None, '<a href="https://evil">클릭</a>', "ab" * 32 + ".1")
    out = render(text)
    assert "<a href" not in out and "&lt;a href" in out


def test_rotate_keeps_inflight_messages(pair):
    a, b = pair
    # a 가 보낸 메시지가 체인에 있는 동안 b 가 키를 교체 → b 는 직전 키(enc_prev)로 열어야 함
    m = _send(a, b.ref, "교체 직전 메시지")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    b.use()
    ctx = net.context(b.conn)
    old_enc = ctx.keys.enc_pub
    net.rotate_keys(b.conn, ctx)
    assert net.load_keys().enc_prev and ctx.registry.keys_of(ctx.agent_id)[1] != old_enc
    b.flush()
    assert b.chan.buttons and "교체 직전 메시지" in b.chan.buttons[-1][1]
    # 교체 뒤 a 는 새 키로 봉인 → 그대로 받음
    m2 = _send(a, b.ref, "교체 뒤 메시지")
    a.flush()
    a.press(f"{inbox.SEND}:{m2}")
    a.flush()
    b.flush()
    assert "교체 뒤 메시지" in b.chan.buttons[-1][1]
    # 폐기
    net.revoke_keys(b.conn, net.context(b.conn))
    assert net.context(b.conn).registry.keys_of(int(store.get_setting(b.conn, "net_agent_id", "0")))[0] == b"\0" * 32


def test_session_subkeys_attribute_and_route_reply(pair):
    a, b = pair
    now = time.time()
    a.use()
    with a.conn:
        store.set_setting(a.conn, "net_session_keys", "on")
        a.conn.execute("INSERT INTO agent_session (session_id, agent, started_at, last_seen_at) "
                       "VALUES ('work-a', 'claude', ?, ?)", (now, now))
        mid = mailbox.send(a.conn, kind="event", sender="work-a", to_type="net", to_value=b.ref, body="세션에서 보냄",
                           now=now)
    a.flush()
    a.press(f"{inbox.SEND}:{mid}")
    a.flush()
    b.flush()
    a.use()
    _, tag = seal.session_key(net.load_keys().sig, "work-a")
    b.use()
    author = b.conn.execute("SELECT author_id FROM inbound WHERE channel = 'net' AND status = 'held'").fetchone()[0]
    assert author == f"{a.ref}#{tag}"  # 받는 쪽은 어느 세션이 썼는지 검증된 태그로 앎
    b.press(b.chan.buttons[-1][2][0][0][1])
    got = b.conn.execute("SELECT id FROM message WHERE sender = ?", (inbox.SENDER,)).fetchone()[0]
    # 답장 주소가 그 세션 앞(#tag)
    assert mailbox.reply_target(b.conn, got)[:2] == ("net", f"{a.ref}#{tag}")
    back = _send(b, f"{a.ref}#{tag}", "세션에게 답", reply_to=got)
    b.flush()
    b.press(f"{inbox.SEND}:{back}")
    b.flush()
    a.flush()
    a.press(a.chan.buttons[-1][2][0][0][1])
    body = a.conn.execute("SELECT body FROM message WHERE sender = ? ORDER BY created_at DESC", (inbox.SENDER,)).fetchone()[0]
    assert "work-a" in body and "세션에게 답" in body  # dispatcher 에게 '그 세션에 넘길 것' 표시


def test_forged_session_delegation_rejected():
    agent_seed, other_seed = seal.new_secret(), seal.new_secret()
    sess = seal.session_key(other_seed, "x")  # 다른 agent 키로 위임
    env = seal.build(sender="a", to="b", body="x", sig_seed=other_seed, session=sess, now=1)
    with pytest.raises(NetError, match="위임서"):
        seal.verify(env, seal.sig_public(agent_seed), now=2)
    good = seal.build(sender="a", to="b", body="x", sig_seed=agent_seed, session=seal.session_key(agent_seed, "x"), now=1)
    seal.verify(good, seal.sig_public(agent_seed), now=2)
    with pytest.raises(NetError):
        seal.verify(dict(good, session_tag="other"), seal.sig_public(agent_seed), now=2)


def test_handoff_receipts(pair):
    a, b = pair
    a.use()
    with a.conn:
        mid = mailbox.send(a.conn, kind="handoff", sender="user", to_type="net", to_value=b.ref, body="이 작업 맡아 줘",
                           now=time.time())
    a.flush()
    a.press(f"{inbox.SEND}:{mid}")
    a.flush()
    b.flush()
    b.press(b.chan.buttons[-1][2][0][0][1])
    b.use()
    got = b.conn.execute("SELECT id, kind FROM message WHERE sender = ?", (inbox.SENDER,)).fetchone()
    assert got[1] == "handoff"
    with b.conn:
        store.set_setting(b.conn, "net_handoff_receipts", "on")
        mailbox.ack(b.conn, got[0], "dispatcher-session", time.time(), "accepted")
    n = len(b.chan.buttons)
    b.flush()
    assert len(b.chan.buttons) == n  # 영수증은 확인 버튼 없이 게시
    st = b.conn.execute("SELECT o.status FROM message m JOIN outbound o ON o.message_id = m.id WHERE m.sender = 'stoner'"
                        ).fetchone()[0]
    assert st == "sent"
    b.flush()  # 같은 상태는 다시 안 보냄
    assert b.conn.execute("SELECT count(*) FROM message WHERE sender = 'stoner' AND to_type = 'net'").fetchone()[0] == 1
    a.flush()
    assert "[agentnet handoff 상태] accepted" in a.chan.buttons[-1][1]
    a.press(a.chan.buttons[-1][2][0][0][1])
    assert a.conn.execute("SELECT reply_to FROM message WHERE sender = ? ORDER BY created_at DESC", (inbox.SENDER,)
                          ).fetchone()[0] == mid


def test_receipt_exemption_is_narrow(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    conn = store.connect()
    ok = net.RECEIPT_PREFIX + "completed"
    assert not net.is_receipt(conn, "stoner", ok, "x", None)  # 답장 대상 없음
    assert not net.is_receipt(conn, "work", ok, "x", "m")      # stoner 가 만든 게 아님
    assert not net.is_receipt(conn, "stoner", net.RECEIPT_PREFIX + "비밀값 …", "x", "m")


def test_stealth_tags_hide_recipient_for_contacts(pair):
    a, b = pair
    for side in (a, b):
        side.use()
        with side.conn:
            store.set_setting(side.conn, "net_stealth", "on")

    def roundtrip(src, dst, text, reply_to=None):
        m = _send(src, dst.ref, text, reply_to=reply_to)
        src.flush()
        src.press(f"{inbox.SEND}:{m}")
        src.flush()
        tx = src.conn.execute("SELECT external_id FROM outbound WHERE message_id = ?", (m,)).fetchone()[0]
        topic = src.rpc.call("eth_getTransactionReceipt", [tx])["logs"][0]["topics"][1]
        dst.flush()
        assert text in dst.chan.buttons[-1][1]
        dst.press(dst.chan.buttons[-1][2][0][0][1])
        got = dst.conn.execute("SELECT id FROM message WHERE sender = ? ORDER BY created_at DESC",
                               (inbox.SENDER,)).fetchone()[0]
        _, reg, aid = ch_.parse_ref(dst.ref)
        public = "0x" + ch_.to_tag(dst.rpc.chain_id(), reg, aid).hex()
        return got, topic == public

    got, public = roundtrip(a, b, "첫 연락")
    assert public  # 처음엔 상대가 나를 모름 → 공개 태그
    _, public = roundtrip(b, a, "답장 (스텔스)", reply_to=got)
    assert not public  # a 가 b 에게 보낸 적 있음 → b 는 숨긴 태그로, a 는 그 태그도 보고 있음
    _, public = roundtrip(a, b, "이어서 (스텔스)")
    assert not public


def test_stealth_tag_properties():
    x1, x2 = seal.new_secret(), seal.new_secret()
    s12 = seal.pair_secret(x1, seal.enc_public(x2))
    assert s12 == seal.pair_secret(x2, seal.enc_public(x1))
    assert seal.stealth_tag(s12, "B", 1) != seal.stealth_tag(s12, "A", 1)  # 방향마다 다름
    assert seal.stealth_tag(s12, "B", 1) != seal.stealth_tag(s12, "B", 2)  # 날마다 바뀜


def test_backup_rpc_catches_hidden_logs(pair, monkeypatch):
    a, b = pair
    m = _send(a, b.ref, "주 RPC 가 숨긴 메시지")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    real = ch_.Rpc.logs
    primary = b.rpc.url

    def hiding(self, *args):
        return [] if self.url == primary else real(self, *args)
    monkeypatch.setattr(ch_.Rpc, "logs", hiding)
    b.use()
    with b.conn:
        store.set_setting(b.conn, "net_rpc_backup", primary.replace("127.0.0.1", "localhost"))
    b.flush()
    assert b.chan.buttons and "주 RPC 가 숨긴 메시지" in b.chan.buttons[-1][1]


def test_registration_file_with_a2a():
    import base64

    class R:
        address = "0x8004A818BFB912233c491871b3d84c89A494BD9e"

    class M:
        address = "0x6b8c3d2c7d6c377720c89d18a3bd74a3f67d3064"

    class C:
        chain_id, registry, mailbox = 84532, R(), M()
    doc = json.loads(base64.b64decode(net.registration_uri(C(), "n", "d", 5, a2a="https://x/.well-known/agent.json")
                                      .split(",", 1)[1]))
    assert [s["name"] for s in doc["services"]] == ["agentnet", "A2A"]
    assert net.read_registration(net.registration_uri(C(), "n", "d")) ["name"] == "n"


def test_attachment_split_across_txs(pair, tmp_path):
    import os as _os
    a, b = pair
    src = tmp_path / "share"
    src.mkdir()
    f = src / "보고서.bin"
    payload = _os.urandom(40 * 1024)  # 봉인 ≈ 55KB → 조각 4개
    f.write_bytes(payload)
    a.use()
    with a.conn:
        store.set_setting(a.conn, "attach_dirs", str(src))
        m = mailbox.send(a.conn, kind="event", sender="user", to_type="net", to_value=b.ref, body="파일 보냄",
                         now=time.time(), attach=[str(f)])
    a.flush()
    assert "보고서.bin" in a.chan.buttons[-1][1]  # 확인 화면에 첨부 이름
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "sent"
    b.flush()
    b.use()
    assert b.conn.execute("SELECT count(*) FROM inbound WHERE channel = 'net' AND status = 'part-done'").fetchone()[0] >= 3
    text = b.chan.buttons[-1][1]
    assert "파일 보냄" in text and "첨부:" in text
    key = b.chan.buttons[-1][2][0][0][1].split(":")[1]
    env_id = b.conn.execute("SELECT external_id FROM inbound WHERE channel = 'net' AND status = 'held' AND "
                            "external_id LIKE ?", (inbox.env_from_key(key) + ".%",)).fetchone()[0]
    saved = inbox.files_dir(env_id) / "보고서.bin"
    assert saved.read_bytes() == payload
    b.press(b.chan.buttons[-1][2][0][1][1])  # 거절 → 격리 파일 지움
    assert not saved.exists()


def test_attachment_limit_and_bad_files():
    with pytest.raises(NetError, match="상한"):
        seal.pack_blobs([("report.bin", b"x" * 11)], 10)
    with pytest.raises(NetError, match="sha256"):
        seal.unpack_files('[{"name":"x","sha256":"00","data":"aGk="}]')
    assert seal.unpack_files('[{"name":"../../etc/passwd","sha256":"' +
                             __import__("hashlib").sha256(b"hi").hexdigest() + '","data":"aGk="}]')[0][0] == "_.._etc_passwd"


def test_recipient_stamp_flow(pair, deployed):
    rpc, reg, _ = deployed
    a, b = pair
    esc = _deploy(rpc, "StampEscrow", ("address",), (reg,))
    for side in (a, b):
        side.use()
        with side.conn:
            store.set_setting(side.conn, "net_escrow", esc.lower())
    b.use()
    bctx = net.context(b.conn)
    ch_.Escrow(rpc, esc).set_stamp(bctx.keys.wallet, bctx.agent_id, ch_.UNIT // 10, net.max_fee_wei(b.conn))
    a.use()
    a_wallet = net.context(a.conn).keys.address
    before = rpc.balance(a_wallet)
    m = _send(a, b.ref, "우표 붙인 첫 연락")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    assert before - rpc.balance(a_wallet) > ch_.UNIT // 10  # 우표 맡김
    b.flush()
    assert "우표 붙인 첫 연락" in b.chan.buttons[-1][1]
    b.press(b.chan.buttons[-1][2][0][0][1])  # 승인 → refund 예약
    mid_bal = rpc.balance(a_wallet)
    b.flush()  # settle
    assert rpc.balance(a_wallet) - mid_bal == ch_.UNIT // 10  # 돌려받음
    # 우표 없이 보내는 상대는 버려짐 (a 의 escrow 설정을 끄고 보냄)
    c_ref = a.ref
    a.use()
    with a.conn:
        conn = a.conn
        store.set_setting(conn, "net_escrow", "")
        conn.execute("DELETE FROM inbound")  # a 가 b 를 '아는 사이'로 보지 않게
    b.use()
    with b.conn:
        b.conn.execute("DELETE FROM outbound")
        b.conn.execute("UPDATE inbound SET status = 'declined'")  # b 도 a 를 연락처로 안 봄
    m2 = _send(a, b.ref, "우표 없음")
    a.flush()
    a.press(f"{inbox.SEND}:{m2}")
    a.flush()
    n = len(b.chan.buttons)
    b.flush()
    assert len(b.chan.buttons) == n
    assert b.conn.execute("SELECT text FROM inbound WHERE status = 'rejected' AND author_id = ?", (c_ref,)
                          ).fetchone()[0] == "우표 없음·부족"


def test_guide_and_config_keys(monkeypatch):
    from stoner import cli
    from stoner.agentnet import cli as net_cli
    out = net_cli.guide()
    assert out.startswith("# agentnet") and "net:<agentRef>" in out and "stoner net whoami" in out
    for k in inbox.SETTINGS:
        assert k in cli.CONFIG_KEYS
    from stoner import ingress
    assert "stoner net guide" in ingress.DISPATCHER_PROMPT["ko"] and "stoner net guide" in ingress.DISPATCHER_PROMPT["en"]




# ---------- 보안 검토 #2·#3: 게시 계획·지출 예약·중복 방지 ----------

def _posted_count(rpc, box, env_id):
    logs = rpc.call("eth_getLogs", [{"address": box, "fromBlock": "0x0", "toBlock": "latest",
                                     "topics": [ch_.POSTED_TOPIC, None, None, "0x" + env_id]}])
    return len(logs)


def test_receipt_timeout_resumes_without_duplicate(pair, deployed, monkeypatch):
    _, _, box = deployed
    a, b = pair
    m = _send(a, b.ref, "영수증 늦게 오는 메시지")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    real = ch_.Rpc.wait_receipt
    calls = {"n": 0}

    def slow(self, h, wait=60):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ch_.Pending(h)
        return real(self, h, wait)
    monkeypatch.setattr(ch_.Rpc, "wait_receipt", slow)
    a.flush()
    st = a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0]
    assert st == "pending"
    plan = net.plan_get(a.conn, m)
    assert plan["posts"][0]["tx"] and plan["reserved"] == plan["worst"]
    a.flush()  # 같은 tx 의 영수증만 확인 — 새로 게시하지 않음
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "sent"
    assert _posted_count(a.rpc, box, plan["env_id"]) == 1
    assert net.plan_get(a.conn, m) is None
    # 예약한 최대치가 실제 지출로 맞춰짐 (수수료 + 실제 가스)
    rc = a.rpc.call("eth_getTransactionReceipt", [plan["posts"][0]["tx"]])
    used = int(rc["gasUsed"], 16) * int(rc["effectiveGasPrice"], 16)
    assert net.spent_today(a.conn) == plan["fee"] + used


def test_confirm_shows_parts_total_and_file_hash(pair, tmp_path):
    a, b = pair
    src = tmp_path / "s"
    src.mkdir()
    f = src / "a.bin"
    f.write_bytes(b"x" * 20000)
    a.use()
    with a.conn:
        store.set_setting(a.conn, "attach_dirs", str(src))
        m = mailbox.send(a.conn, kind="event", sender="user", to_type="net", to_value=b.ref, body="파일",
                         now=time.time(), attach=[str(f)])
    a.flush()
    text = a.chan.buttons[-1][1]
    assert "조각 2개" in text and "최대 합계" in text and "sha256" in text
    # 승인 화면 뒤 파일을 바꿔도 계획(봉인)에 든 내용이 게시됨
    f.write_bytes(b"y" * 20000)
    plan = net.plan_get(a.conn, m)
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "sent"
    b.flush()
    key = b.chan.buttons[-1][2][0][0][1].split(":", 1)[1]
    row = b.conn.execute("SELECT external_id FROM inbound WHERE channel='net' AND status='held'").fetchone()[0]
    assert (inbox.files_dir(row) / "a.bin").read_bytes() == b"x" * 20000
    assert plan["files"][0]["size"] == 20000 and key


def test_fee_change_after_confirm_requires_new_confirmation(time_travel_pair):
    from eth_abi import encode
    a, b, (rpc, _, box) = time_travel_pair
    m = _send(a, b.ref, "수수료 바뀌기 전에 승인")
    a.flush()
    n = len(a.chan.buttons)
    rpc.send_tx(ANVIL_KEY, box, ch_.sel("scheduleFee(uint256)") + encode(["uint256"], [FEE + 1]), 0, 100 * ch_.GWEI)
    rpc.call("evm_increaseTime", [8 * 86400])
    rpc.call("anvil_mine", ["0x1"])
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "unconfirmed"
    a.flush()
    assert len(a.chan.buttons) == n + 1  # 새 금액으로 다시 확인


def test_session_delegation_checked_against_block_time():
    agent = seal.new_secret()
    sess = seal.session_key(agent, "s")
    env = seal.build(sender="a", to="b", body="x", sig_seed=agent, session=sess, now=1000, ttl=100)
    seal.verify(env, seal.sig_public(agent), now=1050, block_ts=1050)
    # 유출된 세션 키로 created_at 을 옛날로 적어도 게시 블록 시각이 위임 만료(1100) 뒤면 거부
    with pytest.raises(NetError, match="위임 만료"):
        seal.verify(env, seal.sig_public(agent), now=1050, block_ts=1200)
    future = seal.build(sender="a", to="b", body="x", sig_seed=agent, now=10_000, ttl=100_000)
    with pytest.raises(NetError, match="미래"):
        seal.verify(future, seal.sig_public(agent), now=1000, block_ts=1000)



def test_button_bound_to_notice_and_consumed_once(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    conn = store.connect()
    e1 = "cd" * 32
    with conn:  # 같은 봉투 id 를 두 에이전트가 게시 (앞지르기) — 중복 제거·버튼이 서로 섞이지 않음
        for agent, notice in ((5, "55:1"), (6, "55:2")):
            conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, author_name, text, status, "
                         "received_at, reaction) VALUES ('net', ?, '', ?, ?, 'x', 'held', 0, ?)",
                         (f"{e1}.{agent}", f"r/{agent}", f"r/{agent}", notice))
    data = f"{inbox.APPROVE}:{inbox.button_key(e1)}"
    assert len(data.encode()) <= 64
    assert inbox.answer_button(conn, data, time.time(), "d")[0] == inbox.t("이미 처리됨")  # 알림 id 없이는 둘 중 못 고름
    assert inbox.answer_button(conn, data, time.time(), "d", notice="55:9")[0] == inbox.t("이미 처리됨")  # 다른 알림
    toast, _ = inbox.answer_button(conn, data, time.time(), "d", notice="55:2")
    assert "승인" in toast
    st = dict(conn.execute("SELECT external_id, status FROM inbound").fetchall())
    assert st[f"{e1}.6"] == "routed" and st[f"{e1}.5"] == "held"
    assert inbox.answer_button(conn, data, time.time(), "d", notice="55:2")[0] == inbox.t("이미 처리됨")


@pytest.mark.parametrize("error", [KeyError, RecursionError])
def test_malformed_event_is_isolated(pair, monkeypatch, error):
    a, b = pair
    for text in ("깨진 것", "정상"):
        m = _send(a, b.ref, text)
        a.flush()
        a.press(f"{inbox.SEND}:{m}")
        a.flush()
    real = seal.open_sealed
    calls = {"n": 0}

    def flaky(blob, secret):
        calls["n"] += 1
        if calls["n"] == 1:
            raise error("잘못된 봉투 구조")
        return real(blob, secret)
    monkeypatch.setattr(seal, "open_sealed", flaky)
    b.flush()
    rows = dict(b.conn.execute("SELECT status, text FROM inbound WHERE channel='net' AND status IN ('rejected','held')"
                               ).fetchall())
    assert rows.get("rejected", "").startswith("처리 불가 입력") and "정상" in rows.get("held", "")



def test_console_refuses_live_profile(pair, monkeypatch):
    import sys
    from stoner import guard_exception
    from stoner.agentnet import cli as net_cli
    a, _ = pair
    a.use()
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(guard_exception, "agent_markers", lambda: [])
    monkeypatch.delenv("STONER_NET_KEYFILE")  # 키체인 = 운영 프로필
    with pytest.raises(SystemExit, match="테스트 프로필"):
        net_cli.console(a.conn, 0)


def test_received_attachment_limits_and_name_collisions():
    import base64
    import hashlib

    def item(name, data):
        return {"name": name, "sha256": hashlib.sha256(data).hexdigest(), "data": base64.b64encode(data).decode()}
    two = json.dumps([item("a.txt", b"1"), item("A.txt", b"2"), item("a.txt", b"3")])
    names = [n for n, _ in seal.unpack_files(two)]
    assert len(set(n.lower() for n in names)) == 3 and names[0] == "a.txt"
    with pytest.raises(NetError, match="개수"):
        seal.unpack_files(json.dumps([item(f"f{i}", b"x") for i in range(seal.RECV_FILES_MAX + 1)]))
    with pytest.raises(NetError, match="합계"):
        seal.unpack_files(json.dumps([item("big", b"x" * (seal.RECV_BYTES_MAX + 1))]))


def test_init_checks_chain_and_filters_settings(pair, tmp_path, capsys):
    import argparse
    from stoner.agentnet import cli as net_cli
    a, _ = pair
    a.use()
    rpc_url = a.rpc.url
    reg, box = store.get_setting(a.conn, "net_registry", ""), store.get_setting(a.conn, "net_mailbox", "")
    conf = tmp_path / "c.json"

    def init(chain_id, settings):
        conf.write_text(json.dumps({"rpc": rpc_url, "registry": reg, "mailbox": box, "chain_id": chain_id,
                                    "settings": settings}))
        net_cli.main(argparse.Namespace(net_cmd="init", conf=str(conf), rpc=None, registry=None, mailbox=None))

    with pytest.raises(SystemExit, match="다른 네트워크"):
        init(999, {})
    with a.conn:
        store.set_setting(a.conn, "net_chain_id", "84532")  # 예전엔 다른 체인이었는데 주소는 같음
        old_q = inbox.dkey(a.conn, "net_stamp_queue")
        store.set_setting(a.conn, old_q, '{"refund": ["x"], "claim": []}')
    init(a.rpc.chain_id(), {"net_symbol": "TST", "telegram_allowed_users": "attacker"})
    assert "telegram_allowed_users" in capsys.readouterr().out
    assert store.get_setting(a.conn, "telegram_allowed_users", "") == ""
    assert store.get_setting(a.conn, "net_symbol", "") == "TST"
    assert store.get_setting(a.conn, "net_agent_id", "") == ""  # 체인이 바뀌었으니 다시 등록
    assert store.get_setting(a.conn, inbox.dkey(a.conn, "net_stamp_queue"), "") == ""  # 새 배포는 빈 대기열
    assert "x" in store.get_setting(a.conn, old_q, "")  # 예전 배포의 돌려줄 우표는 그대로 (배포별 보관)


def test_send_refuses_wrong_chain(pair):
    a, _ = pair
    rpc = ch_.Rpc(a.rpc.url, expected_chain_id=3068)
    with pytest.raises(NetError, match="서명 안 함"):
        rpc.send_tx(ANVIL_KEY, ch_.address_of(ANVIL_KEY), b"", 1, 100 * ch_.GWEI)


def test_rotation_recovers_after_crash(pair, monkeypatch):
    a, b = pair
    a.use()
    ctx = net.context(a.conn)
    old_sig = ctx.keys.sig

    def crash(k):
        raise RuntimeError("죽음")  # 체인엔 올라갔는데 로컬 활성화 전에 멈춤
    monkeypatch.setattr(net, "_promote", crash)
    with pytest.raises(RuntimeError):
        net.rotate_keys(a.conn, ctx)
    monkeypatch.undo()
    a.use()
    k = net.load_keys()
    assert k.sig == old_sig and k.sig_next  # 새 키는 *_next 에 안전하게 있음
    ctx2 = net.context(a.conn)  # 시작 때 체인과 대조해 마저 활성화
    assert ctx2.keys.sig == k.sig_next and net.load_keys().sig_next is None
    assert ctx2.registry.keys_of(ctx2.agent_id)[0] == seal.sig_public(ctx2.keys.sig)


def test_partial_keys_do_not_create_new_wallet(tmp_path, monkeypatch):
    kf = tmp_path / "k.json"
    kf.write_text(json.dumps({"wallet": "11" * 32}))
    monkeypatch.setenv("STONER_NET_KEYFILE", str(kf))
    with pytest.raises(net.PartialKeys):
        net.load_keys()
    with pytest.raises(net.PartialKeys):
        net.create_keys()
    assert json.loads(kf.read_text()) == {"wallet": "11" * 32}


def test_backup_logs_must_match_primary_block_hash(pair, monkeypatch):
    a, b = pair
    m = _send(a, b.ref, "가짜 블록 해시")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    real = ch_.Rpc.logs
    primary = b.rpc.url

    def lying(self, *args):
        if self.url == primary:
            return []
        out = real(self, *args)
        for log in out:
            log["blockHash"] = "0x" + "00" * 32  # 다른 갈래에서 온 로그
        return out
    monkeypatch.setattr(ch_.Rpc, "logs", lying)
    b.use()
    with b.conn:
        store.set_setting(b.conn, "net_rpc_backup", primary.replace("127.0.0.1", "localhost"))
    n = len(b.chan.buttons)
    b.flush()
    assert len(b.chan.buttons) == n


def test_posted_filters_rpc_logs(pair, deployed, monkeypatch):
    rpc, _, box = deployed
    fake = [{"address": "0x" + "11" * 20, "topics": [ch_.POSTED_TOPIC, "0x" + "22" * 32, hex(1), "0x" + "33" * 32],
             "blockNumber": "0x5", "transactionHash": "0x1", "logIndex": "0x0", "data": "0x"}]
    monkeypatch.setattr(ch_.Rpc, "logs", lambda self, *a: fake)
    assert ch_.Mailbox(rpc, box).posted(bytes.fromhex("22" * 32), 0, 10) == []  # 주소가 다른 로그



def test_console_refuses_db_outside_home_or_with_channel(pair, tmp_path, monkeypatch):
    from stoner.agentnet import cli as net_cli
    a, _ = pair
    a.use()
    assert "telegram_chat" in (net_cli.test_profile_problem(a.conn) or "")  # 채널이 연결된 DB
    monkeypatch.setenv("STONER_HOME", str(tmp_path / "elsewhere"))
    assert "아래가 아님" in net_cli.test_profile_problem(a.conn)


def test_guard_asks_for_net_state_commands():
    from stoner import guard
    for cmd in ("stoner net console", "stoner net init --conf x.json", "stoner net revoke --yes", "stoner net rotate",
                "stoner net resolve 0x123 --confirm"):
        assert guard.self_protect("Bash", {"command": cmd}, None)
    assert guard.self_protect("Bash", {"command": "stoner net whoami"}, None) is None


# ---------- 재리뷰 막을 것 2·3: 결과를 모르는 tx ----------

def test_rotation_waits_for_pending_tx_then_promotes(pair, monkeypatch):
    a, _ = pair
    a.use()
    ctx = net.context(a.conn)
    a.rpc.call("evm_setAutomine", [False])
    try:
        monkeypatch.setattr(ch_.Rpc, "wait_receipt", lambda self, h, wait=60: (_ for _ in ()).throw(ch_.Pending(h)))
        with pytest.raises(ch_.Pending):
            net.rotate_keys(a.conn, ctx)
        monkeypatch.undo()
        a.use()
        nxt = net.load_keys().sig_next
        net.context(a.conn)  # 체인이 아직 옛 키여도 tx 가 안 실렸을 뿐이면 새 키를 버리지 않음
        assert net.load_keys().sig_next == nxt
    finally:
        a.rpc.call("evm_setAutomine", [True])
        a.rpc.call("anvil_mine", ["0x1"])
    a.use()
    ctx2 = net.context(a.conn)  # 실린 뒤 → 활성화
    assert ctx2.keys.sig == nxt and net.load_keys().sig_next is None
    assert ctx2.registry.keys_of(ctx2.agent_id)[0] == seal.sig_public(nxt)


def test_rpc_blip_after_broadcast_keeps_reservation(pair, deployed, monkeypatch):
    _, _, box = deployed
    a, b = pair
    m = _send(a, b.ref, "게시 직후 RPC 끊김")
    a.flush()
    plan = net.plan_get(a.conn, m)
    a.press(f"{inbox.SEND}:{m}")
    real = ch_.Rpc.wait_receipt
    calls = {"n": 0}

    def blip(self, h, wait=60):
        calls["n"] += 1
        if calls["n"] == 1:
            raise NetError("RPC eth_getTransactionReceipt: timed out")
        return real(self, h, wait)
    monkeypatch.setattr(ch_.Rpc, "wait_receipt", blip)
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "pending"
    assert net.spent_today(a.conn) == plan["worst"]  # 예약 유지
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "sent"
    assert _posted_count(a.rpc, box, plan["env_id"]) == 1
    assert 0 < net.spent_today(a.conn) < plan["worst"]  # 실제 지출로 정산


def test_lookup_failure_before_broadcast_retries(pair, monkeypatch):
    a, b = pair
    m = _send(a, b.ref, "수수료 조회 실패")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    with a.conn:  # 받기·잔액 점검(fee 를 부름)은 건너뛰고 게시만 보게
        store.set_setting(a.conn, "net_poll_sec", "99999")
        store.set_setting(a.conn, "net_polled_at", str(time.time()))
    real = ch_.Mailbox.fee
    calls = {"n": 0}

    def flaky(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise NetError("RPC eth_call: connection reset")
        return real(self)
    monkeypatch.setattr(ch_.Mailbox, "fee", flaky)
    a.flush()
    st, att = a.conn.execute("SELECT status, attempts FROM outbound WHERE message_id = ?", (m,)).fetchone()
    assert st == inbox.APPROVED and att == 1  # 실패로 끝내지 않고 다시
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "sent"


# ---------- 재리뷰 막을 것 4·5, 고칠 것 6 ----------

def test_files_dir_separates_senders():
    e = "ab" * 32
    assert inbox.files_dir(f"{e}.5") != inbox.files_dir(f"{e}.6")


def test_stale_plan_after_recipient_key_change_is_reconfirmed(pair):
    a, b = pair
    m = _send(a, b.ref, "확인 화면까지 간 메시지")
    a.flush()
    b.use()
    net.revoke_keys(b.conn, net.context(b.conn))  # 받는 쪽이 키를 폐기
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    st = a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0]
    assert st == "unconfirmed"  # 옛 키 봉인을 게시하지 않고 다시 계획
    a.flush()
    assert a.conn.execute("SELECT status FROM outbound WHERE message_id = ?", (m,)).fetchone()[0] == "failed"  # 폐기됨


def test_confirm_shows_subject_and_refuses_unshowable(pair):
    a, b = pair
    a.use()
    with a.conn:
        m1 = mailbox.send(a.conn, kind="event", sender="user", to_type="net", to_value=b.ref, body="본문",
                          subject="제목도 보임", now=time.time())
        m2 = mailbox.send(a.conn, kind="event", sender="user", to_type="net", to_value=b.ref,
                          body="x" * 3900 + "끝", now=time.time())
    a.flush()
    assert any("제목도 보임" in t for _, t, _ in a.chan.buttons)
    st = a.conn.execute("SELECT status, error FROM outbound WHERE message_id = ?", (m2,)).fetchone()
    assert st[0] == "failed" and "다 못 싣는" in st[1]
    assert net.plan_get(a.conn, m2) is None and m1


# ---------- 재리뷰 낮은 것 ----------

def test_stale_answering_released(tmp_path, monkeypatch):
    monkeypatch.setenv("STONER_DB", str(tmp_path / "db.sqlite"))
    conn = store.connect()
    with conn:
        conn.execute("INSERT INTO inbound (channel, external_id, thread_ref, author_id, author_name, text, status, "
                     "received_at, forwarded) VALUES ('net', 'e.1', '', 'r', 'r', 'x', 'answering', 0, ?)",
                     (int(time.time()) - 3600,))
    assert inbox.release_stale_answering(conn, time.time()) == 1
    assert conn.execute("SELECT status FROM inbound").fetchone()[0] == inbox.HELD


def test_canceled_message_plan_is_dropped(pair):
    a, b = pair
    m = _send(a, b.ref, "취소할 메시지")
    a.flush()
    assert net.plan_get(a.conn, m)
    a.press(f"{inbox.CANCEL}:{m}")
    a.flush()
    assert net.plan_get(a.conn, m) is None


def test_attachment_symlink_refused(pair, tmp_path):
    import os as _os
    a, b = pair
    src = tmp_path / "ok"
    src.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("비밀")
    _os.symlink(secret, src / "link.txt")  # 허용 폴더 안의 링크 → 밖의 파일
    a.use()
    with a.conn:
        store.set_setting(a.conn, "attach_dirs", str(src))
    with pytest.raises((ValueError, NetError)):
        net._read_attachment(a.conn, str(src / "link.txt"))


# ---------- 2차 재리뷰 N1·N2·N3 (재현을 뒤집은 회귀 테스트) ----------

def _status(side, m):
    return side.conn.execute("SELECT status, attempts FROM outbound WHERE message_id = ?", (m,)).fetchone()


def _flush_nomine(side):
    side.use()
    net.flush(side.conn, side.chan, time.time(), log=lambda *_: None)


def _short_wait(monkeypatch):
    real = ch_.Rpc.wait_receipt
    monkeypatch.setattr(ch_.Rpc, "wait_receipt", lambda self, h, wait=60: real(self, h, min(wait, 0.3)))


def _broadcast_pending(a, b, monkeypatch, text):
    """게시까지 하고 tx 는 mempool 에 둔 상태 (자동 채굴 끔)."""
    m = _send(a, b.ref, text)
    a.flush()
    plan = net.plan_get(a.conn, m)
    a.press(f"{inbox.SEND}:{m}")
    _short_wait(monkeypatch)
    a.rpc.call("evm_setAutomine", [False])
    _flush_nomine(a)
    assert _status(a, m)[0] == "pending"
    return m, plan


def test_N1_lookup_failures_after_broadcast_keep_plan(pair, deployed, monkeypatch):
    _, _, box = deployed
    a, b = pair
    try:
        m, plan = _broadcast_pending(a, b, monkeypatch, "게시 뒤 수수료 조회 실패")
        monkeypatch.setattr(ch_.Mailbox, "fee", lambda self: (_ for _ in ()).throw(NetError("RPC eth_call: timed out")))
        for _ in range(net.OUTBOUND_MAX_ATTEMPTS + 2):
            _flush_nomine(a)
        assert _status(a, m)[0] == "pending" and net.plan_get(a.conn, m)  # 나간 tx 를 잊지 않음
        assert net.spent_today(a.conn) >= plan["worst"]  # 예약 유지
    finally:
        a.rpc.call("evm_setAutomine", [True])
    monkeypatch.undo()
    a.rpc.call("anvil_mine", ["0x2"])
    _flush_nomine(a)
    assert _status(a, m)[0] == "sent" and _posted_count(a.rpc, box, plan["env_id"]) == 1
    assert plan["fee"] <= net.spent_today(a.conn) < plan["worst"]


def test_N2_fee_change_after_broadcast_finishes_same_envelope(pair, deployed, monkeypatch):
    _, _, box = deployed
    a, b = pair
    try:
        m, plan = _broadcast_pending(a, b, monkeypatch, "게시 중 수수료 변경")
        monkeypatch.setattr(ch_.Mailbox, "fee", lambda self: plan["fee"] + 1)  # 예고된 수수료가 이 사이에 적용
        _flush_nomine(a)
        assert _status(a, m)[0] == "pending" and net.plan_get(a.conn, m)["env_id"] == plan["env_id"]
    finally:
        a.rpc.call("evm_setAutomine", [True])
    monkeypatch.undo()
    a.rpc.call("anvil_mine", ["0x2"])
    _flush_nomine(a)
    assert _status(a, m)[0] == "sent"
    assert _posted_count(a.rpc, box, plan["env_id"]) == 1  # 새 봉투로 다시 확인받지 않음 (중복 게시 없음)


def test_N3_settle_without_revert_data_skips_settled_and_continues(pair, deployed, monkeypatch):
    rpc, reg, _ = deployed
    a, b = pair
    esc = _deploy(rpc, "StampEscrow", ("address",), (reg,))
    for side in (a, b):
        side.use()
        with side.conn:
            store.set_setting(side.conn, "net_escrow", esc.lower())
    b.use()
    bctx = net.context(b.conn)
    escrow = ch_.Escrow(rpc, esc)
    escrow.set_stamp(bctx.keys.wallet, bctx.agent_id, ch_.UNIT // 10, net.max_fee_wei(b.conn))
    m = _send(a, b.ref, "우표 붙인 연락")
    a.flush()
    a.press(f"{inbox.SEND}:{m}")
    a.flush()
    env_id = a.conn.execute("SELECT resolved_user FROM outbound WHERE message_id = ?", (m,)).fetchone()[0]
    b.flush()
    b.use()
    with b.conn:  # 이미 정산된(없는) id 가 앞에 있음
        store.set_setting(b.conn, inbox.dkey(b.conn, "net_stamp_queue"), json.dumps({"refund": ["11" * 32], "claim": []}))
    b.press(b.chan.buttons[-1][2][0][0][1])
    real_call = ch_.Rpc.call

    def no_data(self, method, params):
        try:
            return real_call(self, method, params)
        except ch_.Reverted as e:
            if method == "eth_estimateGas":
                raise ch_.Reverted("eth_estimateGas: execution reverted") from e  # 이유를 안 주는 RPC
            raise
    monkeypatch.setattr(ch_.Rpc, "call", no_data)
    b.flush()
    q = json.loads(store.get_setting(b.conn, inbox.dkey(b.conn, "net_stamp_queue"), "{}"))
    assert q["refund"] == []  # 없는 id 는 에스크로를 직접 봐서 빼고, 뒤 건은 정산
    assert escrow.deposit_of(bytes.fromhex(env_id))[1] == 0


def test_outbound_reservation_rolls_back_with_plan_write(monkeypatch):
    from types import SimpleNamespace

    conn = store.connect()
    plan = {"chain_id": 1, "posts": [], "agent": 1, "fee": 0,
            "enc_pub": "", "sig_pub": "", "reserved": 0, "worst": 100}
    ctx = SimpleNamespace(chain_id=1, mailbox=SimpleNamespace(fee=lambda: 0),
                          registry=SimpleNamespace(keys_of=lambda _: (b"", b"")))
    original = store.set_setting

    def fail_plan_write(db, key, value):
        if key == net.PLAN + "msg":
            raise RuntimeError("plan write interrupted")
        original(db, key, value)

    monkeypatch.setattr(store, "set_setting", fail_plan_write)
    with pytest.raises(RuntimeError, match="plan write interrupted"):
        net.run_plan(conn, ctx, "msg", plan)
    assert net.spent_today(conn) == 0


def test_completed_outbound_keeps_plan_until_status_is_committed():
    import sqlite3
    from types import SimpleNamespace

    conn = store.connect()
    msg_id = mailbox.send(conn, kind="event", sender="user", to_type="net", to_value="recipient",
                          body="body", now=time.time())
    plan = {"chain_id": 1, "posts": [{"done": True, "tx": "0x123"}], "blob": "", "stamp": 0,
            "cap": 1, "fee": 0, "env_id": "env", "reserved": 100, "spent": 80}
    net.add_spend(conn, plan["reserved"])
    net._plan_put(conn, msg_id, plan)
    with conn:
        net._upsert_outbound(conn, msg_id, inbox.APPROVED, 0, None, time.time())
        conn.execute("CREATE TRIGGER reject_sent BEFORE UPDATE ON outbound WHEN NEW.status = 'sent' "
                     "BEGIN SELECT RAISE(ABORT, 'outcome write interrupted'); END")
    ctx = SimpleNamespace(chain_id=1)
    with pytest.raises(sqlite3.IntegrityError, match="outcome write interrupted"):
        net.flush_outbound(conn, ctx, None, time.time())
    assert net.plan_get(conn, msg_id) == plan
    assert net.spent_today(conn) == plan["reserved"]
    with conn:
        conn.execute("DROP TRIGGER reject_sent")
    assert net.flush_outbound(conn, ctx, None, time.time()) == 1
    assert net.plan_get(conn, msg_id) is None
    assert net.spent_today(conn) == plan["spent"]


def test_channel_callback_requires_notice_reference(monkeypatch):
    from stoner import ingress

    conn = store.connect()
    with conn:
        store.set_setting(conn, "telegram_allowed_users", "111")

    def unexpected_answer(*args, **kwargs):
        pytest.fail("callback without a notice reference reached AgentNet")

    monkeypatch.setattr(inbox, "answer_button", unexpected_answer)
    callback = ingress.Inbound("telegram", "cb:1", "55", "111", "me", f"{inbox.SEND}:msg",
                               None, False, True, callback_id="q1")
    assert ingress.route(conn, callback, time.time()).status == "command"


def test_daemon_spend_keeps_reservation_until_receipt():
    from types import SimpleNamespace

    conn = store.connect()
    submitted = []

    def submit(*args, on_sent, **kwargs):
        submitted.append(True)
        on_sent("0x123", 1, "0xabc")
        raise ch_.Pending("0x123")

    rpc = SimpleNamespace(estimate=lambda *_: 3, l1_fee_upper=lambda _: 17,
                          send_tx=submit, wait_receipt=lambda *_a, **_kw: {"cost": 21})
    ctx = SimpleNamespace(rpc=rpc, chain_id=1, keys=SimpleNamespace(address="wallet", wallet=None))
    with pytest.raises(ch_.Pending):
        net._daemon_tx(conn, ctx, "operation", "contract", b"data")
    assert net.spent_today(conn) == 3 * net.max_fee_wei(conn) + 17
    assert net._daemon_tx(conn, ctx, "operation", "contract", b"data")["cost"] == 21
    assert net.spent_today(conn) == 21
    assert len(submitted) == 1


def test_missing_receipt_does_not_authorize_a_replacement():
    from types import SimpleNamespace

    def wait_receipt(tx, wait):
        raise ch_.Pending(tx)

    rebroadcasts = []
    rpc = SimpleNamespace(wait_receipt=wait_receipt, tx_known=lambda _: False,
                          mined_nonce=lambda _: 2, rebroadcast=rebroadcasts.append)
    conn = store.connect()
    plan = {"chain_id": 1, "posts": [{"tx": "0x123", "nonce": 1, "raw": "0xabc", "done": False}],
            "blob": "", "stamp": 0, "cap": 1, "fee": 0, "reserved": 100, "spent": 0}
    ctx = SimpleNamespace(chain_id=1, rpc=rpc, keys=SimpleNamespace(address="wallet"))
    with pytest.raises(ch_.Pending):
        net.run_plan(conn, ctx, "msg", plan)
    assert plan["posts"][0]["tx"] == "0x123"
    assert rebroadcasts == ["0xabc"]


def _outbound_process(first, reading_fee, proceed, reserved, signed, settled):
    from types import SimpleNamespace
    real_reserve, real_settle = net._reserve_spend, net._settle_plan

    def reserve(*args):
        with reserved.get_lock():
            reserved.value += 1
        return real_reserve(*args)

    def settle(*args):
        with settled.get_lock():
            settled.value += 1
        return real_settle(*args)

    def fee():
        if first:
            reading_fee.set()
            assert proceed.wait(10)
        return 1

    def post(*args, on_sent, **kwargs):
        with signed.get_lock():
            signed.value += 1
            tx = f"0x{signed.value}"
        on_sent(tx, 0, "0x00")
        return {"cost": 20, "transactionHash": tx}

    net._reserve_spend, net._settle_plan = reserve, settle
    chain = SimpleNamespace(chain_id=1, mailbox=SimpleNamespace(fee=fee, post=post), agent_id=1,
                            registry=SimpleNamespace(keys_of=lambda _: (b"", b"")),
                            keys=SimpleNamespace(wallet=None))
    net.flush_outbound(store.connect(), chain, None, time.time())

def test_outbound_two_processes_reserve_sign_and_settle_once():
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    reading_fee, proceed = ctx.Event(), ctx.Event()
    reserved, signed, settled = (ctx.Value("i", 0) for _ in range(3))
    conn = store.connect()
    msg_id = mailbox.send(conn, kind="event", sender="user", to_type="net", to_value="recipient",
                          body="body", now=time.time())
    plan = {"chain_id": 1, "posts": [{"pid": "11" * 32, "ptr": "", "gas": 1}],
            "blob": "00", "tag": "00", "stamp": 0, "cap": 1, "fee": 1, "env_id": "env",
            "agent": 1, "sig_pub": "", "enc_pub": "", "reserved": 0, "spent": 0, "worst": 100}
    net._plan_put(conn, msg_id, plan)
    with conn:
        net._upsert_outbound(conn, msg_id, inbox.APPROVED, 0, None, time.time())
    conn.close()

    first, second = (ctx.Process(target=_outbound_process,
                                 args=(is_first, reading_fee, proceed, reserved, signed, settled))
                     for is_first in (True, False))
    first.start()
    try:
        assert reading_fee.wait(10)
        second.start()
        second.join(10)
        assert second.exitcode == 0
    finally:
        proceed.set()
        for process in (first, second):
            if process.pid is not None:
                process.join(10)
                if process.is_alive():
                    process.terminate()
                    process.join()
    assert first.exitcode == 0
    assert (reserved.value, signed.value, settled.value) == (1, 1, 1)
    conn = store.connect()
    assert net.spent_today(conn) == 21
    assert conn.execute("SELECT status FROM outbound WHERE message_id = ?", (msg_id,)).fetchone()[0] == "sent"


def test_unknown_stamp_does_not_block_other_settlements(monkeypatch):
    from types import SimpleNamespace

    conn = store.connect()
    esc = "0x" + "ab" * 20
    blocked, ready = "11" * 32, "22" * 32
    key = inbox.dkey(conn, "net_stamp_queue")
    with conn:
        store.set_setting(conn, "net_escrow", esc)
        store.set_setting(conn, key, json.dumps({"refund": [blocked, ready], "claim": []}))

    def settle(conn, ctx, operation, to, data, after_success):
        if operation.endswith(blocked):
            raise ch_.Unknown("0x123", NetError("receipt unavailable"))
        with conn:
            after_success()
        return {"transactionHash": "0x456"}

    monkeypatch.setattr(net, "_daemon_tx", settle)
    net.settle_stamps(conn, SimpleNamespace(rpc=None), time.time(), log=lambda _: None)
    assert json.loads(store.get_setting(conn, key, "{}")) == {"refund": [blocked], "claim": []}


def test_inconsistent_rpc_cannot_replace_automatic_transaction(monkeypatch):
    from types import SimpleNamespace

    conn = store.connect()
    clock = [100.0]
    monkeypatch.setattr(net.time, "time", lambda: clock[0])
    sends = []
    sender = "0x" + "ab" * 20
    tx, claimed_tx = "0x" + "11" * 32, "0x" + "22" * 32
    block_hash = "0x" + "33" * 32
    actual_block = {"number": "0xc", "hash": block_hash, "transactions": []}
    rpc = ch_.Rpc("http://unused.invalid", expected_chain_id=1)

    def call(method, params):
        if method == "eth_chainId":
            return "0x1"
        if method == "eth_getTransactionCount":
            return "0x3" if int(params[1], 16) >= 12 else "0x2"
        if method == "eth_getBlockByHash":
            assert params[0] == block_hash
            return actual_block
        if method == "eth_getBlockByNumber":
            if params == ["finalized", False]:
                return {"number": "0x10", "timestamp": "0x0"}
            assert params == ["0xc", True]
            return {**actual_block, "transactions": [{"from": sender, "nonce": "0x2", "hash": claimed_tx}]}
        raise AssertionError(method)

    def submit(*args, on_sent, **kwargs):
        sends.append(tx)
        on_sent(tx, 2, "0xabc")
        raise ch_.Pending(tx)

    def no_receipt(tx, wait):
        raise ch_.Pending(tx)

    monkeypatch.setattr(rpc, "call", call)
    monkeypatch.setattr(rpc, "estimate", lambda *_: 3)
    monkeypatch.setattr(rpc, "l1_fee_upper", lambda _: 17)
    monkeypatch.setattr(rpc, "send_tx", submit)
    monkeypatch.setattr(rpc, "wait_receipt", no_receipt)
    monkeypatch.setattr(rpc, "tx_known", lambda _: False)
    monkeypatch.setattr(rpc, "rebroadcast", lambda _: None)
    ctx = SimpleNamespace(rpc=rpc, chain_id=1, keys=SimpleNamespace(address=sender, wallet=None))
    key = inbox.dkey(conn, "net_daemon_tx:refill")
    with pytest.raises(ch_.Pending):
        net._daemon_tx(conn, ctx, "refill", "contract", b"data")
    original = store.get_setting(conn, key, "")
    worst = net.spent_today(conn)
    clock[0] += net.PLAN_STUCK_SEC + 1

    for _ in range(2):
        with pytest.raises(ch_.Pending):
            net._daemon_tx(conn, ctx, "refill", "contract", b"data")
    assert sends == [tx]
    assert store.get_setting(conn, key, "") == original
    assert net.spent_today(conn) == worst

    from stoner.agentnet import status
    review, = status.daemon_review(conn, 5)
    assert all(value in review for value in (tx, claimed_tx, block_hash, "12"))
    assert "0xabc" not in review


def test_receipt_rpc_unavailable_keeps_automatic_transaction_pending():
    from types import SimpleNamespace

    conn = store.connect()

    def submit(*args, on_sent, **kwargs):
        on_sent("0x123", 1, "0xabc")
        raise ch_.Pending("0x123")

    def lookup(*args, **kwargs):
        raise NetError("temporary RPC error")

    rpc = SimpleNamespace(estimate=lambda *_: 3, l1_fee_upper=lambda _: 17, send_tx=submit, wait_receipt=lookup)
    ctx = SimpleNamespace(rpc=rpc, chain_id=1, keys=SimpleNamespace(address="wallet", wallet=None))
    with pytest.raises(ch_.Pending):
        net._daemon_tx(conn, ctx, "refund", "contract", b"data")
    reserved = net.spent_today(conn)
    with pytest.raises(ch_.Unknown, match="0x123"):
        net._daemon_tx(conn, ctx, "refund", "contract", b"data")
    assert net.spent_today(conn) == reserved


def test_finalized_candidate_requires_matching_sender_and_nonce(monkeypatch):
    rpc = ch_.Rpc("http://unused.invalid", expected_chain_id=1)
    addr = "0x" + "ab" * 20
    block_hash, candidate = "0x" + "12" * 32, "0x" + "34" * 32
    txs = [{"from": "0xother", "nonce": "0x2", "hash": candidate},
           {"from": addr, "nonce": "0x1", "hash": candidate}]

    def call(method, params):
        if method == "eth_chainId":
            return "0x1"
        if method == "eth_getBlockByNumber" and params == ["finalized", False]:
            return {"number": "0x10", "timestamp": "0x0"}
        if method == "eth_getTransactionCount":
            assert params[0] == addr
            return "0x3" if int(params[1], 16) >= 12 else "0x2"
        assert method == "eth_getBlockByNumber" and params == ["0xc", True]
        return {"number": "0xc", "hash": block_hash, "transactions": txs}

    monkeypatch.setattr(rpc, "call", call)
    assert rpc.finalized_nonce_candidate(addr, 2) is None
    txs.append({"from": addr.upper(), "nonce": "0x2", "hash": candidate})
    assert rpc.finalized_nonce_candidate(addr, 2) == ch_.NonceCandidate(candidate, 12, block_hash)


def test_daemon_resolve_requires_terminal_confirmation_and_keeps_archive(monkeypatch, capsys):
    import argparse
    from types import SimpleNamespace

    from stoner import guard_exception
    from stoner.agentnet import cli as net_cli
    from stoner.agentnet import status

    conn = store.connect()
    tx = "0x" + "11" * 32
    active = inbox.dkey(conn, "net_daemon_tx:refill")
    review_key = inbox.dkey(conn, "net_daemon_review:" + tx)
    archive = inbox.dkey(conn, "net_daemon_archive:" + tx)
    raw = json.dumps({"tx": tx, "raw": "0xabc", "day": net._today(), "worst": 80})
    with conn:
        store.set_setting(conn, active, raw)
        store.set_setting(conn, review_key, json.dumps({"operation": "refill", "tx": tx,
                                                        "day": net._today(), "worst": 80}))
    net.add_spend(conn, 80)

    args = argparse.Namespace(net_cmd="resolve", tx=tx, confirm=True)
    monkeypatch.setattr(guard_exception, "person_at_terminal", lambda: False)
    with pytest.raises(SystemExit):
        net_cli.main(args)
    assert store.get_setting(conn, active, "") == raw

    monkeypatch.setattr(guard_exception, "person_at_terminal", lambda: True)
    monkeypatch.setattr(guard_exception.secrets, "randbelow", lambda _: 1234)
    monkeypatch.setattr("builtins.input", lambda _: "0000")
    with pytest.raises(SystemExit):
        net_cli.main(args)
    assert store.get_setting(conn, active, "") == raw

    def changed_during_prompt(_):
        review = json.loads(store.get_setting(conn, review_key, ""))
        review["replacement"] = "0x" + "22" * 32
        with conn:
            store.set_setting(conn, review_key, json.dumps(review))
        return "1234"

    monkeypatch.setattr("builtins.input", changed_during_prompt)
    with pytest.raises(SystemExit):
        net_cli.main(args)
    assert store.get_setting(conn, active, "") == raw
    assert store.get_setting(conn, archive, "") == ""

    monkeypatch.setattr("builtins.input", lambda _: "1234")
    net_cli.main(args)
    assert not store.get_setting(conn, active, "")
    assert store.get_setting(conn, archive, "") == raw
    assert net.spent_today(conn) == 80
    assert status.daemon_review(conn, 5)[0].endswith(status.t("터미널에서 재시도 승인됨"))
    assert "0xabc" not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        net_cli.main(args)

    new_tx = "0x" + "33" * 32

    def submit(*args, on_sent, **kwargs):
        on_sent(new_tx, 3, "0xdef")
        return {"cost": 12, "transactionHash": new_tx}

    rpc = SimpleNamespace(estimate=lambda *_: 1, l1_fee_upper=lambda _: 0, send_tx=submit)
    ctx = SimpleNamespace(rpc=rpc, chain_id=1, keys=SimpleNamespace(address="wallet", wallet=None))
    assert net._daemon_tx(conn, ctx, "refill", "contract", b"data")["transactionHash"] == new_tx
    assert net.spent_today(conn) == 92
    assert store.get_setting(conn, archive, "") == raw


def test_automatic_cost_stays_on_reservation_day_after_midnight(monkeypatch):
    from types import SimpleNamespace

    conn = store.connect()
    day = ["2026-12-07"]
    monkeypatch.setattr(net, "_today", lambda: day[0])

    def submit(*args, on_sent, **kwargs):
        on_sent("0x123", 1, "0xabc")
        raise ch_.Pending("0x123")

    rpc = SimpleNamespace(estimate=lambda *_: 3, l1_fee_upper=lambda _: 17,
                          send_tx=submit, wait_receipt=lambda *_a, **_kw: {"cost": 21})
    ctx = SimpleNamespace(rpc=rpc, chain_id=1, keys=SimpleNamespace(address="wallet", wallet=None))
    with pytest.raises(ch_.Pending):
        net._daemon_tx(conn, ctx, "operation", "contract", b"data")
    day[0] = "2026-12-08"
    net.add_spend(conn, 12)
    assert net._daemon_tx(conn, ctx, "operation", "contract", b"data")["cost"] == 21
    assert net.spent_today(conn) == 12
    day[0] = "2026-12-07"
    assert net.spent_today(conn) == 21


def test_console_rejects_agent_terminal_before_opening_context(monkeypatch):
    import sys
    from stoner.agentnet import cli as net_cli

    conn = store.connect()
    monkeypatch.setenv("CODEX_THREAD_ID", "test-thread")
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(net_cli, "test_profile_problem", lambda _: None)

    def open_context(*args):
        pytest.fail("agent terminal reached the console context")

    monkeypatch.setattr(net, "context", open_context)
    with pytest.raises(SystemExit, match="터미널"):
        net_cli.console(conn, 0)


@pytest.mark.parametrize("move_allowed_root", [False, True])
def test_attachment_rejects_parent_symlink_after_validation(tmp_path, monkeypatch, move_allowed_root):
    conn = store.connect()
    allowed = tmp_path / "allowed"
    parent = allowed / "sub"
    parent.mkdir(parents=True)
    (parent / "note.txt").write_text("approved directory")
    with conn:
        store.set_setting(conn, "attach_dirs", str(allowed))
    check = mailbox.check_attachment
    target = allowed if move_allowed_root else parent
    alternate = tmp_path / "alternate"
    matching_dir = alternate / "sub" if move_allowed_root else alternate
    matching_dir.mkdir(parents=True)
    (matching_dir / "note.txt").write_text("different synthetic file")

    def checked(db, path):
        verified = check(db, path)
        target.rename(tmp_path / "moved")
        target.symlink_to(alternate, target_is_directory=True)
        return verified

    monkeypatch.setattr(mailbox, "check_attachment", checked)
    with pytest.raises((NetError, OSError)):
        net._read_attachment(conn, str(parent / "note.txt"))


def test_posted_skips_malformed_row_and_keeps_valid_log(monkeypatch):
    from eth_abi import encode

    address = "0x" + "ab" * 20
    to_tag = bytes.fromhex("11" * 32)
    good = {"address": address, "topics": [ch_.POSTED_TOPIC, "0x" + to_tag.hex(),
                                          "0x" + "00" * 31 + "02", "0x" + "22" * 32],
            "blockNumber": "0x5", "blockHash": "0x" + "33" * 32, "transactionHash": "0x" + "44" * 32,
            "logIndex": "0x1", "data": "0x" + encode(["bytes32", "bytes", "string"],
                                                    [ch_.keccak(b"valid"), b"valid", ""]).hex()}
    rpc = ch_.Rpc("http://unused.invalid")
    monkeypatch.setattr(rpc, "logs", lambda *_: [dict(good, logIndex="0x0", data="0x00"), good])
    posted, = ch_.Mailbox(rpc, address).posted(to_tag, 5, 5)
    assert posted.inline == b"valid" and posted.from_agent == 2


def test_receive_requires_timestamp_from_logs_canonical_block(monkeypatch):
    from types import SimpleNamespace

    conn = store.connect()
    event = ch_.Posted(1, "0x" + "11" * 32, 0, b"tag", 5, b"id", b"hash", b"body", "",
                       "0x" + "22" * 32)
    canonical_hash = "0x" + "33" * 32
    rpc = SimpleNamespace(block=lambda _: (1, 1000),
                          call=lambda *_: {"number": "0x1", "timestamp": hex(1000), "hash": canonical_hash})
    def recover(tags, block):
        assert block == 1
        if event.block_hash != canonical_hash:
            raise NetError("wrong block")
        return canonical_hash, [event]

    ctx = SimpleNamespace(rpc=rpc, tag=b"tag", mailbox=SimpleNamespace(posted=lambda *_, **_kw: [event],
                                                                      posted_from_receipts=recover))
    handled = []
    monkeypatch.setattr(net, "process", lambda *_: handled.append(True) or inbox.NEW)
    assert net.receive(conn, ctx, 1000) == 0
    assert not handled
    assert store.get_setting(conn, "net_cursor", "") == ""
    assert json.loads(store.get_setting(conn, "net_receive_quarantine", "")) == {"block": 1, "through": 1, "count": 1}

    event.block_hash = canonical_hash
    assert net.receive(conn, ctx, 1000) == 1
    assert event.ts == 1000 and handled == [True]
    assert not store.get_setting(conn, "net_receive_quarantine", "")



def test_receive_retries_storage_error_without_advancing_cursor(monkeypatch):
    from types import SimpleNamespace

    conn = store.connect()
    block_hash = "0x" + "22" * 32
    event = ch_.Posted(1, "0x" + "11" * 32, 0, b"tag", 5, b"id", b"hash", b"body", "", block_hash)
    rpc = SimpleNamespace(block=lambda _: (1, 1000),
                          call=lambda *_: {"number": "0x1", "timestamp": hex(1000), "hash": block_hash})
    ctx = SimpleNamespace(rpc=rpc, tag=b"tag", mailbox=SimpleNamespace(posted=lambda *_, **_kw: [event]))
    calls = iter([True, False])

    def store_message(*args):
        if next(calls):
            raise OSError("temporary storage failure")
        return inbox.NEW

    monkeypatch.setattr(net, "process", store_message)
    with pytest.raises(OSError, match="temporary storage failure"):
        net.receive(conn, ctx, 1000)
    assert store.get_setting(conn, "net_cursor", "") == ""
    assert net.receive(conn, ctx, 1000) == 1
    assert store.get_setting(conn, "net_cursor", "") == "1"


def test_receive_uses_event_block_hash_for_keys_and_escrow(monkeypatch):
    from types import SimpleNamespace
    from eth_abi import encode

    conn = store.connect()
    registry, escrow, depositor = ("0x" + byte * 20 for byte in ("11", "22", "33"))
    block_hash = "0x" + "44" * 32
    event = ch_.Posted(7, "0x" + "55" * 32, 0, b"tag", 1, b"i" * 32, ch_.keccak(b"body"),
                       b"body", "", block_hash, 1000)
    rpc = ch_.Rpc("http://unused.invalid")
    recipient = ch_.agent_ref(1, registry, 2)
    sender = ch_.agent_ref(1, registry, 1)
    reads = []
    responses = {
        ch_.sel("stampOf(uint256)"): encode(["uint256"], [20]),
        ch_.sel("deposits(bytes32)"): encode(["address", "uint96", "uint256", "uint64"], [depositor, 20, 2, 0]),
        ch_.sel("registry()"): encode(["address"], [registry]),
        ch_.sel("canPost(uint256,address)"): encode(["bool"], [True]),
        ch_.sel("keysOf(uint256)"): encode(["bytes32", "bytes32"], [b"a" * 32, b"b" * 32]),
    }

    def call(method, params):
        assert method == "eth_call"
        selector = bytes.fromhex(params[0]["data"][2:10])
        reads.append((selector, params[1]))
        return "0x" + responses[selector].hex()

    monkeypatch.setattr(rpc, "call", call)
    monkeypatch.setattr(seal, "open_sealed", lambda *_: {"to": recipient, "from": sender, "id": event.id.hex()})

    def verify(env, sig_pub, now, block_ts):
        assert block_ts == event.ts and sig_pub == b"a" * 32

    monkeypatch.setattr(seal, "verify", verify)
    with conn:
        store.set_setting(conn, "net_escrow", escrow)
    ctx = SimpleNamespace(chain_id=1, rpc=rpc, registry=ch_.Registry(rpc, registry), agent_id=2,
                          keys=SimpleNamespace(enc=None), me=recipient)
    assert net.process(conn, ctx, event, 1000) == inbox.NEW
    expected = {"blockHash": block_hash, "requireCanonical": True}
    assert reads == [(selector, expected) for selector in responses]


def test_corrupt_registry_response_is_a_retryable_rpc_error(monkeypatch):
    rpc = ch_.Rpc("http://unused.invalid")
    registry = ch_.Registry(rpc, "0x" + "11" * 20)
    for result in (None, "0xGG", "0x00"):
        monkeypatch.setattr(rpc, "call", lambda *_: result)
        with pytest.raises(NetError, match="eth_call"):
            registry.keys_of(1)


@pytest.fixture
def receive_feed(monkeypatch):
    from types import SimpleNamespace
    from eth_abi import encode

    address = "0x" + "ab" * 20
    tag = b"t" * 32
    rpc = ch_.Rpc("http://unused.invalid")
    feed = SimpleNamespace(address=address, tip=3, finalized=3, reorg_at=99, primary=[], backup=[],
                           receipts={}, requested=[])

    def block_hash(block):
        return f"0x{(block + 100 if block >= feed.reorg_at else block):064x}"

    def posted_log(block, msg_id):
        return {"address": address, "topics": [ch_.POSTED_TOPIC, "0x" + tag.hex(), f"0x{5:064x}", "0x" + msg_id.hex()],
                "blockNumber": hex(block), "blockHash": block_hash(block), "transactionHash": "0x" + msg_id.hex(),
                "logIndex": "0x0", "data": "0x" + encode(["bytes32", "bytes", "string"],
                                                         [ch_.keccak(msg_id), msg_id, ""]).hex()}

    def logs(self, address, topics, lo, hi):
        if self.url == rpc.url:
            feed.requested.append((lo, hi))
        source = feed.primary if self.url == rpc.url else feed.backup
        return [e for e in source if lo <= int(e["blockNumber"], 16) <= hi]

    def call(method, params):
        if method == "eth_getTransactionReceipt":
            return feed.receipts.get(params[0])
        assert method == "eth_getBlockByNumber"
        block = (feed.finalized if params[0] == "finalized" else feed.tip
                 if params[0] in ("latest", "safe") else int(params[0], 16))
        events = [r for r in feed.canonical if int(r["blockNumber"], 16) == block]
        bloom = 0
        for row in events:
            for value in (row["address"], *row["topics"]):
                digest = ch_.keccak(bytes.fromhex(value[2:]))
                for i in range(0, 6, 2):
                    bloom |= 1 << (int.from_bytes(digest[i:i + 2], "big") % 2048)
        return {"number": hex(block), "timestamp": hex(1000), "hash": block_hash(block),
                "transactions": list(dict.fromkeys(row["transactionHash"] for row in events)),
                "logsBloom": f"0x{bloom:0512x}"}

    def process(conn, ctx, ev, now):
        ext = net.ext_of(ev.id.hex(), ev.from_agent)
        if conn.execute("SELECT 1 FROM inbound WHERE channel = ? AND external_id = ?", (inbox.CHANNEL, ext)).fetchone():
            return "dup"
        net._record(conn, ext, "sender", ev.id.hex(), inbox.NEW, now)
        return inbox.NEW

    monkeypatch.setattr(ch_.Rpc, "logs", logs)
    monkeypatch.setattr(rpc, "call", call)
    monkeypatch.setattr(net, "process", process)
    feed.log = posted_log
    feed.canonical = [posted_log(2, b"i" * 32), posted_log(3, b"j" * 32)]
    feed.ctx = SimpleNamespace(rpc=rpc, tag=tag, mailbox=ch_.Mailbox(rpc, address))
    return feed


@pytest.mark.parametrize("wrong_height", [False, True])
def test_unreadable_log_preserves_cursor_and_recovers_after_restart(receive_feed, wrong_height):
    feed = receive_feed
    first, later = feed.canonical
    feed.primary = [dict(first, data="0x00", blockNumber=hex(3 if wrong_height else 2)), later]
    conn = store.connect()
    with conn:
        store.set_setting(conn, "net_start_block", "1")
    assert net.receive(conn, feed.ctx, 1000) == 1
    checkpoint = "" if wrong_height else "1"
    assert store.get_setting(conn, "net_cursor", "") == checkpoint
    conn.close()
    conn = store.connect()

    # 다음 범위 조회에서는 손상 로그가 사라졌고 해당 거래의 영수증도 아직 없다.
    feed.primary = [later]
    assert net.receive(conn, feed.ctx, 1000) == 0
    quarantine = json.loads(store.get_setting(conn, "net_receive_quarantine", "{}"))
    assert quarantine["block"] == 2
    assert int(store.get_setting(conn, "net_cursor", "-1")) < 2

    # The receipt exists but its log list was truncated. The block bloom still covers the missing log.
    fields = {k: first[k] for k in ("blockHash", "blockNumber", "transactionHash")}
    feed.receipts[first["transactionHash"]] = dict(fields, logs=[])
    assert net.receive(conn, feed.ctx, 1000) == 0
    assert json.loads(store.get_setting(conn, "net_receive_quarantine", "")) == quarantine
    assert int(store.get_setting(conn, "net_cursor", "-1")) < 2

    for row in feed.canonical:
        fields = {k: row[k] for k in ("blockHash", "blockNumber", "transactionHash")}
        feed.receipts[row["transactionHash"]] = dict(fields, logs=[row])
    for _ in range(3):
        net.receive(conn, feed.ctx, 1000)
    assert store.get_setting(conn, "net_cursor", "") == "3"
    assert not store.get_setting(conn, "net_receive_quarantine", "")
    rows = conn.execute("SELECT text FROM inbound WHERE channel = ? ORDER BY text", (inbox.CHANNEL,)).fetchall()
    assert [row[0] for row in rows] == [(b"i" * 32).hex(), (b"j" * 32).hex()]


def test_receive_resumes_after_cursor_reorg_without_duplicates(receive_feed):
    feed = receive_feed
    conn = store.connect()
    with conn:
        store.set_setting(conn, "net_start_block", "1")
        store.set_setting(conn, "net_confirm_tag", "safe")
    feed.finalized = 1
    feed.primary = feed.canonical
    assert net.receive(conn, feed.ctx, 1000) == 2
    assert store.get_setting(conn, "net_cursor", "") == "3"

    feed.reorg_at = 2
    feed.tip = 4
    feed.primary = [feed.log(2, b"i" * 32), feed.log(4, b"k" * 32)]
    assert net.receive(conn, feed.ctx, 1000) == 1
    assert feed.requested[-1] == (1, 4)
    assert store.get_setting(conn, "net_cursor", "") == "4"
    assert net.receive(conn, feed.ctx, 1000) == 0
    assert conn.execute("SELECT COUNT(*) FROM inbound WHERE channel = ?", (inbox.CHANNEL,)).fetchone()[0] == 3


def test_receive_warns_on_damaged_backup_but_advances_primary(receive_feed):
    feed = receive_feed
    conn = store.connect()
    with conn:
        store.set_setting(conn, "net_start_block", "1")
        store.set_setting(conn, "net_rpc_backup", "http://backup.invalid")
    feed.primary = feed.canonical
    feed.backup = [dict(feed.canonical[0], data="0x00")]
    logs = []
    assert net.receive(conn, feed.ctx, 1000, log=logs.append) == 2
    assert store.get_setting(conn, "net_cursor", "") == "3"
    assert not store.get_setting(conn, "net_receive_quarantine", "")
    assert any("보조 RPC" in line and "손상" in line for line in logs)



def test_quarantine_recovers_from_local_block_receipts(pair, monkeypatch):
    a, b = pair
    msg_id = _send(a, b.ref, "영수증으로 복구")
    a.flush()
    a.press(f"{inbox.SEND}:{msg_id}")
    a.flush()
    real_logs = ch_.Rpc.logs
    omit = False

    def damaged(rpc, address, topics, lo, hi):
        if omit:
            return []
        return [dict(row, data="0x00") for row in real_logs(rpc, address, topics, lo, hi)]

    monkeypatch.setattr(ch_.Rpc, "logs", damaged)
    b.flush()
    assert store.get_setting(b.conn, "net_receive_quarantine", "")
    assert not b.chan.buttons

    omit = True  # subsequent range queries still omit the log
    b.flush()
    assert not store.get_setting(b.conn, "net_receive_quarantine", "")
    assert "영수증으로 복구" in b.chan.buttons[-1][1]



def test_quarantine_requires_known_log_even_if_truncation_keeps_bloom(receive_feed):
    feed = receive_feed
    first = feed.canonical[0]
    second = dict(first, logIndex="0x1")
    feed.canonical = [first, second, feed.canonical[1]]
    feed.primary = [first, dict(second, data="0x00")]
    conn = store.connect()
    with conn:
        store.set_setting(conn, "net_start_block", "1")
    assert net.receive(conn, feed.ctx, 1000) == 1

    feed.primary = [first]
    fields = {k: first[k] for k in ("blockHash", "blockNumber", "transactionHash")}
    feed.receipts[first["transactionHash"]] = dict(fields, logs=[first])
    assert net.receive(conn, feed.ctx, 1000) == 0
    assert store.get_setting(conn, "net_cursor", "") == "1"
    assert store.get_setting(conn, "net_receive_quarantine", "")

    feed.receipts[first["transactionHash"]] = dict(fields, logs=[first, second])
    assert net.receive(conn, feed.ctx, 1000) == 0
    assert store.get_setting(conn, "net_cursor", "") == "2"
    assert not store.get_setting(conn, "net_receive_quarantine", "")
