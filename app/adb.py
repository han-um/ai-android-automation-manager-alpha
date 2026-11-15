"""무선 ADB 연결 관리. 기기를 고유번호(serial)로 찾아 지금의 주소(ip:port)를 알아낸다.

무선 디버깅의 포트는 재부팅하면 바뀌므로 주소를 설정에 적어 두지 않는다. 찾는 순서:
  1. 이미 연결된 기기 중 고유번호가 같은 것
  2. 같은 Wi-Fi에서 자동 발견(mDNS)된 주소
  3. 마지막으로 연결됐던 주소 (폰이 잠들면 자동 발견이 끊기지만 포트는 그대로다)
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

_ADDR = re.compile(r"(\d+\.\d+\.\d+\.\d+:\d+)")


def _adb(*args: str, timeout: float = 15) -> str:
    exe = shutil.which("adb")
    if not exe:
        return ""
    try:
        p = subprocess.run(
            [exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except (subprocess.TimeoutExpired, OSError):
        return ""
    return (p.stdout or "") + (p.stderr or "")


def available() -> bool:
    return shutil.which("adb") is not None


def _online() -> list[str]:
    """`adb devices`에서 상태가 device인 항목들의 이름."""
    out = []
    for line in _adb("devices").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            out.append(parts[0])
    return out


def _serial_of(name: str) -> str:
    return _adb("-s", name, "shell", "getprop", "ro.serialno", timeout=8).strip()


def _discovered(serial: str) -> list[str]:
    """자동 발견 목록에서 이 고유번호의 연결용 주소."""
    found = []
    for line in _adb("mdns", "services").splitlines():
        if f"adb-{serial}-" in line and "_adb-tls-connect" in line:
            m = _ADDR.search(line)
            if m:
                found.append(m.group(1))
    return found


class Adb:
    def __init__(self, state_file: Path):
        self._state_file = Path(state_file)  # 기기별 마지막 주소
        self._last: dict[str, str] = {}
        if self._state_file.exists():
            try:
                self._last = json.loads(self._state_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self._last = {}

    def _remember(self, serial: str, address: str) -> None:
        """마지막 주소는 ip:port로만 적어 둔다. 자동 발견 이름은 발견이 끊기면 쓸 수 없기 때문이다."""
        if not _ADDR.fullmatch(address):
            address = next(iter(_discovered(serial)), "")
        if address and self._last.get(serial) != address:
            self._last[serial] = address
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(json.dumps(self._last, indent=2), encoding="utf-8")

    def _try(self, serial: str, address: str) -> bool:
        _adb("connect", address, timeout=10)
        return address in _online() and _serial_of(address) == serial

    def find(self, serial: str) -> str | None:
        """연결된 주소를 돌려준다. 못 찾으면 None. (수 초 걸릴 수 있어 별도 스레드에서 부른다)"""
        # ip:port로 연결된 것을 먼저 본다 (같은 기기가 자동 발견 이름으로도 함께 나온다).
        for name in sorted(_online(), key=lambda n: not _ADDR.fullmatch(n)):
            if _serial_of(name) == serial:
                self._remember(serial, name)
                return name
        candidates = _discovered(serial)
        last = self._last.get(serial, "")
        if _ADDR.fullmatch(last):
            candidates.append(last)
        for address in dict.fromkeys(candidates):
            if self._try(serial, address):
                self._remember(serial, address)
                return address
        return None

    def pair(self, pair_address: str, code: str) -> tuple[bool, str]:
        out = _adb("pair", pair_address, code, timeout=20).strip()
        return "Successfully paired" in out, out

    def connect(self, address: str) -> str | None:
        """주소로 연결하고 그 기기의 고유번호를 돌려준다."""
        _adb("connect", address, timeout=10)
        if address not in _online():
            return None
        serial = _serial_of(address)
        if serial:
            self._remember(serial, address)
        return serial or None
