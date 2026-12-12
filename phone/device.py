"""기기 한 대를 다루는 가장 아래 계층. 실기기(무선 ADB)와 가짜 기기가 같은 모양을 가진다.

좌표는 모두 실제 픽셀이다. 특정 앱에 대한 지식은 없다.
"""
from __future__ import annotations

import io
import re
from typing import Protocol

from PIL import Image, ImageDraw

from . import screen

KEYS = ("back", "home", "enter", "recent", "delete", "menu", "search", "up", "down", "left", "right")
_KEYCODES = {
    "back": "KEYCODE_BACK", "home": "KEYCODE_HOME", "enter": "KEYCODE_ENTER", "recent": "KEYCODE_APP_SWITCH",
    "delete": "KEYCODE_DEL", "menu": "KEYCODE_MENU", "search": "KEYCODE_SEARCH", "up": "KEYCODE_DPAD_UP",
    "down": "KEYCODE_DPAD_DOWN", "left": "KEYCODE_DPAD_LEFT", "right": "KEYCODE_DPAD_RIGHT",
}
PHONE_DISPLAY = "0"  # 폰 자체의 화면. 외부 모니터(DeX)는 다른 번호를 가진다
_PACKAGE = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+$")
_FOCUSED = re.compile(r"mFocusedApp=.*?\s([A-Za-z0-9_.]+)/")


def _check_package(package: str) -> None:
    """에이전트가 준 패키지 이름이 기기에서 명령으로 해석되지 않게 형태를 확인한다."""
    if not _PACKAGE.match(package):
        raise DeviceError(f"패키지 이름이 올바른 형태가 아닙니다: {package!r}")


def focused_app(dump: str, display: str) -> str:
    """`dumpsys window displays`의 출력에서 그 디스플레이의 맨 앞 앱 패키지를 찾는다. 없으면 빈 문자열."""
    current = None
    for line in dump.splitlines():
        m = re.search(r"Display: mDisplayId=(\d+)", line)
        if m:
            current = m.group(1)
            continue
        m = _FOCUSED.search(line)
        if m and current == display:
            return m.group(1)
    return ""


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

    def _shell(self, what: str, command: str) -> str:
        return self._call(what, self._d.shell, command).output

    def size(self) -> tuple[int, int]:
        return tuple(self._call("화면 크기 읽기", self._d.window_size))  # type: ignore[return-value]

    def hierarchy(self) -> str:
        # 외부 모니터(DeX)가 연결돼 있으면 그쪽 화면의 요소도 함께 나오므로 폰 화면 것만 남긴다
        return screen.only_display(self._call("화면 읽기", self._d.dump_hierarchy), PHONE_DISPLAY)

    def screenshot(self) -> bytes:
        return _png(self._call("화면 캡처", self._d.screenshot))

    def tap(self, x: int, y: int) -> None:
        self._shell("탭", f"input -d {PHONE_DISPLAY} tap {int(x)} {int(y)}")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, seconds: float) -> None:
        ms = int(seconds * 1000)
        self._shell("스와이프", f"input -d {PHONE_DISPLAY} swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {ms}")

    def type_text(self, text: str, clear: bool) -> None:
        self._call("글자 입력", self._d.send_keys, text, clear=clear)

    def key(self, name: str) -> None:
        self._shell("키 입력", f"input -d {PHONE_DISPLAY} keyevent {_KEYCODES[name]}")

    def launch_app(self, package: str) -> None:
        _check_package(package)
        out = self._shell("앱 실행", f"cmd package resolve-activity --brief -c android.intent.category.LAUNCHER {package}")
        component = next((ln.strip() for ln in reversed(out.splitlines()) if "/" in ln and " " not in ln.strip()), None)
        if component is None:
            raise DeviceError(f"앱 실행 실패: 실행할 수 있는 앱이 아닙니다 ({package})")
        # 외부 모니터가 연결돼 있어도 폰 화면에 띄운다
        out = self._shell("앱 실행", f"am start --display {PHONE_DISPLAY} -n {component}")
        if "Error" in out or "Exception" in out:
            raise DeviceError(f"앱 실행 실패: {out.strip().splitlines()[-1][:200]}")

    def stop_app(self, package: str) -> None:
        _check_package(package)
        self._call("앱 종료", self._d.app_stop, package)

    def list_apps(self) -> list[str]:
        out = self._shell(
            "앱 목록 읽기",
            "cmd package query-activities --brief -a android.intent.action.MAIN -c android.intent.category.LAUNCHER",
        )
        names = {ln.strip().split("/")[0] for ln in out.splitlines() if "/" in ln and " " not in ln.strip()}
        return sorted(names, key=str.lower)

    def current_app(self) -> str:
        """폰 화면의 맨 앞에 있는 앱. (외부 모니터에 떠 있는 앱은 세지 않는다)"""
        out = self._shell("현재 앱 확인", "dumpsys window displays | grep -E 'Display: mDisplayId=|mFocusedApp='")
        package = focused_app(out, PHONE_DISPLAY)
        if package:
            return package
        return self._call("현재 앱 확인", self._d.app_current).get("package", "")

    def wake(self) -> None:
        self._call("화면 켜기", self._d.screen_on)

    def close_foreground(self) -> None:
        """지금 맨 앞에 있는 앱을 종료한다(홈 화면 앱은 제외). 실패한 실행 건의 뒷정리용."""
        out = self._shell("홈 앱 확인", "cmd package resolve-activity --brief -c android.intent.category.HOME")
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
