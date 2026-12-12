"""실행 건 하나를 위한 폰 조작 도구 서버(MCP, stdio).

러너가 실행 건마다 Claude Code에 이 서버 하나만 붙여 준다. 대상 기기는 환경 변수로 고정되며
도구에는 기기를 고르는 인자가 없으므로, 에이전트가 다른 기기를 건드릴 방법이 없다.

환경 변수:
  PHONE_DEVICE          ADB 주소(예: 192.168.0.15:37123) 또는 가짜 기기는 "fake:이름"
  PHONE_RUN_DIR         스텝 로그와 결과를 쓸 폴더
  PHONE_APPROVAL_TEXTS  (선택) 누르기 전 승인이 필요한 문구의 JSON 배열
"""
from __future__ import annotations

import functools
import json
import os
from pathlib import Path

import anyio
from mcp.server.mcpserver import Image, MCPServer

from . import approval
from .device import KEYS, AdbDevice, Device, FakeDevice
from .phone_tools import PhoneTools
from .steplog import StepLog

REASON = "이 행동을 왜 하는지 한 문장으로."

# 도구 설명. 실행 건용 서버와 대화용 서버가 같은 글을 쓴다.
DESC = {
    "read_screen": "현재 화면의 요소 목록을 글로 읽는다. 각 줄의 [번호]는 tap의 element로, @x,y는 좌표로 쓸 수 있다. reason: " + REASON,
    "screenshot": "현재 화면을 이미지로 본다. read_screen으로 요소가 안 읽히거나 부족할 때 쓴다. reason: " + REASON,
    "tap": "화면을 탭한다. read_screen의 요소 번호(element)나 좌표(x, y) 중 하나를 준다. reason: " + REASON,
    "type_text": "지금 포커스된 입력칸에 글자를 넣는다. 먼저 입력칸을 탭해 포커스를 준다. clear=true면 기존 내용을 지우고 넣는다. reason: " + REASON,
    "swipe": "(x1,y1)에서 (x2,y2)로 민다. 목록을 아래로 내리려면 아래에서 위로 민다. seconds는 미는 데 걸리는 시간. reason: " + REASON,
    "press_key": f"키를 누른다. key는 {', '.join(KEYS)} 중 하나. reason: " + REASON,
    "list_apps": "설치된 앱의 패키지 이름 목록을 본다. reason: " + REASON,
    "launch_app": "패키지 이름으로 앱을 실행한다. reason: " + REASON,
    "stop_app": "패키지 이름으로 앱을 완전히 종료한다. reason: " + REASON,
    "wait": "정해진 시간(초, 최대 900)만큼 기다린다. 오래 걸리는 일은 짧게 여러 번 부르지 말고 한 번에 길게 기다린다. reason: " + REASON,
    "wait_for_change": "화면이 바뀔 때까지 기다린다(최대 timeout_seconds초). 바뀌면 새 화면을 읽어 돌려준다. reason: " + REASON,
    "ask_human": "사람에게 묻고 응답이 올 때까지 기다린다(오래 걸릴 수 있다). 지침서의 '승인받을 지점'에 왔을 때, 또는 예상 밖 화면에서 진행 여부를 판단할 수 없을 때 쓴다. question에는 지금 무엇을 하려는지와 무엇을 묻는지를 사람이 화면 캡처와 함께 보고 바로 판단할 수 있게 적는다. 승인받을 동작은 이 도구를 부르기 전에 하지 않는다.",
    "report_result": "작업의 최종 결과를 보고한다. 끝낼 때 반드시 한 번 부른다. success: 성공 기준을 채웠는지, summary: 한 줄 요약, evidence: 그렇게 판단한 근거(화면에서 본 것).",
}


def open_device(spec: str) -> Device:
    if spec.startswith("fake:"):
        return FakeDevice(spec.split(":", 1)[1])
    return AdbDevice(spec)


def build(tools: PhoneTools) -> MCPServer:
    server = MCPServer("phone")

    async def run(fn, *args):
        # 기기 조작과 긴 대기가 서버의 다른 응답을 막지 않도록 별도 스레드에서 돌린다
        return await anyio.to_thread.run_sync(fn, *args)

    @server.tool(description=DESC["read_screen"])
    async def read_screen(reason: str) -> str:
        return await run(tools.read_screen, reason)

    @server.tool(description=DESC["screenshot"])
    async def screenshot(reason: str):
        text, jpg = await run(tools.screenshot, reason)
        return [text, Image(data=jpg, format="jpeg")] if jpg else text

    @server.tool(description=DESC["tap"])
    async def tap(reason: str, element: int | None = None, x: float | None = None, y: float | None = None) -> str:
        return await run(tools.tap, reason, element, x, y)

    @server.tool(description=DESC["type_text"])
    async def type_text(reason: str, text: str, clear: bool = False) -> str:
        return await run(tools.type_text, reason, text, clear)

    @server.tool(description=DESC["swipe"])
    async def swipe(reason: str, x1: float, y1: float, x2: float, y2: float, seconds: float = 0.3) -> str:
        return await run(tools.swipe, reason, x1, y1, x2, y2, seconds)

    @server.tool(description=DESC["press_key"])
    async def press_key(reason: str, key: str) -> str:
        return await run(tools.press_key, reason, key)

    @server.tool(description=DESC["list_apps"])
    async def list_apps(reason: str) -> str:
        return await run(tools.list_apps, reason)

    @server.tool(description=DESC["launch_app"])
    async def launch_app(reason: str, package: str) -> str:
        return await run(tools.launch_app, reason, package)

    @server.tool(description=DESC["stop_app"])
    async def stop_app(reason: str, package: str) -> str:
        return await run(tools.stop_app, reason, package)

    @server.tool(description=DESC["wait"])
    async def wait(reason: str, seconds: float) -> str:
        return await run(tools.wait, reason, seconds)

    @server.tool(description=DESC["wait_for_change"])
    async def wait_for_change(reason: str, timeout_seconds: float = 30) -> str:
        return await run(tools.wait_for_change, reason, timeout_seconds)

    @server.tool(description=DESC["ask_human"])
    async def ask_human(question: str) -> str:
        return await run(tools.ask_human, question)

    @server.tool(description=DESC["report_result"])
    async def report_result(success: bool, summary: str, evidence: str) -> str:
        return await run(tools.report_result, success, summary, evidence)

    return server


def _exit_when_runner_dies(pid: int) -> None:
    """러너가 죽으면 이 서버도 끝낸다. 주인 없는 에이전트가 폰을 계속 조작하지 않게 하기 위해서다."""
    import ctypes
    import threading
    import time

    SYNCHRONIZE, WAIT_TIMEOUT = 0x00100000, 0x102
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:  # 이미 없다
        os._exit(1)

    def watch() -> None:
        while kernel32.WaitForSingleObject(handle, 0) == WAIT_TIMEOUT:
            time.sleep(2)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


def main() -> None:
    if os.environ.get("PHONE_RUNNER_PID"):
        _exit_when_runner_dies(int(os.environ["PHONE_RUNNER_PID"]))
    device = open_device(os.environ["PHONE_DEVICE"])
    run_dir = Path(os.environ["PHONE_RUN_DIR"])
    texts = json.loads(os.environ.get("PHONE_APPROVAL_TEXTS") or "[]")
    asker = functools.partial(approval.ask, run_dir)
    build(PhoneTools(device, StepLog(run_dir), approval_texts=texts, asker=asker)).run("stdio")


if __name__ == "__main__":
    main()
