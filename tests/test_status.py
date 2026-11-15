from datetime import date, datetime
from pathlib import Path

from app import schedule, status
from app import store as st
from app.guides import Guide
from app.store import KST, Store

DAY = date(2026, 11, 15)


def guide(name, cron, devices="all", enabled=True):
    return Guide(name=name, schedule=cron, devices=devices, body="b", path=Path(f"{name}.md"), enabled=enabled)


def at(h, m):
    return datetime(2026, 11, 15, h, m, tzinfo=KST)


def finish(store, run, state, hm, **kw):
    store.set_state(run.id, st.RUNNING)
    store.set_state(run.id, state, ended_at=f"2026-11-15T{hm}:00+09:00", **kw)
    return store.get(run.id)


def test_schedule_times_are_korean_time():
    assert [t.strftime("%H:%M %z") for t in schedule.times_on("7 9 * * *", DAY)] == ["09:07 +0900"]
    assert len(schedule.times_on("*/30 * * * *", DAY)) == 48
    assert schedule.times_on("0 9 * * 1", DAY) == []  # 11/15는 일요일
    assert schedule.next_time("7 9 * * *", at(10, 0)).strftime("%m/%d %H:%M") == "11/16 09:07"
    assert schedule.check("7 9 * * *") is None
    assert "다섯 칸" in schedule.check("9시 7분") and schedule.check("99 9 * * *")


def test_table_is_built_from_what_should_have_happened(tmp_path):
    s = Store(tmp_path / "r.db")
    d = "2026-11-15"
    devices = ["fold4", "s23", "tab"]
    guides = [guide("버전확인", "7 9 * * *"), guide("계산", "0 14 * * *", ["fold4"]), guide("꺼둠", "0 8 * * *", enabled=False)]

    finish(s, s.create("버전확인", "fold4", scheduled="09:07", date=d), st.SUCCESS, "09:08")
    failed = finish(s, s.create("버전확인", "s23", scheduled="09:07", date=d), st.FAILED, "09:09")
    finish(s, s.create("버전확인", "s23", retry_of=failed), st.SUCCESS, "09:41")
    # tab은 러너가 꺼져 있어서 기록이 없다
    finish(s, s.create("계산", "tab", date=d), st.STOPPED, "10:01")  # 수동 실행

    text = status.build(DAY, at(11, 0), guides, devices, s.on_date(d))
    assert status.title(DAY) == "📋 11/15 현황"
    body = {ln.split()[0]: ln for ln in text.splitlines() if "/" in ln}
    assert body["버전확인/fold4"].endswith("✅ 09:08")
    assert body["버전확인/s23"].endswith("❌ 09:09 실패 → 재시도 ✅ 09:41")
    assert body["버전확인/tab"].endswith("⚠️ 실행 안 됨")
    assert body["계산/fold4"].endswith("⏳ 14:00 예정")
    assert body["계산/tab"].endswith("⏹ 10:01 중단 (수동)")
    assert "꺼둠" not in text


def test_not_run_only_after_grace_and_states(tmp_path):
    s = Store(tmp_path / "r.db")
    g = [guide("작업", "0 9 * * *", ["a"])]
    assert "⏳ 09:00 예정" in status.build(DAY, at(9, 1), g, ["a"], [])
    assert "⚠️ 실행 안 됨" in status.build(DAY, at(9, 3), g, ["a"], [])
    run = s.create("작업", "a", scheduled="09:00", date="2026-11-15")
    assert "⏳ 대기 중" in status.build(DAY, at(9, 3), g, ["a"], s.on_date("2026-11-15"))
    s.set_state(run.id, st.RUNNING)
    assert "▶ 실행 중" in status.build(DAY, at(9, 3), g, ["a"], s.on_date("2026-11-15"))
    s.set_state(run.id, st.APPROVAL)
    assert "⏸ 승인 대기" in status.build(DAY, at(9, 3), g, ["a"], s.on_date("2026-11-15"))


def test_skipped_and_empty(tmp_path):
    s = Store(tmp_path / "r.db")
    s.create("작업", "a", scheduled="14:00", date="2026-11-15", state=st.SKIPPED)
    text = status.build(DAY, at(9, 0), [guide("작업", "0 14 * * *", ["a"])], ["a"], s.on_date("2026-11-15"))
    assert "⏭ 건너뜀" in text
    assert "예정된 실행 건이 없습니다" in status.build(DAY, at(9, 0), [], ["a"], [])


def test_device_cards_show_what_each_device_is_doing(tmp_path):
    s = Store(tmp_path / "r.db")
    running = s.create("계산", "a")
    s.set_state(running.id, st.RUNNING)
    s.create("버전확인", "a")  # 같은 기기에서 차례를 기다림
    waiting = s.create("계산", "b")
    s.set_state(waiting.id, st.APPROVAL)
    failed = s.create("실패경로", "c")
    s.set_state(failed.id, st.FAILED)
    s.create("실패경로", "c", retry_of=s.get(failed.id), not_before=datetime(2099, 1, 1, 21, 55, tzinfo=KST))

    got = dict(status.device_cards(
        ["a", "b", "c", "d", "e"], {"a": True, "b": True, "c": True, "d": False, "e": True},
        s.open_runs(), {running.id: (7, "설정 목록을 내리는 중")},
    ))
    assert "▶ **계산** 실행 중" in got["🟢 a"] and "7스텝째" in got["🟢 a"] and "└ 설정 목록을 내리는 중" in got["🟢 a"]
    assert "⏳ **버전확인** 차례를 기다리는 중" in got["🟢 a"]
    assert got["🟢 b"] == "⏸ **계산** 승인을 기다리는 중"
    assert got["🟢 c"] == "⏳ **실패경로** 재시도 21:55 예정"
    assert got["🔴 d"] == "연결 안 됨" and got["🟢 e"] == "쉬는 중"
