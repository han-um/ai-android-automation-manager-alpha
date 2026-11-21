"""러너가 꺼져 있던 동안 놓친 예정 건: 실패로 남기고, 한 번 알리고, 오늘 것만 다시 실행한다."""
import asyncio
from datetime import datetime, timedelta

import pytest

from app import cards, status
from app import runner as runner_mod
from app import store as st
from app.agent import Outcome
from app.config import FAKE, Settings
from app.runner import Runner
from app.store import KST

NOW = datetime(2026, 11, 21, 9, 27, 30, tzinfo=KST)
DOWN_AT = datetime(2026, 11, 20, 4, 41, 8, tzinfo=KST)


class FakeBot:
    def __init__(self):
        self.missed, self.ended = [], []

    async def send_missed(self, embed, anchor_id):
        self.missed.append((embed, anchor_id))

    async def send_run_end(self, run, retry, run_dir):
        self.ended.append((run.label, run.state))


def write(folder, name, cron, devices="all", extra=""):
    (folder / f"{name}.md").write_text(
        f'---\nname: {name}\nschedule: "{cron}"\ndevices: {devices}\n{extra}---\n\n할 일\n', encoding="utf-8"
    )


@pytest.fixture
def r(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_mod, "load_devices", lambda: {"a": FAKE, "b": FAKE})
    monkeypatch.setattr(st, "now", lambda: NOW)
    settings = Settings(data_dir=tmp_path / "data", guides_dir=tmp_path / "guides", retry_delay_min=0)
    settings.guides_dir.mkdir()
    runner = Runner(settings)
    runner.bot = FakeBot()

    async def agent(**kw):
        return Outcome(True, "ok")

    runner.ex.agent_fn = agent
    write(settings.guides_dir, "매일", "0 8 * * *")
    write(settings.guides_dir, "매시", "0 * * * *", devices="[a]")
    write(settings.guides_dir, "방금", "27 9 * * *", devices="[a]")  # 아직 실행 창 안: 주 루프가 실행할 건
    write(settings.guides_dir, "꺼둠", "0 8 * * *", extra="enabled: false\n")
    return runner


def setup(r):
    async def main():
        await r._load_devices()
        await r.scan_guides(announce=False)

    asyncio.run(main())


def test_missed_runs_are_recorded_once_as_runner_down(r):
    setup(r)
    made = r.note_missed(DOWN_AT, NOW)
    daily = sorted((x.date, x.scheduled, x.device) for x in made if x.task == "매일")
    assert daily == [("2026-11-20", "08:00", "a"), ("2026-11-20", "08:00", "b"),
                     ("2026-11-21", "08:00", "a"), ("2026-11-21", "08:00", "b")]
    assert sum(1 for x in made if x.task == "매시") == 19 + 10  # 11/20 05~23시, 11/21 00~09시
    # '방금'은 어제 것만 놓친 것이다. 오늘 09:27 건은 아직 실행 창 안이라 주 루프가 실행한다
    assert [(x.date, x.scheduled) for x in made if x.task == "방금"] == [("2026-11-20", "09:27")]
    assert {x.task for x in made} == {"매일", "매시", "방금"}
    assert all(x.state == st.FAILED and x.failure == st.RUNNER_DOWN for x in made)
    assert r.note_missed(DOWN_AT, NOW) == []  # 다시 켜져도 같은 건을 또 만들지 않는다
    assert r.ex._tasks == {}  # 기록만 남긴다. 자동 재시도가 따라붙지 않는다


def test_a_quick_restart_reports_nothing_and_existing_runs_are_kept(r):
    setup(r)
    assert r.note_missed(NOW - timedelta(seconds=20), NOW) == []
    done = r.store.create("매일", "a", scheduled="08:00", date="2026-11-21", state=st.SUCCESS)
    made = r.note_missed(DOWN_AT, NOW)
    assert ("매일", "a", "2026-11-21") not in {(x.task, x.device, x.date) for x in made}
    assert r.store.get(done.id).state == st.SUCCESS


def test_only_todays_latest_miss_is_retried_and_joins_the_original_run(r):
    setup(r)
    r.note_missed(DOWN_AT, NOW)
    again = r.missed_today("2026-11-21")
    assert [(x.task, x.device, x.scheduled) for x in again] == [
        ("매일", "a", "08:00"), ("매일", "b", "08:00"), ("매시", "a", "09:00")]

    async def main():
        text = r.retry_missed(again[0].id)
        assert text.count("실행을 시작합니다") == 3
        await r.ex.drain()
        return r.retry_missed(again[0].id)

    second = asyncio.run(main())
    assert second.count("이미 다시 실행했습니다") == 3
    runs = r.store.on_date("2026-11-21")
    retried = [x for x in runs if x.attempt == 2]
    assert sorted((x.task, x.device, x.scheduled, x.state) for x in retried) == [
        ("매시", "a", "09:00", st.SUCCESS), ("매일", "a", "08:00", st.SUCCESS), ("매일", "b", "08:00", st.SUCCESS)]
    assert not [x for x in r.store.on_date("2026-11-20") if x.attempt == 2]  # 지난 날은 다시 실행하지 않는다

    rows = {(x.task, x.device, x.hm): x for x in r._rows(NOW.date(), NOW)}
    row = rows[("매일", "a", "08:00")]
    assert row.text.startswith("⚠️ 실행 안 됨 → 재시도 ✅") and row.kind == status.OK and not row.manual
    assert rows[("매시", "a", "08:00")].kind == status.MISSED  # 다시 실행하지 않은 건은 실행 안 됨으로 남는다


def test_button_from_an_earlier_day_does_nothing(r):
    setup(r)
    made = r.note_missed(DOWN_AT, NOW)
    old = next(x for x in made if x.date == "2026-11-20")
    assert "다시 실행하지 않습니다" in r.retry_missed(old.id)
    assert r.ex._tasks == {}


def test_startup_reports_once_with_a_button_for_today(r):
    setup(r)
    asyncio.run(r._report_missed())  # 처음 켠 것: 기준이 없으니 알리지 않는다
    assert r.bot.missed == [] and r.store.last_alive() == NOW

    r.store.set_alive(DOWN_AT)
    asyncio.run(r._report_missed())
    (embed, anchor), = r.bot.missed
    assert embed.title == "⚠️ 러너가 꺼져 있던 동안 놓친 실행 34건"
    assert "11/20 04:41 ~ 11/21 09:27 (1일 4시간 46분)" in embed.description
    assert r.store.get(anchor).date == "2026-11-21"
    asyncio.run(r._report_missed())
    assert len(r.bot.missed) == 1


def test_card_without_todays_misses_has_no_retry_list(r):
    setup(r)
    yesterday = [x for x in r.note_missed(DOWN_AT, NOW) if x.date == "2026-11-20" and x.task == "매일"]
    embed = cards.missed(DOWN_AT, NOW, yesterday, [])
    names = [f.name for f in embed.fields]
    assert names == ["놓친 건", "다시 실행"] and "11/20 08:00  매일 / a" in embed.fields[0].value
