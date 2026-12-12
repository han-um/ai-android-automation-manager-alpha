"""기기 잠금: 기기 한 대를 한 번에 한쪽(러너의 실행 건 또는 대화)만 쓰게 한다.

러너와 대화용 도구 서버는 서로 다른 프로세스라서, 데이터 폴더의 파일로 "누가 쓰는 중"인지를 나눈다.
파일은 `locks/<기기 이름>.json` 하나이고, 만드는 데 성공한 쪽이 주인이다.

잠금은 다음 경우에 저절로 무효가 된다.
- 주인 프로세스가 죽었을 때
- 대화가 주인인데 정해진 시간 동안 폰을 쓰지 않았을 때 (러너의 실행 건은 시간으로 풀리지 않는다)
"""
from __future__ import annotations

import ctypes
import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path

RUNNER = "runner"
CHAT = "chat"
CHAT_IDLE_SECONDS = 300  # 대화가 이만큼 폰을 쓰지 않으면 잠금을 놓은 것으로 본다


@dataclass
class Holder:
    owner: str  # RUNNER 또는 CHAT
    label: str  # 사람이 읽을 설명 (작업 이름 등)
    pid: int
    until: float  # 대화의 잠금이 유효한 시각(epoch 초). 러너는 쓰지 않는다


def _alive(pid: int) -> bool:
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT: 아직 돌고 있다
    finally:
        kernel32.CloseHandle(handle)


def _file(data_dir: Path, device: str) -> Path:
    return Path(data_dir) / "locks" / f"{device}.json"


def _read(path: Path) -> Holder | None:
    try:
        return Holder(**json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def _valid(h: Holder, now: float) -> bool:
    if not _alive(h.pid):
        return False
    return h.owner != CHAT or now < h.until


def holder(data_dir: Path, device: str) -> Holder | None:
    """지금 이 기기를 쓰는 쪽. 아무도 없거나 잠금이 무효면 None."""
    h = _read(_file(data_dir, device))
    return h if h is not None and _valid(h, time.time()) else None


def acquire(data_dir: Path, device: str, owner: str, label: str, hold_seconds: float = 0) -> Holder | None:
    """잠금을 얻는다(이미 내 것이면 갱신한다). 얻었으면 None, 다른 쪽이 쓰는 중이면 그 주인을 돌려준다.

    hold_seconds: 대화가 긴 대기를 할 때, 그 시간만큼은 쓰지 않는 것으로 보지 않게 한다.
    """
    path = _file(data_dir, device)
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    mine = Holder(owner, label, os.getpid(), now + hold_seconds + CHAT_IDLE_SECONDS)
    text = json.dumps(asdict(mine), ensure_ascii=False)
    for _ in range(3):
        current = _read(path)
        if current is not None and current.pid == mine.pid:
            path.write_text(text, encoding="utf-8")
            return None
        if current is not None and _valid(current, now):
            return current
        if path.exists():  # 무효가 된 잠금(또는 읽을 수 없는 파일)을 치운다
            try:
                path.unlink()
            except OSError:
                pass
        try:
            with open(path, "x", encoding="utf-8") as f:  # 동시에 만들려고 해도 한쪽만 성공한다
                f.write(text)
            return None
        except FileExistsError:
            continue
    return _read(path) or Holder("?", "", 0, 0)


def release(data_dir: Path, device: str) -> None:
    """내 잠금이면 놓는다."""
    path = _file(data_dir, device)
    current = _read(path)
    if current is not None and current.pid == os.getpid():
        try:
            path.unlink()
        except OSError:
            pass
