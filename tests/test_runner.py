"""러너의 일정, 지침서 반영, 명령 로직. 디스코드와 Claude는 가짜로 바꿔 끼운다."""
import asyncio
from datetime import datetime, timedelta

import pytest

from app import runner as runner_mod
from app import store as st
from app.agent import Outcome
from app.config import FAKE, Settings
from app.guides import COMMON_FILE
from app.runner import Runner
from app.store import KST


class FakeBot:
    def __init__(self):
        self.results, self.alerts = [], []

    async def result(self, *embeds):
        self.results.extend(e.title for e in embeds)

    async def result_note(self, title, body="", color=0):
        self.results.append(title)

    async def alert_note(self, title, body="", color=0):
        self.alerts.append((title, body))

    async def send_run_end(self, run, retry, run_dir):
        self.results.append(f"끝: {run.label} {run.state}")


def write(folder, name, cron="0 9 * * *", devices="all", extra="", body="할 일"):
    (folder / f"{name}.md").write_text(
        f'---\nname: {name}\nschedule: "{cron}"\ndevices: {devices}\n{extra}---\n\n{body}\n', encoding="utf-8"
    )


@pytest.fixture
def r(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_mod, "load_devices", lambda: {"a": FAKE, "b": FAKE})
    settings = Settings(data_dir=tmp_path / "data", guides_dir=tmp_path / "guides", retry_delay_min=0)
    settings.guides_dir.mkdir()
    runner = Runner(settings)
    runner.bot = FakeBot()

    async def agent(**kw):
        return Outcome(True, "ok")

    runner.ex.agent_fn = agent
    return runner


def run(coro):
    return asyncio.run(coro)


def test_guides_are_picked_up_changed_and_removed_without_restart(r):
    folder = r.s.guides_dir

    async def main():
        await r._load_devices()
        write(folder, "가")
        await r.scan_guides(announce=False)  # 시작할 때는 하나하나 알리지 않는다
        assert r.task_names() == ["가"] and r.bot.results == []

        write(folder, "나", devices="[a]")
        await r.scan_guides(announce=True)
        assert r.task_names() == ["가", "나"] and r.bot.results == ["📄 지침서 반영: 나"]

        await r.scan_guides(announce=True)  # 바뀐 게 없으면 다시 알리지 않는다
        assert len(r.bot.results) == 1

        write(folder, "나", cron="30 10 * * *", devices="[a]")
        await r.scan_guides(announce=True)
        assert r.guides["나"].schedule == "30 10 * * *" and r.bot.results[-1] == "📄 지침서 반영: 나"

        (folder / "나.md").unlink()
        await r.scan_guides(announce=True)
        assert r.task_names() == ["가"] and r.bot.results[-1] == "📄 지침서 삭제됨: 나.md"

    run(main())


def test_broken_guide_alerts_once_and_does_not_block_others(r):
    folder = r.s.guides_dir

    async def main():
        await r._load_devices()
        write(folder, "정상")
        write(folder, "없는기기", devices="[z]")
        write(folder, "일정오류", cron="매일 아침")
        (folder / "머리말없음.md").write_text("그냥 글", encoding="utf-8")
        write(folder, "겹침1")
        (folder / "겹침2.md").write_text((folder / "겹침1.md").read_text(encoding="utf-8"), encoding="utf-8")
        await r.scan_guides(announce=True)
        assert r.task_names() == ["겹침1", "정상"]
        alerts = dict(r.bot.alerts)
        assert "기기 목록에 없는 기기" in alerts["⚠️ 지침서 오류: 없는기기.md"]
        assert "다섯 칸" in alerts["⚠️ 지침서 오류: 일정오류.md"]
        assert "머리말" in alerts["⚠️ 지침서 오류: 머리말없음.md"]
        assert "겹칩니다" in alerts["⚠️ 지침서 오류: 겹침2.md"]

        await r.scan_guides(announce=True)  # 같은 오류를 반복해서 알리지 않는다
        assert len(r.bot.alerts) == 4

        write(folder, "없는기기", devices="[a]")  # 고치면 반영된다
        await r.scan_guides(announce=True)
        assert "없는기기" in r.task_names() and r.bot.results[-1] == "📄 지침서 반영: 없는기기"

    run(main())


def test_common_guide_change_is_announced_and_not_a_task(r):
    folder = r.s.guides_dir

    async def main():
        await r._load_devices()
        write(folder, "가")
        await r.scan_guides(announce=False)
        (folder / COMMON_FILE).write_text("광고는 닫는다.", encoding="utf-8")
        await r.scan_guides(announce=True)
        assert r.task_names() == ["가"] and r.bot.results == ["📄 공통 지침서 변경"]
        await r.scan_guides(announce=True)
        assert len(r.bot.results) == 1

    run(main())


def test_due_runs_start_once_and_missed_runs_are_not_made_up(r):
    async def main():
        await r._load_devices()
        now = datetime(2026, 11, 15, 9, 7, 20, tzinfo=KST)
        write(r.s.guides_dir, "지금", cron="7 9 * * *")
        write(r.s.guides_dir, "지남", cron="0 9 * * *")  # 7분 전에 지나간 예정
        write(r.s.guides_dir, "꺼짐", cron="7 9 * * *", extra="enabled: false\n")
        await r.scan_guides(announce=False)
        r._launch_due(now)
        r._launch_due(now + timedelta(seconds=15))  # 다음 바퀴에서 같은 건을 또 만들지 않는다
        await r.ex.drain()
        runs = r.store.on_date("2026-11-15")
        assert sorted((x.task, x.device, x.scheduled, x.state) for x in runs) == [
            ("지금", "a", "09:07", st.SUCCESS), ("지금", "b", "09:07", st.SUCCESS),
        ]

    run(main())


def test_run_now_refuses_duplicates_and_unknown_names(r):
    async def main():
        await r._load_devices()
        write(r.s.guides_dir, "가", devices="[a]")
        await r.scan_guides(announce=False)
        hold = asyncio.Event()

        async def slow(**kw):
            await hold.wait()
            return Outcome(True, "ok")

        r.ex.agent_fn = slow
        assert "없습니다" in r.run_now("없는작업", None) and "없습니다" in r.run_now("가", "z")
        assert "실행을 시작합니다" in r.run_now("가", None)
        await asyncio.sleep(0.05)
        assert "이미 실행 중 상태" in r.run_now("가", "a")
        assert "실행을 시작합니다" in r.run_now("가", "b")  # 대상 밖 기기도 직접 지정하면 실행한다
        assert "중단합니다" in r.stop("가", "a")
        hold.set()
        await r.ex.drain()
        assert "없습니다" in r.stop("가", "a")

    run(main())


def test_pairing_a_known_name_again_keeps_the_device_list(r, monkeypatch):
    class Adb:
        serial = "S1"

        def pair(self, pair_address, code):
            return True, "Successfully paired"

        def connect(self, address):
            return self.serial

    added = []
    monkeypatch.setattr(runner_mod, "load_devices", lambda: {"폰": "S1", "a": FAKE})
    monkeypatch.setattr(runner_mod, "add_device", lambda name, serial: added.append(name))
    r.adb = Adb()

    async def main():
        r._devices = runner_mod.load_devices()
        args = ("10.0.0.5:40001", "123456", "10.0.0.5:40000")
        assert "다시 페어링했습니다" in await r.pair("폰", *args)
        assert r.device_state["폰"] is True
        assert "가짜 기기" in await r.pair("a", *args)
        r.adb.serial = "S2"  # 같은 이름으로 다른 폰을 페어링하면 목록을 바꾸지 않는다
        assert "등록된 기기가 아닙니다" in await r.pair("폰", *args)
        assert added == [] and r._devices["폰"] == "S1"

    run(main())


def test_skip_marks_only_the_rest_of_today(r, monkeypatch):
    async def main():
        await r._load_devices()
        monkeypatch.setattr(st, "now", lambda: datetime(2026, 11, 15, 12, 0, tzinfo=KST))
        write(r.s.guides_dir, "가", cron="0 9,14,18 * * *")
        await r.scan_guides(announce=False)
        assert "4개" in r.skip("가", None)  # 14시, 18시 × 기기 2대
        await asyncio.sleep(0)
        skipped = r.store.on_date("2026-11-15")
        assert sorted((x.device, x.scheduled) for x in skipped) == [("a", "14:00"), ("a", "18:00"), ("b", "14:00"), ("b", "18:00")]
        assert all(x.state == st.SKIPPED for x in skipped)
        r._launch_due(datetime(2026, 11, 15, 14, 0, 10, tzinfo=KST))  # 건너뛴 건은 예정 시각이 돼도 실행하지 않는다
        await r.ex.drain()
        assert all(x.state == st.SKIPPED for x in r.store.on_date("2026-11-15"))
        assert "남은 예정 건이 없습니다" in r.skip("가", None)

    run(main())
