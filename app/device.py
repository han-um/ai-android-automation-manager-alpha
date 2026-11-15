"""기기 한 대를 다루는 가장 아래 계층. 실기기(무선 ADB)와 가짜 기기가 같은 모양을 가진다.

좌표는 모두 실제 픽셀이다. 특정 앱에 대한 지식은 없다.
"""
from __future__ import annotations

import io
from typing import Protocol

from PIL import Image, ImageDraw

KEYS = ("back", "home", "enter", "recent", "delete", "menu", "search", "up", "down", "left", "right")


class DeviceError(Exception):
    """기기 조작이 실패했을 때. 메시지는 에이전트와 사용자에게 그대로 보인다."""


class Device(Protocol):
    def size(self) -> tuple[int, int]: ...
    def hierarchy(self) -> str: ...
    def screenshot(self) -> bytes: ...  # PNG
    def tap(self, x: int, y: int) -> None: ...
    def swipe(self, x1: int, y1: int, x2: int, y2: int, seconds: float) -> None: ...
    def type_text(self, text: str, clear: bool) -> None: ...
    def key(self, name: str) -> None: ...
    def launch_app(self, package: str) -> None: ...
    def stop_app(self, package: str) -> None: ...
    def list_apps(self) -> list[str]: ...
    def current_app(self) -> str: ...
    def wake(self) -> None: ...
    def close_foreground(self) -> None: ...


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class AdbDevice:
    """무선 ADB로 연결된 실기기. address는 `adb devices`에 보이는 이름(예: 192.168.0.15:37123)."""

    def __init__(self, address: str):
        import uiautomator2 as u2  # 가짜 기기만 쓸 때는 불러오지 않는다

        self.address = address
        try:
            self._d = u2.connect(address)
            self._d.info  # 실제로 응답하는지 확인
        except Exception as e:  # noqa: BLE001
            raise DeviceError(f"기기 연결 안 됨 ({address}): {e}") from e

    def _call(self, what: str, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            raise DeviceError(f"{what} 실패: {type(e).__name__}: {e}") from e

    def size(self) -> tuple[int, int]:
        return tuple(self._call("화면 크기 읽기", self._d.window_size))  # type: ignore[return-value]

    def hierarchy(self) -> str:
        return self._call("화면 읽기", self._d.dump_hierarchy)

    def screenshot(self) -> bytes:
        return _png(self._call("화면 캡처", self._d.screenshot))

    def tap(self, x: int, y: int) -> None:
        self._call("탭", self._d.click, x, y)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, seconds: float) -> None:
        self._call("스와이프", self._d.swipe, x1, y1, x2, y2, duration=seconds)

    def type_text(self, text: str, clear: bool) -> None:
        self._call("글자 입력", self._d.send_keys, text, clear=clear)

    def key(self, name: str) -> None:
        self._call("키 입력", self._d.press, name)

    def launch_app(self, package: str) -> None:
        self._call("앱 실행", self._d.app_start, package)

    def stop_app(self, package: str) -> None:
        self._call("앱 종료", self._d.app_stop, package)

    def list_apps(self) -> list[str]:
        out = self._call(
            "앱 목록 읽기",
            self._d.shell,
            "cmd package query-activities --brief -a android.intent.action.MAIN "
            "-c android.intent.category.LAUNCHER",
        ).output
        names = {ln.strip().split("/")[0] for ln in out.splitlines() if "/" in ln and " " not in ln.strip()}
        return sorted(names, key=str.lower)

    def current_app(self) -> str:
        return self._call("현재 앱 확인", self._d.app_current).get("package", "")

    def wake(self) -> None:
        self._call("화면 켜기", self._d.screen_on)

    def close_foreground(self) -> None:
        """지금 맨 앞에 있는 앱을 종료한다(홈 화면 앱은 제외). 실패한 실행 건의 뒷정리용."""
        out = self._call(
            "홈 앱 확인", self._d.shell, "cmd package resolve-activity --brief -c android.intent.category.HOME"
        ).output
        launcher = next((ln.split("/")[0].strip() for ln in reversed(out.splitlines()) if "/" in ln), "")
        current = self.current_app()
        if current and current != launcher:
            self.stop_app(current)


class FakeDevice:
    """실기기 없이 플랫폼 로직을 시험하기 위한 가짜 기기.

    화면 몇 개와 탭했을 때의 이동만 흉내 낸다. 플랫폼 코드는 이 내용에 의존하지 않는다.
    """

    W, H = 720, 1280

    # 화면 이름 -> [(글자, 탭하면 이동할 화면 또는 None)]
    SCREENS: dict[str, list[tuple[str, str | None]]] = {
        "home": [("가짜 홈 화면", None), ("설정", "settings"), ("메모", "memo")],
        "settings": [("설정", None), ("화면", None), ("기기 정보", "about")],
        "about": [("기기 정보", None), ("모델 이름: 가짜 기기", None), ("안드로이드 버전: 99", None)],
        "memo": [("메모", None), ("저장", "saved")],
        "saved": [("메모", None), ("저장했습니다", None)],
    }
    APPS = {"fake.settings": "settings", "fake.memo": "memo"}

    def __init__(self, name: str = "fake"):
        self.name = name
        self._screen = "home"
        self._stack: list[str] = []
        self._typed = ""

    def _rows(self) -> list[tuple[str, str | None, tuple[int, int, int, int]]]:
        rows = []
        for i, (label, target) in enumerate(self.SCREENS[self._screen]):
            y = 100 + i * 140
            rows.append((label, target, (40, y, self.W - 40, y + 100)))
        return rows

    def _go(self, screen: str) -> None:
        self._stack.append(self._screen)
        self._screen = screen

    def size(self) -> tuple[int, int]:
        return self.W, self.H

    def hierarchy(self) -> str:
        from xml.sax.saxutils import quoteattr

        nodes = []
        for label, target, (x1, y1, x2, y2) in self._rows():
            nodes.append(
                f'<node class="android.widget.TextView" text={quoteattr(label)} content-desc="" '
                f'resource-id="" clickable="{"true" if target else "false"}" '
                f'bounds="[{x1},{y1}][{x2},{y2}]" />'
            )
        if self._screen == "memo":
            nodes.append(
                f'<node class="android.widget.EditText" text={quoteattr(self._typed)} content-desc="내용" '
                f'resource-id="" clickable="true" focused="true" bounds="[40,700][{self.W - 40},900]" />'
            )
        return f'<hierarchy rotation="0">{"".join(nodes)}</hierarchy>'

    def screenshot(self) -> bytes:
        img = Image.new("RGB", (self.W, self.H), (235, 235, 240))
        draw = ImageDraw.Draw(img)
        for i, (_label, target, box) in enumerate(self._rows()):
            draw.rectangle(box, outline=(60, 60, 60), fill=(200, 220, 255) if target else (255, 255, 255))
            draw.text((box[0] + 20, box[1] + 40), f"{self._screen} #{i}", fill=(0, 0, 0))
        return _png(img)

    def tap(self, x: int, y: int) -> None:
        for _label, target, (x1, y1, x2, y2) in self._rows():
            if target and x1 <= x < x2 and y1 <= y < y2:
                self._go(target)
                return

    def swipe(self, x1: int, y1: int, x2: int, y2: int, seconds: float) -> None:
        pass

    def type_text(self, text: str, clear: bool) -> None:
        self._typed = text if clear else self._typed + text

    def key(self, name: str) -> None:
        if name == "home":
            self._screen, self._stack = "home", []
        elif name == "back" and self._stack:
            self._screen = self._stack.pop()

    def launch_app(self, package: str) -> None:
        if package not in self.APPS:
            raise DeviceError(f"앱 실행 실패: 없는 앱 {package}")
        self._go(self.APPS[package])

    def stop_app(self, package: str) -> None:
        if self.APPS.get(package) in (self._screen, *self._stack):
            self._screen, self._stack, self._typed = "home", [], ""

    def list_apps(self) -> list[str]:
        return sorted(self.APPS)

    def current_app(self) -> str:
        return next((p for p, s in self.APPS.items() if s in (self._screen, *self._stack)), "fake.launcher")

    def wake(self) -> None:
        pass

    def close_foreground(self) -> None:
        self._screen, self._stack, self._typed = "home", [], ""
