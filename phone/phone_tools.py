"""에이전트에게 주는 폰 조작 도구의 실제 동작. 기기 한 대에 묶여 있고, 모든 호출을 스텝 로그로 남긴다.

에이전트가 보는 좌표는 "축소 좌표"다. 캡처 이미지를 긴 변 기준으로 줄여 보내므로, 화면 읽기의
좌표도 같은 비율로 줄여서 알려주고 받은 좌표는 다시 실제 픽셀로 되돌린다. 에이전트는 이 변환을 모른다.

특정 앱에 대한 지식은 없다.
"""
from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Callable

from PIL import Image

from . import approval, screen
from .device import KEYS, Device, DeviceError
from .steplog import StepLog

IMAGE_LONG_EDGE = 1568  # 에이전트에게 보내는 캡처의 긴 변 최대 길이
SETTLE_SECONDS = 0.7  # 조작 뒤 화면이 자리 잡기를 기다리는 시간
POLL_SECONDS = 0.5
MAX_WAIT_SECONDS = 900
RESULT_FILE = "result.json"
RETRY_INSTRUCTION = (
    "사용자가 재시도를 선택했습니다. 쓰던 앱을 stop_app으로 종료하고 작업을 처음부터 다시 수행하세요."
)


class ToolError(Exception):
    """에이전트가 고쳐서 다시 시도할 수 있는 잘못된 호출."""


def is_black(png: bytes) -> bool:
    """보안 화면처럼 캡처가 통째로 검게 나온 경우."""
    img = Image.open(io.BytesIO(png)).convert("L").resize((64, 64))
    return img.getextrema()[1] < 16


class PhoneTools:
    def __init__(
        self,
        device: Device,
        log: StepLog,
        approval_texts: list[str] | None = None,
        asker: Callable[[str, bool, str | None, str], approval.Response] | None = None,
    ):
        self.device = device
        self.log = log
        self.approval_texts = [t for t in (approval_texts or []) if t.strip()]
        # 사람에게 묻고 응답을 기다리는 함수: (질문, 강제 여부, 캡처 파일 이름, 화면 글자) -> 응답
        self.asker = asker
        self._asked = 0
        self._last: list[screen.Element] = []  # 마지막 화면 읽기에서 보여준 요소들
        w, h = device.size()
        self.scale = min(1.0, IMAGE_LONG_EDGE / max(w, h))

    # ── 좌표 변환 ─────────────────────────────────────────────
    def _out(self, x: int, y: int) -> tuple[int, int]:
        return round(x * self.scale), round(y * self.scale)

    def _in(self, x: float, y: float) -> tuple[int, int]:
        return round(x / self.scale), round(y / self.scale)

    # ── 공통 ─────────────────────────────────────────────────
    def _capture(self) -> bytes | None:
        try:
            return self.device.screenshot()
        except DeviceError:
            return None

    def _elements(self) -> list[screen.Element]:
        return screen.parse(self.device.hierarchy())

    def _render(self, elements: list[screen.Element]) -> str:
        shown = screen.visible(elements)
        self._last = shown
        w, h = self._out(*self.device.size())
        lines = [f"현재 앱: {self.device.current_app()} / 화면 크기: {w}x{h}"]
        if not shown:
            lines.append("(읽을 수 있는 요소가 없습니다. screenshot으로 화면을 보고 좌표로 조작하세요.)")
        for i, e in enumerate(shown):
            flags = [
                name
                for name, on in (
                    ("탭가능", e.clickable),
                    ("입력칸", e.editable),
                    ("스크롤", e.scrollable),
                    ("체크됨", e.checkable and e.checked),
                    ("체크안됨", e.checkable and not e.checked),
                    ("선택됨", e.selected),
                    ("포커스", e.focused),
                    ("비활성", not e.enabled),
                )
                if on
            ]
            x, y = self._out(*e.center)
            parts = [f"[{i}] {e.cls}"]
            if e.text:
                parts.append(f'"{e.text}"')
            if e.desc:
                parts.append(f"(설명: {e.desc})")
            if not e.text and not e.desc and e.clickable and e.subtree_text:
                parts.append(f"(안의 글자: {e.subtree_text[:60]})")
            if flags:
                parts.append("{" + ", ".join(flags) + "}")
            parts.append(f"@{x},{y}")
            lines.append(" ".join(parts))
        return "\n".join(lines)

    def _step(self, tool: str, args: dict, reason: str, fn: Callable[[], str], acts: bool) -> str:
        """도구 호출 하나를 실행하고 스텝 로그에 남긴다. acts=True면 화면을 바꾸는 조작."""
        before = self._capture()
        ok = True
        try:
            result = fn()
        except (ToolError, DeviceError) as e:
            ok, result = False, f"오류: {e}"
        if acts and ok:
            time.sleep(SETTLE_SECONDS)
        after = self._capture() if acts else before
        shot = after or before
        self.log.add(tool, args, reason, result, ok, before, after, black=bool(shot) and is_black(shot))
        return result

    # ── 화면 보기 ─────────────────────────────────────────────
    def read_screen(self, reason: str) -> str:
        return self._step("read_screen", {}, reason, lambda: self._render(self._elements()), acts=False)

    def screenshot(self, reason: str) -> tuple[str, bytes | None]:
        """(설명 글, 축소한 JPEG). 캡처가 검게 나오면 이미지 대신 화면 글자를 돌려준다."""
        holder: dict[str, bytes | None] = {"jpg": None}

        def run() -> str:
            png = self.device.screenshot()
            if is_black(png):
                text = screen.plain_text(self._elements()) or "(읽을 수 있는 글자 없음)"
                return f"캡처가 검게 나옵니다(보안 화면). 화면에 보이는 글자:\n{text}"
            img = Image.open(io.BytesIO(png)).convert("RGB")
            w, h = self._out(*img.size)
            buf = io.BytesIO()
            img.resize((w, h)).save(buf, format="JPEG", quality=80)
            holder["jpg"] = buf.getvalue()
            return f"화면 캡처 {w}x{h}. 이미지의 픽셀 좌표를 그대로 tap/swipe에 쓰면 됩니다."

        return self._step("screenshot", {}, reason, run, acts=False), holder["jpg"]

    # ── 조작 ─────────────────────────────────────────────────
    def _needs_approval(self, target: screen.Element | None) -> str | None:
        if target is None:
            return None
        return next((t for t in self.approval_texts if t in target.subtree_text), None)

    def _ask(self, question: str, forced: bool) -> tuple[approval.Response, bool]:
        """사람에게 묻고 (응답, 기다리는 동안 화면이 달라졌는지)를 돌려준다."""
        assert self.asker is not None
        elements = self._elements()
        before = screen.fingerprint(elements)
        png = self._capture()
        self._asked += 1
        shot = None
        if png is not None and not is_black(png):
            shot = self.log.save_named(f"approval_{self._asked:02d}", png)
        response = self.asker(question, forced, shot, screen.plain_text(elements))
        return response, screen.fingerprint(self._elements()) != before

    def _guard(self, target: screen.Element | None, reason: str) -> None:
        """approval_texts에 걸리는 요소는 사람이 '진행'을 눌러야만 누른다."""
        matched = self._needs_approval(target)
        if matched is None:
            return
        refused = f'"{matched}" 문구가 들어간 요소는 사람의 승인이 있어야 누를 수 있습니다. 누르지 않았습니다.'
        if self.asker is None:
            raise ToolError(refused)
        response, changed = self._ask(f'"{matched}" 문구가 들어간 요소를 누르기 직전입니다. (이유: {reason})', True)
        if response.kind == approval.PROCEED:
            if changed:
                raise ToolError(
                    "승인은 받았지만 기다리는 동안 화면이 달라져 누르지 않았습니다. "
                    "화면을 다시 읽고 필요하면 다시 시도하세요(다시 승인을 묻습니다)."
                )
            return
        if response.kind == approval.RETRY:
            raise ToolError("누르지 않았습니다. " + RETRY_INSTRUCTION)
        raise ToolError(f"누르지 않았습니다. 사용자의 추가 지시: {response.text}")

    def ask_human(self, question: str) -> str:
        def run() -> str:
            if self.asker is None:
                raise ToolError("지금은 사람에게 물을 수 없습니다.")
            response, changed = self._ask(question, False)
            note = " 단, 기다리는 동안 화면이 달라졌으니 먼저 화면을 다시 읽으세요." if changed else ""
            if response.kind == approval.PROCEED:
                if changed:
                    return (
                        "사용자가 진행을 승인했지만, 기다리는 동안 화면이 달라졌습니다. 승인받은 동작을 하지 말고 "
                        "화면을 다시 읽은 뒤 ask_human으로 다시 물으세요."
                    )
                return "사용자가 진행을 승인했습니다. 승인받은 동작만 이어서 하세요."
            if response.kind == approval.RETRY:
                return RETRY_INSTRUCTION
            return f"사용자의 추가 지시: {response.text}\n이 지시에 따라 이어서 진행하세요.{note}"

        return self._step("ask_human", {"question": question}, question, run, acts=False)

    def tap(self, reason: str, element: int | None = None, x: float | None = None, y: float | None = None) -> str:
        def run() -> str:
            now = self._elements()
            if element is not None:
                if not 0 <= element < len(self._last):
                    raise ToolError("그런 번호의 요소가 없습니다. read_screen으로 화면을 다시 읽으세요.")
                old = self._last[element]
                same = [e for e in now if e.signature == old.signature and e.area > 0]
                if not same:
                    raise ToolError("화면이 바뀌어 그 요소가 더 이상 없습니다. read_screen으로 다시 읽으세요.")
                ox, oy = old.center
                target = min(same, key=lambda e: abs(e.center[0] - ox) + abs(e.center[1] - oy))
                px, py = target.center
            elif x is not None and y is not None:
                px, py = self._in(x, y)
                target = screen.hit(now, px, py)
            else:
                raise ToolError("element 번호 또는 x, y 좌표 중 하나를 주어야 합니다.")
            self._guard(target, reason)
            self.device.tap(px, py)
            label = (target.text or target.desc or target.cls) if target else "좌표"
            ax, ay = self._out(px, py)
            return f"탭함: {label} @{ax},{ay}"

        return self._step("tap", {"element": element, "x": x, "y": y}, reason, run, acts=True)

    def type_text(self, reason: str, text: str, clear: bool = False) -> str:
        def run() -> str:
            self.device.type_text(text, clear)
            return f"입력함: {text!r}" + (" (기존 내용 지움)" if clear else "")

        return self._step("type_text", {"text": text, "clear": clear}, reason, run, acts=True)

    def swipe(self, reason: str, x1: float, y1: float, x2: float, y2: float, seconds: float = 0.3) -> str:
        def run() -> str:
            a, b = self._in(x1, y1), self._in(x2, y2)
            self.device.swipe(*a, *b, max(0.05, min(float(seconds), 5.0)))
            return f"스와이프함: {x1},{y1} → {x2},{y2}"

        args = {"x1": x1, "y1": y1, "x2": x2, "y2": y2, "seconds": seconds}
        return self._step("swipe", args, reason, run, acts=True)

    def press_key(self, reason: str, key: str) -> str:
        def run() -> str:
            if key not in KEYS:
                raise ToolError(f"쓸 수 있는 키: {', '.join(KEYS)}")
            self.device.key(key)
            return f"키 누름: {key}"

        return self._step("press_key", {"key": key}, reason, run, acts=True)

    def launch_app(self, reason: str, package: str) -> str:
        def run() -> str:
            self.device.launch_app(package)
            return f"앱 실행함: {package}"

        return self._step("launch_app", {"package": package}, reason, run, acts=True)

    def stop_app(self, reason: str, package: str) -> str:
        def run() -> str:
            self.device.stop_app(package)
            return f"앱 종료함: {package}"

        return self._step("stop_app", {"package": package}, reason, run, acts=True)

    def list_apps(self, reason: str) -> str:
        return self._step("list_apps", {}, reason, lambda: "\n".join(self.device.list_apps()), acts=False)

    # ── 대기 ─────────────────────────────────────────────────
    def wait(self, reason: str, seconds: float) -> str:
        def run() -> str:
            s = max(0.0, min(float(seconds), MAX_WAIT_SECONDS))
            time.sleep(s)
            return f"{s:g}초 기다림"

        return self._step("wait", {"seconds": seconds}, reason, run, acts=False)

    def wait_for_change(self, reason: str, timeout_seconds: float = 30) -> str:
        def run() -> str:
            limit = max(1.0, min(float(timeout_seconds), MAX_WAIT_SECONDS))
            start = time.monotonic()
            first = screen.fingerprint(self._elements())
            while time.monotonic() - start < limit:
                time.sleep(POLL_SECONDS)
                now = self._elements()
                if screen.fingerprint(now) != first:
                    return f"{time.monotonic() - start:.0f}초 뒤 화면이 바뀜\n{self._render(now)}"
            return f"{limit:g}초 동안 화면이 바뀌지 않음"

        return self._step("wait_for_change", {"timeout_seconds": timeout_seconds}, reason, run, acts=False)

    # ── 결과 보고 ─────────────────────────────────────────────
    def report_result(self, success: bool, summary: str, evidence: str) -> str:
        def run() -> str:
            data = {"success": bool(success), "summary": summary.strip(), "evidence": evidence.strip()}
            path = Path(self.log.dir) / RESULT_FILE
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            return "결과를 기록했습니다. 더 조작하지 말고 작업을 끝내세요."

        args = {"success": success, "summary": summary, "evidence": evidence}
        return self._step("report_result", args, summary, run, acts=False)
