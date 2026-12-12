"""가짜 기기로 폰 조작 도구와 스텝 로그를 시험한다. 실행: .venv\\Scripts\\python -m pytest"""
import json

from phone import phone_tools, screen
from phone.approval import PROCEED, RETRY, TEXT, Response
from phone.device import FakeDevice
from phone.phone_tools import PhoneTools
from phone.steplog import StepLog, read_steps


def make(tmp_path, monkeypatch, **kw):
    monkeypatch.setattr(phone_tools, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(phone_tools, "POLL_SECONDS", 0.01)
    return PhoneTools(FakeDevice(), StepLog(tmp_path), **kw)


def index_of(text: str, listing: str) -> int:
    line = next(ln for ln in listing.splitlines() if f'"{text}"' in ln)
    return int(line[1 : line.index("]")])


def test_read_tap_and_step_log(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch)
    listing = t.read_screen("처음 화면 확인")
    assert '"설정"' in listing and "탭가능" in listing

    assert "탭함: 설정" in t.tap("설정 열기", element=index_of("설정", listing))
    listing = t.read_screen("설정 화면 확인")
    t.tap("기기 정보 열기", element=index_of("기기 정보", listing))
    assert "안드로이드 버전: 99" in t.read_screen("버전 확인")

    steps = read_steps(tmp_path)
    assert [s["tool"] for s in steps] == ["read_screen", "tap", "read_screen", "tap", "read_screen"]
    assert steps[1]["reason"] == "설정 열기" and steps[1]["ok"]
    assert (tmp_path / steps[1]["before"]).exists() and (tmp_path / steps[1]["after"]).exists()
    # 탭 전후 화면이 실제로 다르게 찍혔는지
    assert (tmp_path / steps[1]["before"]).read_bytes() != (tmp_path / steps[1]["after"]).read_bytes()


def test_stale_element_is_refused(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch)
    listing = t.read_screen("화면 확인")
    i = index_of("메모", listing)
    t.device.key("home")
    t.device.launch_app("fake.settings")  # 에이전트가 읽은 뒤 화면이 바뀜
    assert "다시 읽으세요" in t.tap("메모 열기", element=i)
    assert read_steps(tmp_path)[-1]["ok"] is False


def test_coordinates_are_scaled_both_ways(tmp_path, monkeypatch):
    monkeypatch.setattr(phone_tools, "IMAGE_LONG_EDGE", 640)  # 1280 → 절반으로 축소
    t = make(tmp_path, monkeypatch)
    assert t.scale == 0.5
    listing = t.read_screen("화면 확인")
    assert "화면 크기: 360x640" in listing
    line = next(ln for ln in listing.splitlines() if '"설정"' in ln)
    x, y = (int(v) for v in line.rsplit("@", 1)[1].split(","))
    assert (x, y) == (180, 145)  # 실제 중심 (360, 290)의 절반
    t.tap("좌표로 설정 열기", x=x, y=y)
    assert '"기기 정보"' in t.read_screen("이동 확인")


def test_approval_text_blocks_tap_when_nobody_can_be_asked(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, approval_texts=["저장"])
    t.device.launch_app("fake.memo")
    listing = t.read_screen("메모 화면")
    out = t.tap("저장 누르기", element=index_of("저장", listing))
    assert "승인" in out and "누르지 않았습니다" in out
    assert "저장했습니다" not in t.read_screen("그대로인지 확인")
    # 좌표로 눌러도 막힌다
    line = next(ln for ln in listing.splitlines() if '"저장"' in ln)
    x, y = (int(v) for v in line.rsplit("@", 1)[1].split(","))
    assert "승인" in t.tap("좌표로 저장", x=x, y=y)


def asker(kind, text="", then=None, seen=None):
    """사람의 응답을 흉내 낸다. then은 '기다리는 동안' 일어나는 일."""

    def ask(question, forced, shot, screen_text):
        if seen is not None:
            seen.append((question, forced, shot, screen_text))
        if then:
            then()
        return Response(kind, text)

    return ask


def test_approval_text_passes_when_approved(tmp_path, monkeypatch):
    seen = []
    t = make(tmp_path, monkeypatch, approval_texts=["저장"], asker=asker(PROCEED, seen=seen))
    t.device.launch_app("fake.memo")
    t.tap("저장 누르기", element=index_of("저장", t.read_screen("메모 화면")))
    assert "저장했습니다" in t.read_screen("저장 확인")
    question, forced, shot, screen_text = seen[0]
    assert '"저장"' in question and forced and (tmp_path / shot).exists() and "메모" in screen_text


def test_forced_approval_does_not_tap_if_screen_changed_while_waiting(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, approval_texts=["저장"])
    t.asker = asker(PROCEED, then=lambda: t.device.type_text("그 사이 바뀜", True))
    t.device.launch_app("fake.memo")
    out = t.tap("저장 누르기", element=index_of("저장", t.read_screen("메모 화면")))
    assert "화면이 달라져 누르지 않았습니다" in out
    assert "저장했습니다" not in t.read_screen("그대로인지 확인")


def test_forced_approval_retry_and_text_do_not_tap(tmp_path, monkeypatch):
    for kind, text, expect in ((RETRY, "", "처음부터 다시"), (TEXT, "취소 버튼을 눌러", "취소 버튼을 눌러")):
        t = make(tmp_path / kind, monkeypatch, approval_texts=["저장"], asker=asker(kind, text))
        t.device.launch_app("fake.memo")
        out = t.tap("저장 누르기", element=index_of("저장", t.read_screen("메모 화면")))
        assert "누르지 않았습니다" in out and expect in out
        assert "저장했습니다" not in t.read_screen("그대로인지 확인")


def test_ask_human_responses(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch, asker=asker(PROCEED))
    assert "승인했습니다" in t.ask_human("저장해도 될까요?")
    t.asker = asker(PROCEED, then=lambda: t.device.launch_app("fake.settings"))
    assert "다시 물으세요" in t.ask_human("저장해도 될까요?")
    t.asker = asker(RETRY)
    assert "처음부터 다시" in t.ask_human("이 화면이 맞나요?")
    t.asker = asker(TEXT, "뒤로 가서 다시 해")
    assert "추가 지시: 뒤로 가서 다시 해" in t.ask_human("이 화면이 맞나요?")
    t.asker = None
    assert "물을 수 없습니다" in t.ask_human("?")
    assert read_steps(tmp_path)[0]["tool"] == "ask_human"


def test_type_wait_and_report(tmp_path, monkeypatch):
    t = make(tmp_path, monkeypatch)
    t.device.launch_app("fake.memo")
    t.type_text("내용 입력", "안녕 abc", clear=True)
    assert '"안녕 abc"' in t.read_screen("입력 확인")
    assert "바뀌지 않음" in t.wait_for_change("변화 대기", timeout_seconds=1)
    assert "쓸 수 있는 키" in t.press_key("없는 키", "power")
    t.report_result(True, "입력 완료", "입력칸에 '안녕 abc'가 보임")
    data = json.loads((tmp_path / phone_tools.RESULT_FILE).read_text(encoding="utf-8"))
    assert data == {"success": True, "summary": "입력 완료", "evidence": "입력칸에 '안녕 abc'가 보임"}


def test_black_capture_returns_text_instead_of_image(tmp_path, monkeypatch):
    from PIL import Image

    from phone.device import _png

    t = make(tmp_path, monkeypatch)
    monkeypatch.setattr(t.device, "screenshot", lambda: _png(Image.new("RGB", (72, 128), (0, 0, 0))))
    text, jpg = t.screenshot("화면 보기")
    assert jpg is None and "보안 화면" in text and "설정" in text
    assert read_steps(tmp_path)[-1]["black"] is True


def test_empty_tree_is_reported():
    assert screen.parse("") == [] and screen.parse("<broken") == []
