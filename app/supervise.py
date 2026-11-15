"""start.bat이 띄우는 것. 러너를 띄우고, 비정상 종료하면 잠시 뒤 다시 띄운다.

반복해서 죽을 때는 다시 띄우는 간격을 늘린다. 이미 떠 있으면 아무것도 하지 않고 끝난다.
"""
from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime

from . import single
from .config import ROOT

FIRST_DELAY = 10  # 처음 죽었을 때 다시 띄우기까지(초)
MAX_DELAY = 600
HEALTHY_SECONDS = 600  # 이만큼 버텼으면 정상으로 보고 간격을 처음으로 되돌린다


def next_delay(delay: int, ran_seconds: float) -> int:
    """이번에 기다릴 시간을 받아 다음에 기다릴 시간을 정한다."""
    return FIRST_DELAY if ran_seconds >= HEALTHY_SECONDS else min(delay * 2, MAX_DELAY)


def say(text: str) -> None:
    print(f"[{datetime.now():%m/%d %H:%M:%S}] {text}", flush=True)


def main() -> int:
    if not single.acquire("phone-automation-supervisor"):
        print("이미 실행 중입니다. 이 창은 닫아도 됩니다.")
        return 0
    say("러너를 시작합니다. 끝내려면 이 창을 닫으세요.")
    delay = FIRST_DELAY
    while True:
        started = time.monotonic()
        code = subprocess.call([sys.executable, "-m", "app.runner"], cwd=str(ROOT))
        ran = time.monotonic() - started
        if ran >= HEALTHY_SECONDS:
            delay = FIRST_DELAY
        say(f"러너가 종료됐습니다(코드 {code}, {ran:.0f}초 동안 실행). {delay}초 뒤 다시 시작합니다.")
        time.sleep(delay)
        delay = next_delay(delay, ran)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
