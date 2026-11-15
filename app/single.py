"""같은 프로그램이 두 번 뜨지 않게 하는 잠금 (Windows 이름 있는 뮤텍스)."""
from __future__ import annotations

import ctypes

_ALREADY_EXISTS = 183
_held = []  # 프로세스가 끝날 때까지 잠금을 쥐고 있는다


def acquire(name: str) -> bool:
    """잠금을 얻으면 True. 이미 다른 프로세스가 쥐고 있으면 False."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, f"Global\\{name}")
    if not handle or ctypes.get_last_error() == _ALREADY_EXISTS:
        return False
    _held.append(handle)
    return True
