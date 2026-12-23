"""승인된 스크립트와 listen 사이의 전달 프로세스 (userrun 이 `python -I -S -c <이 파일의 내용>` 으로 띄움).

listen 이 다시 떠도 스크립트가 죽지 않게 listen 과 따로 삶: 스크립트의 출력 파이프를 읽는 쪽을 이 프로세스가 쥠.
- 내용: listen 에게서 끝까지 받은 뒤에만 스크립트에 넘김. 덜 받았으면(listen 이 도중에 죽음) 아무것도 넘기지 않고 끝남 →
  잘린 명령이 실행되지 않음. 다 받으면 "+" 한 바이트로 알리고, listen 은 그걸 본 뒤에 스크립트를 띄움
- 출력: 기록 파일에 쓰고 listen 에도 보냄. listen 이 없어도, 디스크가 차도 계속 읽음 (스크립트가 막히거나 죽지 않게)
모두 이름 없는 파이프라 같은 사용자의 다른 프로세스가 내용이나 출력에 끼어들 수 없음. 표준 라이브러리만, stoner 를 import 하지 않음."""
import os
import sys
import threading


def _write(fd: int, data: bytes) -> bool:
    view = memoryview(data)
    try:
        while view:
            view = view[os.write(fd, view):]
        return True
    except OSError:
        return False


def main(size: int, script: int, output: int, log: int) -> int:
    data = sys.stdin.buffer.read()
    if len(data) != size or not _write(1, b"+"):
        return 1

    def feed() -> None:
        _write(script, data)  # 스크립트가 다 읽기 전에 끝나면 실패함 (정상)
        os.close(script)
    feeding = threading.Thread(target=feed)
    feeding.start()
    listening = True
    while chunk := os.read(output, 65536):
        _write(log, chunk)
        listening = listening and _write(1, chunk)
    os.close(1)
    feeding.join()  # 스크립트가 출력을 먼저 닫아도 (exec >/dev/null 2>&1) 내용은 끝까지 넘김
    return 0


if __name__ == "__main__":
    os._exit(main(*map(int, sys.argv[1:])))  # 닫은 표준 출력을 다시 비우려다 오류가 나지 않게
