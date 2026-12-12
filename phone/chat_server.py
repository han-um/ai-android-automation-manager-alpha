"""대화용 폰 조작 도구 서버(MCP, stdio). 대화 폴더의 .mcp.json이 이 서버를 띄운다.

실행 건용 서버(mcp_server)와 다른 점:
- 기기를 도구 인자(device)로 고른다. 기기 목록은 devices.toml을 그대로 쓴다.
- 조작 전에 기기 잠금을 얻는다. 러너의 실행 건이 쓰는 중인 기기는 조작하지 않고 그 사실을 돌려준다.
- 사람에게 묻기, 결과 보고 도구가 없다. 사람이 대화에 직접 있기 때문이다.

환경 변수:
  PHONE_DATA_DIR  러너의 데이터 폴더 (기기 잠금, 기기의 마지막 주소, 스텝 로그)
"""
from __future__ import annotations

import atexit
import functools
import os
from datetime import datetime
from pathlib import Path
from typing import Callable

import anyio
from mcp.server.mcpserver import Image, MCPServer

from . import lock, rules
from .adb import Adb
from .device import Device, DeviceError
from .devices import DEVICES_FILE, FAKE, ConfigError, load_devices
from .mcp_server import DESC, open_device
from .phone_tools import PhoneTools
from .steplog import StepLog

DEVICE_ARG = "device: 조작할 기기 이름(list_devices로 확인한다). "
INSTRUCTIONS = (
    "안드로이드 폰을 조작하는 도구다. 먼저 list_devices로 기기 이름을 확인하고, 모든 도구에 device로 그 이름을 준다.\n"
    "기기가 예약 작업이나 다른 대화에서 쓰이는 중이라는 응답을 받으면 조작은 되지 않은 것이다. "
    "다시 시도하지 말고 사용자에게 그대로 알린다.\n\n"
)


class Session:
    """대화 세션 하나가 쓰는 기기들. 기기마다 도구 묶음을 하나씩 두고, 호출할 때마다 잠금을 확인한다."""

    def __init__(self, data_dir: Path, devices_file: Path = DEVICES_FILE,
                 opener: Callable[[str], Device] = open_device, finder: Callable[[str], str | None] | None = None):
        self.data_dir = Path(data_dir)
        self.devices_file = devices_file
        self.opener = opener
        self.finder = finder or Adb(self.data_dir / "adb.json").find  # 고유번호 -> 지금의 주소
        self.stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self._tools: dict[str, tuple[str, PhoneTools]] = {}  # 기기 이름 -> (연결 주소, 도구)

    def _spec(self, name: str, value: str) -> str | None:
        return f"fake:{name}" if value == FAKE else self.finder(value)

    def _busy(self, name: str, other: lock.Holder) -> str:
        who = f"예약 작업({other.label})" if other.owner == lock.RUNNER else "다른 대화"
        return f"기기 `{name}`은 지금 {who}이 쓰는 중이라 조작하지 않았습니다. 끝난 뒤에 다시 시도해야 합니다."

    def list_devices(self) -> str:
        try:
            devices = load_devices(self.devices_file)
        except ConfigError as e:
            return f"오류: {e}"
        if not devices:
            return "등록된 기기가 없습니다."
        lines = []
        for name, value in devices.items():
            other = lock.holder(self.data_dir, name)
            if other is not None and other.pid != os.getpid():
                state = "예약 작업이 쓰는 중: " + other.label if other.owner == lock.RUNNER else "다른 대화가 쓰는 중"
            elif self._spec(name, value) is None:
                state = "연결 안 됨"
            else:
                state = "쓸 수 있음"
            lines.append(f"{name}: {state}")
        return "\n".join(lines)

    def _tools_for(self, name: str, value: str) -> PhoneTools:
        spec = self._spec(name, value)
        if spec is None:
            raise DeviceError("기기가 연결돼 있지 않습니다. 폰이 켜져 있고 무선 디버깅이 켜져 있는지 확인해야 합니다.")
        cached = self._tools.get(name)
        if cached is not None and cached[0] == spec:
            return cached[1]
        tools = PhoneTools(self.opener(spec), StepLog(self.data_dir / "runs" / f"chat-{self.stamp}-{name}"))
        self._tools[name] = (spec, tools)
        return tools

    def call(self, name: str, method: str, *args, hold: float = 0):
        """기기 잠금을 얻은 뒤 도구 하나를 부른다. 조작하지 못했으면 그 이유를 글로 돌려준다."""
        try:
            devices = load_devices(self.devices_file)
        except ConfigError as e:
            return f"오류: {e}"
        if name not in devices:
            return f"`{name}`이라는 기기는 없습니다. 등록된 기기: {', '.join(devices) or '(없음)'}"
        other = lock.acquire(self.data_dir, name, lock.CHAT, "대화", hold)
        if other is not None:
            return self._busy(name, other)
        try:
            tools = self._tools_for(name, devices[name])
            tools.device.wake()
        except DeviceError as e:
            lock.release(self.data_dir, name)
            return f"오류: {e}"
        try:
            return getattr(tools, method)(*args)
        finally:
            lock.acquire(self.data_dir, name, lock.CHAT, "대화")  # 쓰지 않은 시간을 호출이 끝난 때부터 센다

    def close(self) -> None:
        for name in list(self._tools):
            lock.release(self.data_dir, name)


def build(session: Session) -> MCPServer:
    server = MCPServer("phone", instructions=INSTRUCTIONS + rules.load())

    async def call(device: str, method: str, *args, hold: float = 0):
        # 기기 조작과 긴 대기가 서버의 다른 응답을 막지 않도록 별도 스레드에서 돌린다
        return await anyio.to_thread.run_sync(functools.partial(session.call, device, method, *args, hold=hold))

    @server.tool(description="등록된 기기 이름과 지금 쓸 수 있는지를 본다.")
    async def list_devices() -> str:
        return await anyio.to_thread.run_sync(session.list_devices)

    @server.tool(description=DEVICE_ARG + DESC["read_screen"])
    async def read_screen(device: str, reason: str) -> str:
        return await call(device, "read_screen", reason)

    @server.tool(description=DEVICE_ARG + DESC["screenshot"])
    async def screenshot(device: str, reason: str):
        result = await call(device, "screenshot", reason)
        if isinstance(result, str):  # 조작하지 못했다
            return result
        text, jpg = result
        return [text, Image(data=jpg, format="jpeg")] if jpg else text

    @server.tool(description=DEVICE_ARG + DESC["tap"])
    async def tap(device: str, reason: str, element: int | None = None, x: float | None = None,
                  y: float | None = None) -> str:
        return await call(device, "tap", reason, element, x, y)

    @server.tool(description=DEVICE_ARG + DESC["type_text"])
    async def type_text(device: str, reason: str, text: str, clear: bool = False) -> str:
        return await call(device, "type_text", reason, text, clear)

    @server.tool(description=DEVICE_ARG + DESC["swipe"])
    async def swipe(device: str, reason: str, x1: float, y1: float, x2: float, y2: float, seconds: float = 0.3) -> str:
        return await call(device, "swipe", reason, x1, y1, x2, y2, seconds)

    @server.tool(description=DEVICE_ARG + DESC["press_key"])
    async def press_key(device: str, reason: str, key: str) -> str:
        return await call(device, "press_key", reason, key)

    @server.tool(description=DEVICE_ARG + DESC["list_apps"])
    async def list_apps(device: str, reason: str) -> str:
        return await call(device, "list_apps", reason)

    @server.tool(description=DEVICE_ARG + DESC["launch_app"])
    async def launch_app(device: str, reason: str, package: str) -> str:
        return await call(device, "launch_app", reason, package)

    @server.tool(description=DEVICE_ARG + DESC["stop_app"])
    async def stop_app(device: str, reason: str, package: str) -> str:
        return await call(device, "stop_app", reason, package)

    @server.tool(description=DEVICE_ARG + DESC["wait"])
    async def wait(device: str, reason: str, seconds: float) -> str:
        return await call(device, "wait", reason, seconds, hold=max(0.0, float(seconds)))

    @server.tool(description=DEVICE_ARG + DESC["wait_for_change"])
    async def wait_for_change(device: str, reason: str, timeout_seconds: float = 30) -> str:
        return await call(device, "wait_for_change", reason, timeout_seconds, hold=max(0.0, float(timeout_seconds)))

    return server


def main() -> None:
    session = Session(Path(os.environ["PHONE_DATA_DIR"]))
    atexit.register(session.close)
    build(session).run("stdio")


if __name__ == "__main__":
    main()
