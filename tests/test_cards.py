"""메시지 카드의 모양: 어떤 경우에 무엇이 들어가는지."""
from datetime import date

from app import cards, status
from app import store as st
from app.status import DeviceView, Row
from app.approval import Request
from app.store import Store


def ended(tmp_path, state, **kw):
    s = Store(tmp_path / "r.db")
    run = s.create("작업", "s23", scheduled="09:07")
    s.set_state(run.id, st.RUNNING, started_at="2026-11-15T09:07:10+09:00")
    return s, s.set_state(run.id, state, ended_at="2026-11-15T09:08:20+09:00", **kw)


def fields(embed):
    return {f.name: f.value for f in embed.fields}


def test_success_card(tmp_path):
    _, run = ended(tmp_path, st.SUCCESS, summary="버전은 12", evidence="소프트웨어 정보 화면에서 확인")
    e = cards.run_end(run, None, 8, False, None)
    assert e.title == "✅ 작업/s23" and e.description == "버전은 12" and e.color.value == cards.GREEN
    assert fields(e) == {"근거": "소프트웨어 정보 화면에서 확인"}
    assert e.footer.text == "09:07 예정 · 1분 10초 · 8스텝" and e.image.url is None


def test_failure_with_retry_is_short_and_final_failure_has_details(tmp_path):
    s, run = ended(tmp_path, st.FAILED, summary="메뉴 없음", evidence="검색 결과 없음", failure="제한 시간 초과")
    retry = s.create("작업", "s23", retry_of=run, not_before=st.now().replace(hour=9, minute=38))
    first = cards.run_end(run, retry, 3, False, None)
    assert first.title == "❌ 작업/s23 실패" and fields(first)["다음"] == "09:38에 자동 재시도"
    assert "근거" not in fields(first) and first.image.url is None

    s.set_state(retry.id, st.RUNNING)
    s.mark_approved(retry.id)
    last = s.set_state(retry.id, st.FAILED, summary="또 실패", evidence="근거")
    final = cards.run_end(last, None, 3, True, None)
    f = fields(final)
    assert f["시도"] == "재시도 1회 후" and f["근거"] == "근거" and "자동 재시도 안 함" in f
    assert final.image.url == f"attachment://{cards.SHOT_NAME}" and final.color.value == cards.RED


def test_black_screen_shows_text_instead_of_image(tmp_path):
    _, run = ended(tmp_path, st.FAILED, summary="막힘")
    e = cards.run_end(run, None, 1, False, "비밀번호 입력\n확인")
    assert e.image.url is None and any("비밀번호 입력" in v for v in fields(e).values())


def test_stopped_cards(tmp_path):
    _, by_user = ended(tmp_path, st.STOPPED, summary=cards.USER_STOP)
    e = cards.run_end(by_user, None, 2, True, None)
    assert e.title == "⏹ 작업/s23 중단" and e.image.url is None and e.color.value == cards.GREY
    _, timeout = ended(tmp_path / "x", st.STOPPED, summary="승인 요청에 30분 동안 응답이 없어 중단했습니다.")
    assert cards.run_end(timeout, None, 2, True, None).image.url


def test_approval_card_and_answer(tmp_path):
    s = Store(tmp_path / "r.db")
    run = s.create("계산", "fold4")
    e = cards.approval_request(run, Request(1, '"=" 버튼을 누르기 직전입니다.', False, "a.jpg", "글자"), 30, True)
    assert e.title == "⏸ 계산/fold4 승인 요청" and e.color.value == cards.ORANGE
    assert "답장" in fields(e)["응답 방법"] and "30분" in e.footer.text and e.image.url
    done = cards.answered(e, "진행")
    assert "응답 방법" not in fields(done) and fields(done)["응답"].startswith("**진행**")
    assert done.color.value == cards.GREY and done.image.url  # 캡처는 그대로 남는다


def test_status_cards_are_one_summary_and_one_card_per_device():
    day = date(2026, 11, 15)
    rows = [
        Row("09:07", "버전확인", "s10e", "✅ 09:08", status.OK),
        Row("14:00", "계산", "s10e", "⏳ 14:00 예정", status.PENDING),
        Row("09:07", "버전확인", "tab", "⚠️ 실행 안 됨", status.MISSED),
        Row("09:07", "버전확인", "옛기기", "❌ 09:09 실패", status.BAD),
    ]
    devices = [
        DeviceView("s10e", status.WORKING, ["▶ **계산** 실행 중 · 21:40부터 · 7스텝째"]),
        DeviceView("tab", status.OFFLINE),
        DeviceView("fold4", status.IDLE),
    ]
    summary, s10e, tab, fold4, rest = cards.status_cards(day, rows, devices, st.now())
    assert summary.title == "📋 11/15 현황" and "갱신" in summary.footer.text and "🟠 승인 대기" in summary.footer.text
    assert {f.name: f.value for f in summary.fields} == {
        "✅ 성공": "**1**", "❌ 실패·중단": "**1**", "▶ 진행 중": "**0**",
        "⏳ 남음": "**1**", "⚠️ 실행 안 됨": "**1**", "⏭ 건너뜀": "**0**",
    }
    assert s10e.title == "🟡 s10e · 작업 중" and s10e.color.value == cards.YELLOW
    assert s10e.description == "▶ **계산** 실행 중 · 21:40부터 · 7스텝째"
    assert fields(s10e)["오늘"] == "`09:07` **버전확인**  ✅ 09:08\n`14:00` **계산**  ⏳ 예정"
    assert tab.title == "🔴 tab · 연결 안 됨" and tab.color.value == cards.RED and tab.description is None
    assert fold4.title == "🟢 fold4 · 쉬는 중" and fields(fold4)["오늘"] == "오늘 예정 없음"
    assert rest.title == "그 밖" and "버전확인/옛기기" in fields(rest)["기기 목록에 없는 기기"]

    start = cards.status_cards(day, [], [], None, "🟢 러너를 시작했습니다")
    assert len(start) == 1 and start[0].title == "🟢 러너를 시작했습니다" and "갱신" not in start[0].footer.text


def test_many_devices_fit_in_ten_cards():
    devices = [DeviceView(f"d{i}", status.IDLE) for i in range(15)]
    out = cards.status_cards(date(2026, 11, 15), [], devices)
    assert len(out) == 10 and out[-1].title == "그 밖" and len(out[-1].fields) == 7
