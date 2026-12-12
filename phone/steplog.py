"""실행 건 하나의 스텝 로그: 도구 호출마다 시각, 행동, 이유, 전후 화면 캡처를 남긴다."""
from __future__ import annotations

import io
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image

KST = ZoneInfo("Asia/Seoul")
STEPS_FILE = "steps.jsonl"


class StepLog:
    def __init__(self, run_dir: Path):
        self.dir = Path(run_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._file = self.dir / STEPS_FILE
        # 같은 실행 건을 이어서 기록할 수 있게 기존 줄 수에서 번호를 잇는다
        self._n = len(read_steps(self.dir))

    def save_image(self, n: int, tag: str, png: bytes | None) -> str | None:
        if png is None:
            return None
        # 원본 해상도 그대로, 용량만 줄여 JPEG로 저장한다 (PNG는 장당 0.5MB를 넘는다)
        name = f"{n:03d}_{tag}.jpg"
        Image.open(io.BytesIO(png)).convert("RGB").save(self.dir / name, format="JPEG", quality=85)
        return name

    def save_named(self, stem: str, png: bytes) -> str:
        """스텝 번호와 무관한 캡처(승인 요청용 등)를 저장하고 파일 이름을 돌려준다."""
        name = f"{stem}.jpg"
        Image.open(io.BytesIO(png)).convert("RGB").save(self.dir / name, format="JPEG", quality=85)
        return name

    def add(
        self,
        tool: str,
        args: dict,
        reason: str,
        result: str,
        ok: bool,
        before: bytes | None,
        after: bytes | None,
        black: bool = False,
    ) -> int:
        self._n += 1
        n = self._n
        entry = {
            "n": n,
            "time": datetime.now(KST).isoformat(timespec="seconds"),
            "tool": tool,
            "args": args,
            "reason": reason,
            "ok": ok,
            "result": result,
            "black": black,
        }
        entry["before"] = self.save_image(n, "before", before)
        # 화면을 바꾸지 않는 호출은 전후가 같은 캡처이므로 한 장만 저장한다
        entry["after"] = entry["before"] if after is before else self.save_image(n, "after", after)
        with self._file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return n


def progress(run_dir: Path) -> tuple[int, str]:
    """(지금까지의 스텝 수, 마지막 스텝의 이유). 현황판에 진행 상황을 보여주는 데 쓴다."""
    try:
        steps = read_steps(run_dir)
    except (OSError, json.JSONDecodeError):  # 쓰는 중인 줄을 읽었을 수 있다
        return 0, ""
    return (len(steps), steps[-1].get("reason", "")) if steps else (0, "")


def read_steps(run_dir: Path) -> list[dict]:
    path = Path(run_dir) / STEPS_FILE
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
