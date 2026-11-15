from datetime import date, datetime
from pathlib import Path

from app import schedule, status
from app import store as st
from app.guides import Guide
from app.store import KST, Store

DAY = date(2026, 11, 15)
D = "2026-11-15"


def guide(name, cron, devices="all", enabled=True):
    return Guide(name=name, schedule=cron, devices=devices, body="b", path=Path(f"{name}.md"), enabled=enabled)


def at(h, m):
    return datetime(2026, 11, 15, h, m, tzinfo=KST)


def finish(store, run, state, hm, **kw):
    store.set_state(run.id, st.RUNNING)
    store.set_state(run.id, state, ended_at=f"2026-11-15T{hm}:00+09:00", **kw)
    return store.get(run.id)


def by_label(rows):
    return {f"{r.task}/{r.device}": r for r in rows}


def test_schedule_times_are_korean_time():
    assert [t.strftime("%H:%M %z") for t in schedule.times_on("7 9 * * *", DAY)] == ["09:07 +0900"]
    assert len(schedule.times_on("*/30 * * * *", DAY)) == 48
    assert schedule.times_on("0 9 * * 1", DAY) == []  # 11/15는 일요일
    assert schedule.next_time("7 9 * * *", at(10, 0)).strftime("%m/%d %H:%M") == "11/16 09:07"
    assert schedule.check("7 9 * * *") is None
    assert "다섯 칸" in schedule.check("9시 7분") and schedule.check("99 9 * * *")


def test_rows_are_built_from_what_should_have_happened(tmp_path):
    s = Store(tmp_path / "r.db")
    devices = ["fold4", "s23", "tab"]
    guides = [guide("버전확인", "7 9 * * *"), guide("계산", "0 14 * * *", ["fold4"]), guide("꺼둠", "0 8 * * *", enabled=False)]

    finish(s, s.create("버전확인", "fold4", scheduled="09:07", date=D), st.SUCCESS, "09:08")
    failed = finish(s, s.create("버전확인", "s23", scheduled="09:07", date=D), st.FAILED, "09:09")
    finish(s, s.create("버전확인", "s23", retry_of=failed), st.SUCCESS, "09:41")
    # tab은 러너가 꺼져 있어서 기록이 없다
    finish(s, s.create("계산", "tab", date=D), st.STOPPED, "10:01")  # 수동 실행

    rows = status.rows(DAY, at(11, 0), status.expected(DAY, guides, devices), s.on_date(D))
    got = by_label(rows)
    assert (got["버전확인/fold4"].text, got["버전확인/fold4"].kind) == ("✅ 09:08", status.OK)
    assert got["버전확인/s23"].text == "❌ 09:09 실패 → 재시도 ✅ 09:41" and got["버전확인/s23"].kind == status.OK
    assert (got["버전확인/tab"].text, got["버전확인/tab"].kind) == ("⚠️ 실행 안 됨", status.MISSED)
    assert (got["계산/fold4"].text, got["계산/fold4"].kind) == ("⏳ 14:00 예정", status.PENDING)
    assert got["계산/tab"].text == "⏹ 10:01 중단" and got["계산/tab"].manual and got["계산/tab"].kind == status.BAD
    assert all(r.day == DAY for r in rows)
    assert not any(r.task == "꺼둠" for r in rows)
    assert status.counts(rows) == {status.OK: 2, status.BAD: 1, status.ACTIVE: 0, status.PENDING: 1,
                                   status.MISSED: 1, status.SKIP: 0}


def test_not_run_only_after_grace_and_open_states(tmp_path):
    s = Store(tmp_path / "r.db")
    g = [guide("작업", "0 9 * * *", ["a"])]

    def only(now):
        return status.rows(DAY, now, status.expected(DAY, g, ["a"]), s.on_date(D))[0]

    assert only(at(9, 1)).text == "⏳ 09:00 예정"
    assert only(at(9, 3)).text == "⚠️ 실행 안 됨"
    run = s.create("작업", "a", scheduled="09:00", date=D)
    assert only(at(9, 3)).text == "⏳ 대기 중" and only(at(9, 3)).kind == status.ACTIVE
    s.set_state(run.id, st.RUNNING)
    assert only(at(9, 3)).text == "▶ 실행 중"
    s.set_state(run.id, st.APPROVAL)
    assert only(at(9, 3)).text == "⏸ 승인 대기"


def test_skipped_and_empty(tmp_path):
    s = Store(tmp_path / "r.db")
    s.create("작업", "a", scheduled="14:00", date=D, state=st.SKIPPED)
    rows = status.rows(DAY, at(9, 0), [("작업", "a", "14:00")], s.on_date(D))
    assert rows[0].text == "⏭ 건너뜀" and rows[0].kind == status.SKIP
    assert status.rows(DAY, at(9, 0), [], []) == []


def test_device_views_show_what_each_device_is_doing(tmp_path):
    s = Store(tmp_path / "r.db")
    running = s.create("계산", "a")
    s.set_state(running.id, st.RUNNING)
    s.create("버전확인", "a")  # 같은 기기에서 차례를 기다림
    waiting = s.create("계산", "b")
    s.set_state(waiting.id, st.APPROVAL)
    failed = s.create("실패경로", "c")
    s.set_state(failed.id, st.FAILED)
    s.create("실패경로", "c", retry_of=s.get(failed.id), not_before=datetime(2099, 1, 1, 21, 55, tzinfo=KST))

    views = {v.name: v for v in status.device_views(
        ["a", "b", "c", "d", "e", "f"], {"a": True, "b": True, "c": True, "d": False, "e": True},
        s.open_runs(), {running.id: (7, "설정 목록을 내리는 중")},
    )}
    a = views["a"]
    assert (a.state, a.icon) == (status.WORKING, "🟡")
    assert "▶ **계산** 실행 중" in a.doing[0] and "7스텝째" in a.doing[0] and "└ 설정 목록을 내리는 중" in a.doing[0]
    assert a.doing[1] == "⏳ **버전확인** 차례를 기다리는 중"
    assert (views["b"].state, views["b"].icon, views["b"].doing) == (status.ASKING, "🟠", ["⏸ **계산** 승인을 기다리는 중"])
    assert (views["c"].state, views["c"].icon, views["c"].doing) == (status.QUEUED, "🟡", ["⏳ **실패경로** 재시도 21:55 예정"])
    assert (views["d"].state, views["d"].icon, views["d"].doing) == (status.OFFLINE, "🔴", [])
    assert (views["e"].state, views["e"].icon) == (status.IDLE, "🟢")
    assert (views["f"].state, views["f"].icon) == (status.UNKNOWN, "⚪")
