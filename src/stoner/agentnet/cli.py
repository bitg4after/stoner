"""stoner net … (agentnet 설정·등록·상태). 받기·보내기는 stoner listen 이 하고, 보내기 주소는 stoner send --to net:<agentRef>.

일부러 없는 것: 받은 메시지 승인 CLI. 승인은 사용자가 채널 버튼으로만 함 (에이전트가 스스로 승인하지 못하게).
"""
import argparse
import json
import os
import time

from stoner import i18n, store

_EN = {
    'agentnet: 다른 사람의 stoner 로 체인을 거쳐 메시지 (docs/spec/agentnet-v0-draft.md)': "agentnet: message other people's stoner over a blockchain (docs/spec/agentnet-v0-draft.md)",
    '키 만들기(없으면) + RPC·컨트랙트 주소 저장': 'create keys (if none) and save the RPC and contract addresses',
    'AgentRegistry 에 이 stoner 를 에이전트로 등록 (데몬 지갑에 가스비 필요)': 'register this stoner as an agent in AgentRegistry (the daemon wallet needs gas)',
    'Agent Card 등 소개 문서 URI': 'URI of the Agent Card or other profile document',
    '내 agentRef·지갑·잔액·수수료': 'show my agentRef, wallet, balance and fee',
    '받기 한 회차 (확인 블록까지). 알림·승인 버튼은 stoner listen 이 올림': 'one receive round (up to the confirmed block); stoner listen posts the notices and approval buttons',
    'chainId {chain_id} · 키 {made}': 'chainId {chain_id} · keys {made}',
    '새로 만듦': 'created',
    '있던 것 사용': 'reused',
    '데몬 지갑: {addr}  ← 가스비·수수료용 {sym} 를 넣을 것 (상한 {cap} {sym})': 'daemon wallet: {addr}  ← fund it with {sym} for gas and fees (cap {cap} {sym})',
    '배포 정보 JSON (scripts/agentnet/<network>.json). 주면 --rpc 등 생략 가능': 'deployment JSON (scripts/agentnet/<network>.json); replaces --rpc etc.',
    '이미 등록됨: {ref}': 'already registered: {ref}',
    '등록됨: {ref}': 'registered: {ref}',
    'tx {tx} · 가스 {gas}': 'tx {tx} · gas {gas}',
    'owner = 데몬 지갑 (P0). 나중에 하드웨어 지갑으로 토큰을 넘기고 setOperator 로 데몬을 다시 지정': 'owner = daemon wallet (P0). Later, transfer the token to a hardware wallet and set the daemon again with setOperator',
    '(등록 전)': '(not registered)',
    'agentnet 사용 문서 보기 (dispatcher 용)': 'show the agentnet guide (for the dispatcher)',
    'agentnet 문서를 찾지 못함 ({root})': 'agentnet guide not found ({root})',
    '우편함 {box} 의 레지스트리 {got} ≠ 설정 {want}': 'mailbox {box} points at registry {got}, not {want}',
    '적용된 한도: 하루 지출 {daily} {sym} · 지갑 상한 {cap} {sym} · 가스 상한 {gwei} gwei': 'limits in effect: daily spend {daily} {sym} · wallet cap {cap} {sym} · gas cap {gwei} gwei',
    'owner = 데몬 지갑 (P0). 하드웨어 지갑으로 넘길 땐: 우표 정산 → revoke → 양도 → 새 owner 가 setKeys·setOperator (새 레지스트리는 양도 때 키도 지움)': 'owner = daemon wallet (P0). To move to a hardware wallet: settle stamps → revoke → transfer → the new owner runs setKeys/setOperator (the new registry clears keys on transfer)',
    '배포 정보의 {key} 는 무시함 (네트워크 설정이 아님)': 'ignored {key} from the deployment file (not a network setting)',
    'RPC 체인 {got} ≠ 배포 정보 체인 {want} — 다른 네트워크의 RPC': 'RPC chain {got} ≠ deployment chain {want} — RPC for another network',
    '콘솔은 테스트 프로필에서만 (STONER_HOME·STONER_NET_KEYFILE 로 분리한 scripts/agentnet/setup.sh 환경). 운영 stoner 는 Telegram 버튼으로 승인':
        'the console only runs in a test profile (scripts/agentnet/setup.sh with STONER_HOME and STONER_NET_KEYFILE); approve the live stoner with Telegram buttons',
    '받는 사람 지정 우표: 처음 보는 상대에게 요구할 우표 (0 이면 끔). 값 없이 부르면 상태': 'recipient stamp: what strangers must deposit (0 = off); no value = status',
    'StampEscrow 주소 (처음 한 번)': 'StampEscrow address (first time)',
    'StampEscrow 주소 없음 → --escrow <주소>': 'no StampEscrow address → --escrow <address>',
    '우표: {amt} (처음 보는 상대가 맡겨야 함 · 승인하면 돌려줌 · 거절·차단·7일 무시면 가져옴)': 'stamp: {amt} (strangers deposit it · refunded on approve · kept on decline/block/7 days ignored)',
    'A2A Agent Card 주소 (있으면 등록 파일 services 에 추가)': 'A2A Agent Card URL (added to the registration services if given)',
    '서명·암호화 키 교체 (체인 갱신 뒤 저장, 직전 암호화 키는 남겨 둠)': 'rotate signing and encryption keys (saved after the chain update; the previous encryption key is kept)',
    '이 에이전트 폐기 (체인의 키를 비움). 되돌리려면 rotate': 'revoke this agent (clears its keys on-chain); undo with rotate',
    '에이전트 조회: 소유자·키·등록 파일(이름·서비스)': 'look up an agent: owner, keys, registration file (name, services)',
    '키 교체됨: 서명키 {sig}… · 암호화키 {enc}…': 'keys rotated: signing {sig}… · encryption {enc}…',
    '폐기하면 이 에이전트로 받은 서명을 아무도 믿지 않고 게시도 막힘 → --yes 로 다시': 'revoking makes everyone distrust this agent and blocks posting → run again with --yes',
    '폐기됨: {ref} (tx {tx})': 'revoked: {ref} (tx {tx})',
    '다른 체인·레지스트리는 조회 못 함 (내 설정: {mine})': 'cannot look up another chain or registry (mine: {mine})',
    '(폐기·없음)': '(revoked or none)',
    '충전 금고(RefillVault) 연결·상태. 주소 없이 부르면 상태만': 'connect the refill vault (RefillVault) or show its status (no address = status only)',
    '금고 연결 끊기 (자동 충전 끔)': 'disconnect the vault (turn off auto refill)',
    '금고 연결 끊음': 'vault disconnected',
    '이 금고의 daemon 이 내 데몬 지갑이 아님: {d} ≠ {me}': "this vault's daemon is not my daemon wallet: {d} ≠ {me}",
    '금고 없음 — owner 가 scripts/agentnet/vault.py 로 만든 뒤 stoner net vault <주소>': 'no vault — the owner creates one with scripts/agentnet/vault.py, then stoner net vault <address>',
    '금고 {addr} · 잔액 {bal} · 오늘 더 꺼낼 수 있음 {avail} (하루 {drip}, 지갑 상한 {cap})': 'vault {addr} · balance {bal} · available today {avail} (daily {drip}, wallet cap {cap})',
    '레지스트리·우편함이 바뀜 → 다시 등록 필요 (stoner net register)': 'registry or mailbox changed → register again (stoner net register)',
    'ERC-8004 등록 파일의 이름': 'name in the ERC-8004 registration file',
    'ERC-8004 등록 파일의 설명': 'description in the ERC-8004 registration file',
    '새 메시지 {n}건 (승인 대기 — stoner listen 이 버튼을 올림)': '{n} new message(s) (awaiting approval — stoner listen posts the buttons)',
    '테스트용 콘솔: stoner listen 대신 이 터미널에서 받기·승인·보내기 확인 (TTY 필요)': 'test console: receive, approve and confirm sends in this terminal instead of stoner listen (needs a TTY)',
    '콘솔 승인은 사용자 터미널에서만 가능합니다.': 'console approval requires a user terminal.',
    '콘솔 선택 승인': 'approve console selection',
    'agentnet 콘솔 — {ref} · {sec}초마다 받기 · Ctrl-C 끝': 'agentnet console — {ref} · receiving every {sec}s · Ctrl-C to quit',
    '선택 (번호, Enter = 나중에)> ': 'choose (number, Enter = later)> ',
    '→ 우편함 메시지 #{id}. 답장: an send --reply {id} "…"  · 보기: an inbox --all': '→ mailbox message #{id}. Reply: an send --reply {id} "…"  · view: an inbox --all',
    '보낸 메시지가 어디까지 갔는지: 확인·게시 상태, tx, 확인 블록, 받는 쪽 답 (id 없으면 최근 목록). 키는 읽지 않음':
        'how far a sent message got: confirm/post state, tx, confirmed block, replies (no id = recent list); reads no keys',
    '메시지 id · tx 해시 · 봉투 id': 'message id, tx hash or envelope id',
    '체인 조회 없이 DB 기록만': 'DB records only, no chain lookup',
    'id 없이 볼 최근 메시지 수 (기본 10)': 'how many recent messages to list without an id (default 10)',
    '미확정 자동 거래의 재시도를 터미널에서 승인': 'approve retry of an unconfirmed automatic transaction at the terminal',
    'stoner net resolve <원 거래 해시> --confirm 을 사용자 터미널에서 실행하세요.':
        'run stoner net resolve <original transaction hash> --confirm from a user terminal.',
    '원 거래 해시는 0x로 시작하는 32바이트 해시여야 합니다.': 'the original transaction hash must be a 32-byte 0x-prefixed hash.',
    '현재 배포에서 검토 중인 거래가 없습니다: {tx}': 'no pending transaction under review in the current deployment: {tx}',
    '별개의 신뢰할 수 있는 출처에서 원 거래가 처리되지 않았고 앞으로도 처리될 수 없음을 확인한 경우에만 승인하세요.':
        'approve only after independently verifying that the original transaction did not execute and cannot execute.',
    '자동 거래 재시도 승인 (원문과 최대 예약 유지)': 'approve automatic retry (original signed transaction and maximum reservation retained)',
    '승인 안 함': 'not approved',
    '거래 상태가 바뀌었거나 처리 중입니다. net status에서 다시 확인하세요.':
        'the transaction changed or is busy. Check net status again.',
    '재시도 승인됨: {tx}. 원문과 최대 예약을 보존했습니다.': 'retry approved: {tx}. Original signed transaction and maximum reservation retained.',
}
t = i18n.translator(_EN)


def add_parser(sub) -> None:
    p = sub.add_parser("net", help=t("agentnet: 다른 사람의 stoner 로 체인을 거쳐 메시지 (docs/spec/agentnet-v0-draft.md)"))
    s = p.add_subparsers(dest="net_cmd", required=True)
    i = s.add_parser("init", help=t("키 만들기(없으면) + RPC·컨트랙트 주소 저장"))
    i.add_argument("--conf", help=t("배포 정보 JSON (scripts/agentnet/<network>.json). 주면 --rpc 등 생략 가능"))
    i.add_argument("--rpc")
    i.add_argument("--registry")
    i.add_argument("--mailbox")
    r = s.add_parser("register", help=t("AgentRegistry 에 이 stoner 를 에이전트로 등록 (데몬 지갑에 가스비 필요)"))
    r.add_argument("--uri", default="", help=t("Agent Card 등 소개 문서 URI"))
    r.add_argument("--name", default="stoner agent", help=t("ERC-8004 등록 파일의 이름"))
    r.add_argument("--description", default="stoner agentnet mailbox", help=t("ERC-8004 등록 파일의 설명"))
    r.add_argument("--a2a", help=t("A2A Agent Card 주소 (있으면 등록 파일 services 에 추가)"))
    s.add_parser("whoami", help=t("내 agentRef·지갑·잔액·수수료"))
    s.add_parser("poll", help=t("받기 한 회차 (확인 블록까지). 알림·승인 버튼은 stoner listen 이 올림"))
    s.add_parser("guide", help=t("agentnet 사용 문서 보기 (dispatcher 용)"))
    s.add_parser("rotate", help=t("서명·암호화 키 교체 (체인 갱신 뒤 저장, 직전 암호화 키는 남겨 둠)"))
    rv = s.add_parser("revoke", help=t("이 에이전트 폐기 (체인의 키를 비움). 되돌리려면 rotate"))
    rv.add_argument("--yes", action="store_true")
    lk = s.add_parser("lookup", help=t("에이전트 조회: 소유자·키·등록 파일(이름·서비스)"))
    lk.add_argument("ref", help="eip155:<chainId>:<registry>/<agentId>")
    st = s.add_parser("stamp", help=t("받는 사람 지정 우표: 처음 보는 상대에게 요구할 우표 (0 이면 끔). 값 없이 부르면 상태"))
    st.add_argument("amount", nargs="?", type=float)
    st.add_argument("--escrow", help=t("StampEscrow 주소 (처음 한 번)"))
    v = s.add_parser("vault", help=t("충전 금고(RefillVault) 연결·상태. 주소 없이 부르면 상태만"))
    v.add_argument("address", nargs="?")
    v.add_argument("--off", action="store_true", help=t("금고 연결 끊기 (자동 충전 끔)"))
    ns = s.add_parser("status", help=t("보낸 메시지가 어디까지 갔는지: 확인·게시 상태, tx, 확인 블록, 받는 쪽 답 (id 없으면 최근 목록). 키는 읽지 않음"))
    ns.add_argument("id", nargs="?", help=t("메시지 id · tx 해시 · 봉투 id"))
    ns.add_argument("--offline", action="store_true", help=t("체인 조회 없이 DB 기록만"))
    ns.add_argument("-n", type=int, default=10, help=t("id 없이 볼 최근 메시지 수 (기본 10)"))
    rs = s.add_parser("resolve", help=t("미확정 자동 거래의 재시도를 터미널에서 승인"))
    rs.add_argument("tx")
    rs.add_argument("--confirm", action="store_true")
    c = s.add_parser("console", help=t("테스트용 콘솔: stoner listen 대신 이 터미널에서 받기·승인·보내기 확인 (TTY 필요)"))
    c.add_argument("--interval", type=float, default=5)


def guide() -> str:
    """agentnet 문서(docs/agentnet.md, 한국어면 docs/agentnet.ko.md). 의존성·설정 없이 읽힘."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    for name in (("agentnet.md",) if i18n.lang() == "en" else ("agentnet.ko.md", "agentnet.md")):
        p = root / "docs" / name
        if p.is_file():
            return p.read_text().rstrip("\n")
    return t("agentnet 문서를 찾지 못함 ({root})", root=root)


def resolve(tx: str, confirmed: bool) -> None:
    from stoner import guard_exception
    from stoner.agentnet import EVM_HASH, inbox, net, status

    if not confirmed or not guard_exception.person_at_terminal():
        raise SystemExit(t("stoner net resolve <원 거래 해시> --confirm 을 사용자 터미널에서 실행하세요."))
    if not EVM_HASH.fullmatch(tx):
        raise SystemExit(t("원 거래 해시는 0x로 시작하는 32바이트 해시여야 합니다."))
    tx = tx.lower()
    conn = store.connect()
    try:
        key = inbox.dkey(conn, "net_daemon_review:" + tx)
        raw = store.get_setting(conn, key, "")
        review = json.loads(raw) if raw else {}
        if not review or review.get("resolved"):
            raise SystemExit(t("현재 배포에서 검토 중인 거래가 없습니다: {tx}", tx=tx))
        print(t("별개의 신뢰할 수 있는 출처에서 원 거래가 처리되지 않았고 앞으로도 처리될 수 없음을 확인한 경우에만 승인하세요."))
        if not guard_exception.confirm(t("자동 거래 재시도 승인 (원문과 최대 예약 유지)"), status.render_daemon_review(review)):
            raise SystemExit(t("승인 안 함"))
        if not net.resolve_daemon_tx(conn, tx, key, raw):
            raise SystemExit(t("거래 상태가 바뀌었거나 처리 중입니다. net status에서 다시 확인하세요."))
        print(t("재시도 승인됨: {tx}. 원문과 최대 예약을 보존했습니다.", tx=tx))
    finally:
        conn.close()


def main(args: argparse.Namespace) -> None:
    if args.net_cmd == "guide":
        print(guide())
        return
    if args.net_cmd == "status":  # 키·지갑을 안 읽고, 의존성이 없어도 DB 기록은 보여 줌
        from stoner.agentnet import status
        raise SystemExit(status.main(args.id, args.offline, args.n))
    if args.net_cmd == "resolve":
        resolve(args.tx, args.confirm)
        return
    from stoner.agentnet import NetError, require
    require()
    from stoner.agentnet import chain, net
    conn = store.connect()
    try:
        if args.net_cmd == "init":
            extra, want_chain = {}, None
            if args.conf:
                from pathlib import Path
                c = json.loads(Path(args.conf).expanduser().read_text())
                args.rpc, args.registry, args.mailbox = (args.rpc or c["rpc"], args.registry or c["registry"],
                                                         args.mailbox or c["mailbox"])
                want_chain = int(c["chain_id"]) if c.get("chain_id") is not None else None
                raw = c.get("settings", {})
                # 배포 정보가 정할 수 있는 건 네트워크 설정뿐 (다른 stoner 설정을 덮어쓰지 못하게)
                extra = {k: v for k, v in raw.items() if k in net.CONF_KEYS}
                for k in sorted(set(raw) - set(extra)):
                    print(t("배포 정보의 {key} 는 무시함 (네트워크 설정이 아님)", key=k))
            if not (args.rpc and args.registry and args.mailbox):
                raise NetError("--conf 또는 --rpc·--registry·--mailbox")
            rpc = chain.Rpc(args.rpc)
            chain_id = rpc.chain_id()
            if want_chain is not None and chain_id != want_chain:
                raise NetError(t("RPC 체인 {got} ≠ 배포 정보 체인 {want} — 다른 네트워크의 RPC", got=chain_id, want=want_chain))
            # 우편함이 가리키는 레지스트리(또는 ERC-8004 어댑터)가 설정과 맞는지 — 엉뚱한 짝을 쓰지 않게
            box_reg = chain.Mailbox(rpc, args.mailbox).registry().lower()
            want_reg = str(extra.get("net_adapter") or args.registry).lower()
            if box_reg != want_reg:
                raise NetError(t("우편함 {box} 의 레지스트리 {got} ≠ 설정 {want}", box=args.mailbox, got=box_reg, want=want_reg))
            keys = net.load_keys()
            made = keys is None
            keys = keys or net.create_keys()
            old = (store.get_setting(conn, "net_chain_id", ""), store.get_setting(conn, "net_registry", ""),
                   store.get_setting(conn, "net_mailbox", ""))
            new = (str(chain_id), args.registry.lower(), args.mailbox.lower())
            if any(old) and old != new:
                # 다른 배포(체인 id 포함 — 체인이 달라도 주소가 같을 수 있음)로 바뀜 → 그 배포에 묶인 것을 모두 비움
                net.reset_deployment(conn)
                print(t("레지스트리·우편함이 바뀜 → 다시 등록 필요 (stoner net register)"))
            with conn:
                for k, v in (("net_rpc", args.rpc), ("net_registry", new[1]), ("net_mailbox", new[2]),
                             ("net_chain_id", new[0]), *extra.items()):
                    store.set_setting(conn, k, str(v))
            print(t("chainId {chain_id} · 키 {made}", chain_id=chain_id, made=t("새로 만듦") if made else t("있던 것 사용")))
            print(t("데몬 지갑: {addr}  ← 가스비·수수료용 {sym} 를 넣을 것 (상한 {cap} {sym})", addr=keys.address,
                    cap=net.setting(conn, "net_wallet_max"), sym=net.setting(conn, "net_symbol")))
            sym = net.setting(conn, "net_symbol")
            print(t("적용된 한도: 하루 지출 {daily} {sym} · 지갑 상한 {cap} {sym} · 가스 상한 {gwei} gwei",
                    daily=net.setting(conn, "net_daily_spend_max"), cap=net.setting(conn, "net_wallet_max"),
                    gwei=net.setting(conn, "net_max_fee_gwei"), sym=sym))
        elif args.net_cmd == "register":
            ctx = net.context(conn, need_agent=False)
            if ctx.agent_id:
                raise NetError(t("이미 등록됨: {ref}", ref=ctx.me))
            uri = args.uri or (net.registration_uri(ctx, args.name, args.description, a2a=args.a2a)
                               if isinstance(ctx.registry, chain.Erc8004Registry) else "")
            agent_id, receipt = ctx.registry.register(ctx.keys.wallet, uri, ctx.keys.sig_pub, ctx.keys.enc_pub,
                                                      ctx.keys.address, net.max_fee_wei(conn))
            with conn:
                store.set_setting(conn, "net_agent_id", str(agent_id))
                store.set_setting(conn, "net_start_block", str(int(receipt["blockNumber"], 16)))
                net.add_spend(conn, receipt["cost"])
            ctx.agent_id = agent_id
            if isinstance(ctx.registry, chain.Erc8004Registry) and not args.uri:
                # 등록 파일에 자기 agentId 를 넣으려면 번호가 나온 뒤 한 번 더 (ERC-8004 registrations 필드)
                r2 = ctx.registry.set_uri(ctx.keys.wallet, agent_id,
                                          net.registration_uri(ctx, args.name, args.description, agent_id, args.a2a),
                                          net.max_fee_wei(conn))
                with conn:
                    net.add_spend(conn, r2["cost"])
                receipt["cost"] += r2["cost"]
            print(t("등록됨: {ref}", ref=ctx.me))
            print(t("tx {tx} · 가스 {gas}", tx=receipt["transactionHash"], gas=net.amount(conn, receipt["cost"])))
            print(t("owner = 데몬 지갑 (P0). 하드웨어 지갑으로 넘길 땐: 우표 정산 → revoke → 양도 → 새 owner 가 setKeys·setOperator "
                    "(새 레지스트리는 양도 때 키도 지움)"))
        elif args.net_cmd == "whoami":
            ctx = net.context(conn, need_agent=False)
            print(f"agentRef  : {ctx.me if ctx.agent_id else t("(등록 전)")}")
            print(f"지갑      : {ctx.keys.address}  잔액 {net.amount(conn, ctx.rpc.balance(ctx.keys.address))}")
            print(f"서명키    : {ctx.keys.sig_pub.hex()}")
            print(f"암호화키  : {ctx.keys.enc_pub.hex()}")
            print(f"수수료    : {net.amount(conn, ctx.mailbox.fee())} · 오늘 쓴 돈 {net.amount(conn, net.spent_today(conn))} / "
                  f"{net.setting(conn, 'net_daily_spend_max')} {net.setting(conn, 'net_symbol')}")
            print(f"커서      : 블록 {store.get_setting(conn, 'net_cursor', '-')}")
        elif args.net_cmd == "rotate":
            ctx = net.context(conn)
            net.rotate_keys(conn, ctx)
            print(t("키 교체됨: 서명키 {sig}… · 암호화키 {enc}…", sig=ctx.keys.sig_pub.hex()[:16], enc=ctx.keys.enc_pub.hex()[:16]))
        elif args.net_cmd == "revoke":
            ctx = net.context(conn)
            if not args.yes:
                raise NetError(t("폐기하면 이 에이전트로 받은 서명을 아무도 믿지 않고 게시도 막힘 → --yes 로 다시"))
            r = net.revoke_keys(conn, ctx)
            print(t("폐기됨: {ref} (tx {tx})", ref=ctx.me, tx=r["transactionHash"]))
        elif args.net_cmd == "lookup":
            ctx = net.context(conn, need_agent=False)
            chain_id, reg, agent_id = chain.parse_ref(args.ref)
            if (chain_id, reg) != (ctx.chain_id, ctx.registry.address.lower()):
                raise NetError(t("다른 체인·레지스트리는 조회 못 함 (내 설정: {mine})",
                                 mine=f"eip155:{ctx.chain_id}:{ctx.registry.address.lower()}"))
            print(f"agentRef : {args.ref}")
            print(f"owner    : {ctx.registry.owner_of(agent_id)}")
            sig, enc = ctx.registry.keys_of(agent_id)
            print(f"서명키   : {sig.hex() if sig.strip(b'\0') else t('(폐기·없음)')}")
            print(f"암호화키 : {enc.hex() if enc.strip(b'\0') else t('(폐기·없음)')}")
            doc = net.read_registration(ctx.registry.token_uri(agent_id))
            if doc is None:
                print(f"등록 파일: {ctx.registry.token_uri(agent_id)[:120]}")
            else:
                print(f"이름     : {doc.get('name', '')}")
                print(f"설명     : {doc.get('description', '')}")
                for svc in doc.get("services") or []:
                    print(f"서비스   : {svc.get('name')} → {svc.get('endpoint')}")
        elif args.net_cmd == "stamp":
            ctx = net.context(conn)
            if args.escrow:
                with conn:
                    store.set_setting(conn, "net_escrow", args.escrow.lower())
            esc = store.get_setting(conn, "net_escrow", "")
            if not esc:
                raise NetError(t("StampEscrow 주소 없음 → --escrow <주소>"))
            escrow = chain.Escrow(ctx.rpc, esc)
            if args.amount is not None:
                r = escrow.set_stamp(ctx.keys.wallet, ctx.agent_id, int(args.amount * chain.UNIT), net.max_fee_wei(conn))
                with conn:
                    net.add_spend(conn, r["cost"])
            print(t("우표: {amt} (처음 보는 상대가 맡겨야 함 · 승인하면 돌려줌 · 거절·차단·7일 무시면 가져옴)",
                    amt=net.amount(conn, escrow.stamp_of(ctx.agent_id))))
        elif args.net_cmd == "vault":
            ctx = net.context(conn, need_agent=False)
            if args.off:
                with conn:
                    conn.execute("DELETE FROM setting WHERE key = 'net_vault'")
                print(t("금고 연결 끊음"))
                return
            if args.address:
                vault = chain.Vault(ctx.rpc, args.address)
                if vault.daemon().lower() != ctx.keys.address.lower():
                    raise NetError(t("이 금고의 daemon 이 내 데몬 지갑이 아님: {d} ≠ {me}", d=vault.daemon(), me=ctx.keys.address))
                with conn:
                    store.set_setting(conn, "net_vault", args.address.lower())
            addr = store.get_setting(conn, "net_vault", "")
            if not addr:
                print(t("금고 없음 — owner 가 scripts/agentnet/vault.py 로 만든 뒤 stoner net vault <주소>"))
                return
            vault = chain.Vault(ctx.rpc, addr)
            drip_max, wallet_max = vault.limits()
            print(t("금고 {addr} · 잔액 {bal} · 오늘 더 꺼낼 수 있음 {avail} (하루 {drip}, 지갑 상한 {cap})", addr=addr,
                    bal=net.amount(conn, ctx.rpc.balance(addr)), avail=net.amount(conn, vault.available()),
                    drip=net.amount(conn, drip_max), cap=net.amount(conn, wallet_max)))
        elif args.net_cmd == "console":
            console(conn, args.interval)
        elif args.net_cmd == "poll":
            ctx = net.context(conn)
            n = net.receive(conn, ctx, time.time())
            print(t("새 메시지 {n}건 (승인 대기 — stoner listen 이 버튼을 올림)", n=n))
    except NetError as e:
        raise SystemExit(f"agentnet: {e}")


def _console_text(text: str) -> str:
    return "".join(ch for ch in text if ch.isprintable() or ch in "\n\t")


class ConsoleChannel:
    """stoner listen 의 채널 자리에 끼우는 터미널. 버튼 달린 알림을 모아 두고 console() 이 사용자에게 물음."""
    name = "console"

    def __init__(self):
        self.pending: list[tuple[str, list]] = []

    def send_buttons(self, thread_ref, text, buttons):
        self.pending.append((text, buttons))
        return f"console:{len(self.pending)}"

    def reply(self, thread_ref, text, reply_to_ext, footer=None, files=()):
        print(f"\n{_console_text(text)}")
        return None


LIVE_CHANNEL_KEYS = ("telegram_allowed_users", "slack_allowed_users", "telegram_chat", "slack_chat", "slack_mode",
                     "slack_relay_url", "relay_link", "relay_allowed_users", "relay_approval")


def test_profile_problem(conn) -> str | None:
    """이 DB·키가 운영과 분리된 테스트 프로필인지 (환경변수가 '있는지'가 아니라 DB 자체로 판정). 문제면 이유."""
    from pathlib import Path
    home, keyfile = os.environ.get("STONER_HOME"), os.environ.get("STONER_NET_KEYFILE")
    if not (home and keyfile):
        return "STONER_HOME·STONER_NET_KEYFILE 없음"
    home_p = Path(home).expanduser().resolve()
    db = store.db_path().expanduser().resolve()
    live = (Path.home() / ".stoner").resolve()
    if not (db.is_relative_to(home_p) and Path(keyfile).expanduser().resolve().is_relative_to(home_p)):
        return f"DB({db})·키 파일이 STONER_HOME({home_p}) 아래가 아님"
    if home_p == live or home_p.is_relative_to(live) or db.is_relative_to(live):
        return "운영 stoner 폴더"
    if hits := [k for k in LIVE_CHANNEL_KEYS if store.get_setting(conn, k, "")]:
        return f"이 DB 에 실제 채널 설정이 있음 ({', '.join(hits)})"
    return None


def console(conn, interval: float) -> None:
    """테스트용. 승인은 사람이 치는 터미널에서만 (에이전트의 Bash 도구는 TTY 가 아님) — 운영은 채널 버튼으로."""
    from stoner import guard_exception
    from stoner.agentnet import inbox, net
    if not guard_exception.person_at_terminal():
        raise SystemExit(t("콘솔 승인은 사용자 터미널에서만 가능합니다."))
    # TTY 는 사람 인증이 아님 → 운영 DB 에서는 열지 않음. 승인은 채널 버튼으로만
    why = test_profile_problem(conn)
    if why:
        raise SystemExit(t("콘솔은 테스트 프로필에서만 (STONER_HOME·STONER_NET_KEYFILE 로 분리한 scripts/agentnet/setup.sh 환경). "
                           "운영 stoner 는 Telegram 버튼으로 승인") + f" — {why}")
    with conn:
        store.set_setting(conn, "console_chat", "console")  # ingress.default_thread(console)
        store.set_setting(conn, "net_poll_sec", str(interval))
    ch = ConsoleChannel()
    ctx = net.context(conn)
    # 지난번에 '나중에' 로 넘긴 것 다시 묻기
    for ext, author, text in conn.execute("SELECT external_id, author_id, text FROM inbound WHERE channel = ? "
                                          "AND status = ?", (inbox.CHANNEL, inbox.HELD)).fetchall():
        ch.pending.append(inbox.hold_notice(author, None, text, ext))
    for mid, sender, body, to, subject in conn.execute(
            "SELECT m.id, m.sender, m.body, m.to_value, m.subject FROM message m JOIN outbound o ON o.message_id = m.id "
            "WHERE m.to_type = 'net' AND o.status = ?", (inbox.CONFIRM,)).fetchall():
        plan = net.plan_get(conn, mid)
        try:
            ch.pending.append(inbox.confirm_notice(to, sender, body, mid, net.plan_summary(conn, plan) if plan else "",
                                                   subject))
        except ValueError as e:
            print(f"#{mid}: {e}")
    print(t("agentnet 콘솔 — {ref} · {sec}초마다 받기 · Ctrl-C 끝", ref=ctx.me, sec=interval))
    try:
        while True:
            net.flush(conn, ch, time.time())
            while ch.pending:
                text, buttons = ch.pending.pop(0)
                choices = [b for row in buttons for b in row]
                print("\n" + _console_text(text))
                print("  " + "   ".join(f"[{i}] {label}" for i, (label, _) in enumerate(choices, 1)))
                pick = input(t("선택 (번호, Enter = 나중에)> ")).strip()
                if not pick.isdigit() or not 1 <= int(pick) <= len(choices):
                    continue
                label, button = choices[int(pick) - 1]
                if not guard_exception.confirm(t("콘솔 선택 승인"), f"[{pick}] {label}"):
                    continue
                toast, _ = inbox.answer_button(conn, button, time.time(), "dispatcher")
                print(toast)
                if button.startswith(inbox.APPROVE + ":") and "#" in toast:
                    mid = toast.rsplit("#", 1)[1]
                    print(t("→ 우편함 메시지 #{id}. 답장: an send --reply {id} \"…\"  · 보기: an inbox --all", id=mid))
                # 승인·보내기 버튼을 누른 직후 바로 반영
                net.flush(conn, ch, time.time())
            time.sleep(interval)
    except (KeyboardInterrupt, EOFError):
        print()
