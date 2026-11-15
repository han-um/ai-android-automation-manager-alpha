"""개발 중 확인용: 지침서 하나를 기기 목록의 대상 기기 전체에서 동시에 실행해 본다.

사용: python -m app.try_many <지침서 파일> [기기 이름 ...]
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from . import guides
from . import store as st
from .adb import Adb
from .config import load_devices, load_settings
from .executor import Executor
from .steplog import read_steps
from .store import Store


async def main() -> None:
    guide = guides.load(Path(sys.argv[1]))
    settings = load_settings()
    if os.environ.get("TRY_RETRY_DELAY_MIN"):  # 확인할 때 재시도 대기를 줄이기 위한 것
        settings.retry_delay_min = int(os.environ["TRY_RETRY_DELAY_MIN"])
    devices = load_devices()
    targets = sys.argv[2:] or (list(devices) if guide.devices == "all" else list(guide.devices))
    store = Store(settings.data_dir / "records.db")
    t0 = st.now()

    def stamp() -> str:
        return f"[{(st.now() - t0).total_seconds():5.0f}초]"

    async def on_end(run, retry):
        mark = {st.SUCCESS: "✅", st.FAILED: "❌", st.STOPPED: "⏹"}.get(run.state, "?")
        extra = f" (실패 종류: {run.failure})" if run.failure else ""
        print(f"{stamp()} {mark} {run.label} #{run.id} {run.state}{extra}: {run.summary}", flush=True)
        if retry:
            print(f"{stamp()}    → 자동 재시도 예약: #{retry.id} ({retry.not_before})", flush=True)

    ex = Executor(settings, store, Adb(settings.data_dir / "adb.json"), load_devices, on_end)
    ids = []
    for name in targets:
        run = store.create(guide.name, name)
        ids.append(run.id)
        ex.submit(run, guide)
        print(f"{stamp()} 대기열에 넣음: {run.label} #{run.id}", flush=True)
    await ex.drain()

    print("\n실행 건별 시작~끝 시각과 스텝 수")
    for run_id in ids:
        run = store.get(run_id)
        steps = read_steps(ex.run_dir(run_id))
        print(f"  #{run.id} {run.label:<14} {(run.started_at or '')[11:19]} ~ {(run.ended_at or '')[11:19]}  스텝 {len(steps)}개")


if __name__ == "__main__":
    asyncio.run(main())
