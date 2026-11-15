"""실행 건을 실제로 돌리는 곳: 기기별 대기열, 동시 실행 상한, 상태 전이, 자동 재시도.

- 기기 한 대에서는 한 번에 실행 건 하나만 돈다. 서로 다른 기기의 실행 건은 동시에 돈다.
- 실행 건은 서로 독립이다. 다른 실행 건의 결과를 기다리거나 참조하지 않는다.
- 시작한 실행 건은 반드시 끝 상태에 도달하고, 그때 on_end가 불린다.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable

from . import store as st
from .adb import Adb
from .agent import Outcome, run_agent
from .config import FAKE, Settings
from .guides import Guide, load_common
from .mcp_server import open_device
from .store import Run, Store

log = logging.getLogger(__name__)

NOT_CONNECTED = "기기 연결 안 됨"
PLATFORM_ERROR = "플랫폼 오류"

OnEnd = Callable[[Run, Run | None], Awaitable[None]]  # (끝난 실행 건, 예약된 자동 재시도 또는 None)


class Executor:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        adb: Adb,
        devices: Callable[[], dict[str, str]],
        on_end: OnEnd,
        agent_fn=run_agent,
    ):
        self.settings = settings
        self.store = store
        self.adb = adb
        self.devices = devices  # 호출할 때마다 최신 기기 목록
        self.on_end = on_end
        self.agent_fn = agent_fn
        self._locks: dict[str, asyncio.Lock] = {}
        self._slots = asyncio.Semaphore(settings.max_parallel)
        self._tasks: dict[int, asyncio.Task] = {}

    # ── 바깥에서 쓰는 것 ─────────────────────────────────────
    def run_dir(self, run_id: int) -> Path:
        return self.settings.data_dir / "runs" / str(run_id)

    def submit(self, run: Run, guide: Guide) -> None:
        """실행 건을 대기열에 넣는다. 지침서는 이 시점의 내용으로 고정된다."""
        task = asyncio.create_task(self._execute(run.id, guide), name=f"run-{run.id}")
        self._tasks[run.id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(run.id, None))

    def stop(self, run_id: int) -> bool:
        """대기, 실행, 승인 대기 중인 실행 건을 중단시킨다."""
        task = self._tasks.get(run_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    async def drain(self) -> None:
        """대기열이 빌 때까지 기다린다 (시험과 확인용)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    # ── 실행 ─────────────────────────────────────────────────
    async def _spec(self, device: str) -> str | None:
        value = self.devices().get(device)
        if value is None:
            return None
        if value == FAKE:
            return f"fake:{device}"
        return await asyncio.to_thread(self.adb.find, value)

    async def _execute(self, run_id: int, guide: Guide) -> None:
        run = self.store.get(run_id)
        assert run is not None
        retry: Run | None = None
        notify = True
        try:
            try:
                outcome = await self._wait_and_run(run, guide)
            except asyncio.CancelledError:
                run = self.store.set_state(run_id, st.STOPPED, summary="중단했습니다.")
            except Exception as e:  # noqa: BLE001 - 플랫폼 쪽 오류도 조용히 넘어가지 않게 실패로 남긴다
                log.exception("실행 건 %s 처리 중 오류", run_id)
                run = self.store.set_state(
                    run_id, st.FAILED, summary=f"플랫폼 오류: {type(e).__name__}: {e}", failure=PLATFORM_ERROR
                )
            else:
                if outcome is None:  # 차례를 기다리는 동안 이미 끝 상태가 됨 (건너뜀 등). 알림은 그쪽에서 했다
                    notify = False
                    return
                run = self.store.set_state(
                    run_id,
                    st.SUCCESS if outcome.success else st.FAILED,
                    summary=outcome.summary,
                    evidence=outcome.evidence,
                    failure=outcome.failure,
                )
            if run.state == st.FAILED:
                retry = self._schedule_retry(run, guide)
        finally:
            run = self.store.get(run_id)
            if notify and run is not None and run.state in st.END_STATES:
                try:
                    await self.on_end(run, retry)
                except Exception:  # noqa: BLE001
                    log.exception("실행 건 %s 종료 알림 실패", run_id)

    async def _wait_and_run(self, run: Run, guide: Guide) -> Outcome | None:
        if run.not_before:
            delay = (datetime.fromisoformat(run.not_before) - st.now()).total_seconds()
            if delay > 0:
                await asyncio.sleep(delay)
        lock = self._locks.setdefault(run.device, asyncio.Lock())
        async with lock, self._slots:
            current = self.store.get(run.id)
            if current is None or current.state != st.WAITING:
                return None
            self.store.set_state(run.id, st.RUNNING)
            return await self._run_on_device(run, guide)

    async def _run_on_device(self, run: Run, guide: Guide) -> Outcome:
        spec = await self._spec(run.device)
        if spec is None:
            return Outcome(False, "기기가 연결돼 있지 않습니다.", failure=NOT_CONNECTED)
        s = self.settings
        device = None
        outcome: Outcome | None = None
        try:
            device = await asyncio.to_thread(open_device, spec)
            await asyncio.to_thread(device.wake)
            await asyncio.to_thread(device.key, "home")
            outcome = await self.agent_fn(
                run_dir=self.run_dir(run.id),
                work_dir=s.work_dir,
                device_spec=spec,
                device_name=run.device,
                guide_body=guide.body,
                common=load_common(guide.path.parent),
                model=guide.model or s.model,
                approval_texts=guide.approval_texts,
                time_limit_s=(guide.time_limit_min or s.time_limit_min) * 60,
            )
            return outcome
        finally:
            # 끝나면 홈 화면으로. 성공하지 못했으면 쓰던 앱도 닫아 다음 실행이 처음부터 시작하게 한다.
            if device is not None:
                await asyncio.shield(asyncio.to_thread(_cleanup, device, outcome is not None and outcome.success))

    def _schedule_retry(self, run: Run, guide: Guide) -> Run | None:
        retries = self.settings.retries if guide.retries is None else guide.retries
        if run.approved or run.attempt > retries:
            return None
        retry = self.store.create(
            run.task,
            run.device,
            retry_of=run,
            not_before=st.now() + timedelta(minutes=self.settings.retry_delay_min),
        )
        if retry is not None:
            self.submit(retry, guide)
        return retry


def _cleanup(device, success: bool) -> None:
    try:
        if not success:
            device.close_foreground()
        device.key("home")
    except Exception:  # noqa: BLE001 - 뒷정리 실패가 실행 건의 결과를 바꾸지는 않는다
        log.warning("기기 뒷정리 실패", exc_info=True)
