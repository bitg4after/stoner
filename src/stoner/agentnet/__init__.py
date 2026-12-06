"""agentnet: 다른 사용자의 stoner 우편함으로 체인(Bifrost·EVM L2)을 거쳐 메시지 보내기 (docs/spec/agentnet-v0-draft.md).

무거운 의존성(eth-account·cryptography)은 `pip install 'stoner[agentnet]'` 로만 들어옴. 이 패키지의 `inbox` 는 표준 라이브러리만
써서 listen·버튼 처리 경로가 의존성 없이 import 됨. `seal`·`chain` 은 쓸 때만 import.
"""


import re

EVM_HASH = re.compile(r"0x[0-9a-fA-F]{64}")


class NetError(Exception):
    """체인·RPC·봉투 처리 실패."""


def require() -> None:
    try:
        import cryptography  # noqa: F401
        import eth_account  # noqa: F401
    except ImportError:
        raise SystemExit("agentnet 의존성 없음 → uv pip install 'stoner[agentnet]' (eth-account, cryptography)")


def available() -> bool:
    try:
        require()
    except SystemExit:
        return False
    return True
