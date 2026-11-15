"""개발 중 확인용: 지침서 하나를 기기 한 대에서 바로 실행해 본다. 러너를 거치지 않는다.

사용: python -m app.try_run <지침서 파일> <기기 지정> [기기 이름]
  기기 지정은 ADB 주소(예: 192.168.0.15:37123) 또는 fake:이름
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path

from . import guides
from .agent import REPO, run_agent
from .mcp_server import open_device
from .steplog import KST, read_steps


async def main() -> None:
    guide = guides.load(Path(sys.argv[1]))
    spec = sys.argv[2]
    name = sys.argv[3] if len(sys.argv) > 3 else spec
    run_dir = REPO / "data" / "runs" / f"try-{datetime.now(KST):%Y%m%d-%H%M%S}"

    device = open_device(spec)
    device.wake()
    started = datetime.now(KST)
    try:
        outcome = await run_agent(
            run_dir=run_dir,
            work_dir=Path.home() / ".phone-agent-work",
            device_spec=spec,
            device_name=name,
            guide_body=guide.body,
            common=guides.load_common(guide.path.parent),
            model=guide.model or "haiku",
            approval_texts=guide.approval_texts,
            time_limit_s=(guide.time_limit_min or 20) * 60,
        )
    finally:
        device.key("home")

    took = (datetime.now(KST) - started).total_seconds()
    print(f"{'✅' if outcome.success else '❌'} {guide.name}/{name} ({took:.0f}초)")
    print("요약:", outcome.summary)
    print("근거:", outcome.evidence)
    if outcome.failure:
        print("실패 종류:", outcome.failure)
    print(f"스텝 {len(read_steps(run_dir))}개, 기록 폴더: {run_dir}")
    for s in read_steps(run_dir):
        print(f"  {s['n']:>2} {s['time'][11:]} {s['tool']:<15} {'' if s['ok'] else '(오류) '}{s['reason']}")


if __name__ == "__main__":
    asyncio.run(main())
