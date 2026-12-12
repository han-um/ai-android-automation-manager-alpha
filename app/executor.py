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

from phone import approval, screen
from phone import lock as device_lock
from . import store as st
from phone.adb import Adb
from phone.phone_tools import is_black
from phone.steplog import StepLog
from .agent import Outcome, run_agent
from .config import FAKE, Settings
from .guides import Guide, load_common
from phone.mcp_server import open_device
from .store import Run, Store

log = logging.getLogger(__name__)

NOT_CONNECTED = "기기 연결 안 됨"
PLATFORM_ERROR = "플랫폼 오류"

APPROVAL_POLL_SECONDS = 1.0
CLAIM_POLL_SECONDS = 5.0  # 대화가 기기를 쓰는 중일 때 다시 확인하는 간격

OnEnd = Callable[[Run, Run | None], Awaitable[None]]  # (끝난 실행 건, 예약된 자동 재시도 또는 None)
OnApproval = Callable[[Run, approval.Request, Path], Awaitable[None]]  # (실행 건, 요청, 실행 건 폴더)


class Executor:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        adb: Adb,
        devices: Callable[[], dict[str, str]],
        on_end: OnEnd,
        on_approval: OnApproval | None = None,
        agent_fn=run_agent,
    ):
        self.on_approval = on_approval
        self._pending: dict[int, tuple[approval.Request, asyncio.Future]] = {}
        self._stop_reason: dict[int, str] = {}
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

    def stop(self, run_id: int, reason: str = "사용자가 중단했습니다.") -> bool:
        """대기, 실행, 승인 대기 중인 실행 건을 중단시킨다."""
        task = self._tasks.get(run_id)
        if task is None or task.done():
            return False
        self._stop_reason.setdefault(run_id, reason)
        task.cancel()
        return True

    def answer(self, run_id: int, response: approval.Response) -> bool:
        """승인 대기 중인 실행 건에 사용자의 응답을 전한다. 기다리는 요청이 없으면 False."""
        entry = self._pending.get(run_id)
        if entry is None or entry[1].done():
            return False
        entry[1].set_result(response)
        return True

    def awaiting(self, run_id: int) -> bool:
        return run_id in self._pending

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
                reason = self._stop_reason.pop(run_id, "중단했습니다.")
                run = self.store.set_state(run_id, st.STOPPED, summary=reason)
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
        async with lock:
            try:
                await self._claim_device(run)
                async with self._slots:
                    current = self.store.get(run.id)
                    if current is None or current.state != st.WAITING:
                        return None
                    self.store.set_state(run.id, st.RUNNING)
                    return await self._run_on_device(run, guide)
            finally:
                device_lock.release(self.settings.data_dir, run.device)

    async def _claim_device(self, run: Run) -> None:
        """기기 잠금을 얻는다. 대화가 이 기기를 쓰는 중이면 놓을 때까지 대기 상태로 기다린다."""
        while True:
            current = self.store.get(run.id)
            if current is None or current.state != st.WAITING:
                return  # 기다리는 동안 건너뜀 등으로 끝났다
            if device_lock.acquire(self.settings.data_dir, run.device, device_lock.RUNNER, run.task) is None:
                return
            await asyncio.sleep(CLAIM_POLL_SECONDS)

    async def _run_on_device(self, run: Run, guide: Guide) -> Outcome:
        spec = await self._spec(run.device)
        if spec is None:
            return Outcome(False, "기기가 연결돼 있지 않습니다.", failure=NOT_CONNECTED)
        s = self.settings
        device = None
        outcome: Outcome | None = None
        watcher = asyncio.create_task(self._watch_approvals(run, guide))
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
            watcher.cancel()
            # 끝나면 홈 화면으로. 성공하지 못했으면 쓰던 앱도 닫아 다음 실행이 처음부터 시작하게 한다.
            if device is not None:
                ok = outcome is not None and outcome.success
                await asyncio.shield(asyncio.to_thread(_cleanup, device, ok, self.run_dir(run.id)))

    async def _watch_approvals(self, run: Run, guide: Guide) -> None:
        """실행 중인 건이 승인을 요청하는지 지켜보다가, 요청이 오면 사람에게 묻고 응답을 전한다."""
        run_dir = self.run_dir(run.id)
        minutes = guide.approval_timeout_min or self.settings.approval_timeout_min
        while True:
            await asyncio.sleep(APPROVAL_POLL_SECONDS)
            request = approval.pending(run_dir) if run_dir.exists() else None
            if request is None:
                continue
            future: asyncio.Future = asyncio.get_running_loop().create_future()
            self._pending[run.id] = (request, future)
            try:
                self.store.set_state(run.id, st.APPROVAL)
                if self.on_approval is not None:
                    await self.on_approval(self.store.get(run.id), request, run_dir)
                response = await asyncio.wait_for(future, timeout=minutes * 60)
            except asyncio.TimeoutError:
                self.stop(run.id, f"승인 요청에 {minutes:g}분 동안 응답이 없어 중단했습니다.")
                return
            except Exception:  # noqa: BLE001 - 물어볼 수 없으면 기다리게 두지 않고 끝낸다
                log.exception("실행 건 %s 승인 요청 처리 실패", run.id)
                self.stop(run.id, "승인 요청을 보낼 수 없어 중단했습니다.")
                return
            finally:
                self._pending.pop(run.id, None)
            if response.kind in (approval.PROCEED, approval.TEXT):
                self.store.mark_approved(run.id)
            self.store.set_state(run.id, st.RUNNING)
            approval.respond(run_dir, request.n, response)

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


FINAL_SHOT = "final.jpg"
FINAL_TEXT = "final.txt"  # 캡처가 검게 나오는 화면이면 캡처 대신 화면 글자를 남긴다


def _final_capture(device, run_dir: Path) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    png = device.screenshot()
    if is_black(png):
        text = screen.plain_text(screen.parse(device.hierarchy())) or "(읽을 수 있는 글자 없음)"
        (run_dir / FINAL_TEXT).write_text(text, encoding="utf-8")
    else:
        StepLog(run_dir).save_named("final", png)


def _cleanup(device, success: bool, run_dir: Path) -> None:
    try:
        _final_capture(device, run_dir)
    except Exception:  # noqa: BLE001
        log.warning("마지막 화면 캡처 실패", exc_info=True)
    try:
        if not success:
            device.close_foreground()
        device.key("home")
    except Exception:  # noqa: BLE001 - 뒷정리 실패가 실행 건의 결과를 바꾸지는 않는다
        log.warning("기기 뒷정리 실패", exc_info=True)
