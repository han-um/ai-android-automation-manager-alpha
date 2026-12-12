"""외부 모니터(DeX)가 연결된 기기: 폰 화면의 것만 읽고, 폰 화면의 맨 앞 앱만 센다."""
import pytest

from phone import screen
from phone.device import DeviceError, _check_package, focused_app

BOTH = (
    '<hierarchy rotation="0">'
    '<node class="android.widget.FrameLayout" package="phone.app" display-id="0" bounds="[0,0][904,2316]">'
    '<node class="android.widget.TextView" text="폰 화면의 글자" display-id="0" bounds="[10,10][200,60]" /></node>'
    '<node class="android.widget.FrameLayout" package="monitor.app" display-id="16" bounds="[0,0][2560,1440]">'
    '<node class="android.widget.TextView" text="모니터의 글자" display-id="16" bounds="[10,10][200,60]" /></node>'
    '<node class="android.widget.FrameLayout" package="com.android.systemui" display-id="0" bounds="[0,0][904,87]">'
    '<node class="android.widget.TextView" text="11:52" display-id="0" bounds="[10,10][100,60]" /></node>'
    "</hierarchy>"
)


def test_only_phone_display_is_kept():
    texts = [e.text for e in screen.parse(screen.only_display(BOTH, "0")) if e.text]
    assert texts == ["폰 화면의 글자", "11:52"]
    assert [e.text for e in screen.parse(BOTH) if e.text] == ["폰 화면의 글자", "모니터의 글자", "11:52"]


def test_trees_without_display_ids_are_untouched():
    old = '<hierarchy rotation="0"><node class="a.TextView" text="글자" bounds="[0,0][10,10]" /></hierarchy>'
    assert screen.only_display(old, "0") == old
    assert screen.only_display("<broken", "0") == "<broken"
    assert screen.only_display("", "0") == ""


DUMP = """
  Display: mDisplayId=1 (organized)
    mFocusedApp=null
  Display: mDisplayId=0 (organized)
    mFocusedApp=ActivityRecord{265116275 u0 com.example.phone/.MainActivity t209}
  Display: mDisplayId=16 (organized)
    mFocusedApp=ActivityRecord{262953656 u0 com.example.monitor/com.example.Desk t12}
"""


def test_focused_app_is_per_display():
    assert focused_app(DUMP, "0") == "com.example.phone"
    assert focused_app(DUMP, "16") == "com.example.monitor"
    assert focused_app(DUMP, "1") == "" and focused_app("", "0") == ""


def test_package_names_cannot_smuggle_commands():
    _check_package("com.example.app_1")
    for bad in ("com.example; reboot", "a b", "$(reboot)", "noperiod", "com.example.app`id`", ""):
        with pytest.raises(DeviceError):
            _check_package(bad)
