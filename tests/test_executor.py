"""가짜 에이전트로 대기열, 상태 전이, 재시도를 시험한다. Claude와 실기기를 쓰지 않는다."""
import asyncio
import time
from pathlib import Path

from app import store as st
from phone.adb import Adb
from app.agent import Outcome
from app.config import FAKE, Settings
from app.executor import NOT_CONNECTED, PLATFORM_ERROR, Executor
from app.guides import Guide
from app.store import Store

GUIDE = Guide(name="작업", schedule="0 9 * * *", devices="all", body="본문", path=Path("guides/작업.md"))


class Harness:
    def __init__(self, tmp_path, agent, devices=("a", "b", "c"), **settings):
        self.settings = Settings(data_dir=tmp_path, retry_delay_min=0, **settings)
        self.store = Store(tmp_path / "records.db")
        self.ended: list[tuple[str, str, bool]] = []  # (이름, 상태, 재시도 예약 여부)

        async def on_end(run, retry):
            self.ended.append((f"{run.label}#{run.attempt}", run.state, retry is not None))

        self.ex = Executor(
            self.settings, self.store, Adb(tmp_path / "adb.json"),
            lambda: {d: FAKE for d in devices}, on_end, agent_fn=agent,
        )

    def add(self, device, guide=GUIDE, **kw):
        run = self.store.create(guide.name, device, **kw)
        self.ex.submit(run, guide)
        return run


def test_devices_run_in_parallel_but_one_device_runs_one_at_a_time(tmp_path):
    spans: dict[str, list[tuple[float, float]]] = {}

    async def agent(**kw):
        start = time.monotonic()
        await asyncio.sleep(0.2)
        spans.setdefault(kw["device_name"], []).append((start, time.monotonic()))
        return Outcome(True, "ok")

    async def main():
        h = Harness(tmp_path, agent)
        for d in ("a", "b", "c", "a"):
            h.add(d)
        t = time.monotonic()
        await h.ex.drain()
        return h, time.monotonic() - t

    h, took = asyncio.run(main())
    assert [s for _, s, _ in h.ended] == [st.SUCCESS] * 4
    (a1, a2), b, c = sorted(spans["a"]), spans["b"][0], spans["c"][0]
    assert a2[0] >= a1[1]  # 같은 기기의 두 건은 겹치지 않는다
    assert b[0] < a1[1] and c[0] < a1[1]  # 다른 기기는 동시에 돈다
    assert took < 0.75  # 순서대로 돌았다면 0.8초 이상


def test_parallel_limit(tmp_path):
    running = peak = 0

    async def agent(**kw):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.1)
        running -= 1
        return Outcome(True, "ok")

    async def main():
        h = Harness(tmp_path, agent, devices=("a", "b", "c", "d", "e"), max_parallel=2)
        for d in ("a", "b", "c", "d", "e"):
            h.add(d)
        await h.ex.drain()

    asyncio.run(main())
    assert peak == 2


def test_failure_retries_once_then_reports_final(tmp_path):
    calls = []

    async def agent(**kw):
        calls.append(kw["device_name"])
        return Outcome(len(calls) > 1, "두 번째에 성공" if len(calls) > 1 else "막힘")

    async def main():
        h = Harness(tmp_path, agent)
        h.add("a", scheduled="09:00")
        await h.ex.drain()
        return h

    h = asyncio.run(main())
    assert h.ended == [("작업/a#1", st.FAILED, True), ("작업/a#2", st.SUCCESS, False)]
    second = h.store.retry_of(1)
    assert second.attempt == 2 and second.scheduled == "09:00"


def test_no_more_retries_after_the_limit(tmp_path):
    async def agent(**kw):
        return Outcome(False, "계속 실패")

    async def main():
        h = Harness(tmp_path, agent)
        h.add("a")
        await h.ex.drain()
        return h

    h = asyncio.run(main())
    assert h.ended == [("작업/a#1", st.FAILED, True), ("작업/a#2", st.FAILED, False)]


def test_approved_run_is_not_retried(tmp_path):
    async def main():
        h = Harness(tmp_path, None)

        async def agent(**kw):
            h.store.mark_approved(1)  # 실행 중 승인이 한 번 떨어짐
            return Outcome(False, "승인 뒤 실패")

        h.ex.agent_fn = agent
        h.add("a")
        await h.ex.drain()
        return h

    assert asyncio.run(main()).ended == [("작업/a#1", st.FAILED, False)]


def test_stop_running_and_waiting_runs(tmp_path):
    async def agent(**kw):
        await asyncio.sleep(30)
        return Outcome(True, "ok")

    async def main():
        h = Harness(tmp_path, agent)
        first, second = h.add("a"), h.add("a")
        await asyncio.sleep(0.2)
        assert h.store.get(first.id).state == st.RUNNING and h.store.get(second.id).state == st.WAITING
        assert h.ex.stop(second.id) and h.ex.stop(first.id)
        await h.ex.drain()
        assert not h.ex.stop(first.id)  # 이미 끝난 건
        return h

    h = asyncio.run(main())
    assert sorted(h.ended) == [("작업/a#1", st.STOPPED, False), ("작업/a#1", st.STOPPED, False)]
    assert len(h.store.on_date(st.now().strftime("%Y-%m-%d"))) == 2  # 중단은 재시도하지 않는다


def test_unknown_device_fails_with_reason(tmp_path):
    async def agent(**kw):
        raise AssertionError("기기가 없으면 에이전트를 띄우지 않는다")

    async def main():
        h = Harness(tmp_path, agent, retries=0)
        h.add("없는기기")
        await h.ex.drain()
        return h

    h = asyncio.run(main())
    assert h.ended == [("작업/없는기기#1", st.FAILED, False)]
    assert h.store.get(1).failure == NOT_CONNECTED


def test_platform_error_becomes_failure_not_silence(tmp_path):
    async def agent(**kw):
        raise RuntimeError("뭔가 터짐")

    async def main():
        h = Harness(tmp_path, agent, retries=0)
        h.add("a")
        await h.ex.drain()
        return h

    h = asyncio.run(main())
    run = h.store.get(1)
    assert run.state == st.FAILED and run.failure == PLATFORM_ERROR and "뭔가 터짐" in run.summary
    assert h.ended == [("작업/a#1", st.FAILED, False)]


def test_same_scheduled_run_is_created_once(tmp_path):
    s = Store(tmp_path / "r.db")
    assert s.create("작업", "a", scheduled="09:00") is not None
    assert s.create("작업", "a", scheduled="09:00") is None
    assert s.create("작업", "b", scheduled="09:00") is not None
    assert s.create("작업", "a") is not None and s.create("작업", "a") is not None  # 수동 실행은 제한 없음


def test_ended_run_does_not_change_state(tmp_path):
    s = Store(tmp_path / "r.db")
    run = s.create("작업", "a")
    s.set_state(run.id, st.STOPPED, summary="중단")
    assert s.set_state(run.id, st.SUCCESS, summary="뒤늦은 성공").state == st.STOPPED
