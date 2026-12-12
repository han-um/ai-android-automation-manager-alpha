"""승인 요청을 도구 서버(에이전트 쪽 프로세스)와 러너 사이에서 주고받는 방법.

둘은 서로 다른 프로세스라서 실행 건 폴더의 파일로 주고받는다.
  도구 서버: 요청 파일을 쓰고 → 응답 파일이 생길 때까지 기다린다.
  러너:      요청 파일을 발견하면 디스코드로 묻고 → 사용자의 응답을 응답 파일로 쓴다.
요청은 있는데 응답이 아직 없는 동안이 "승인 대기"이고, 이 시간은 실행 제한 시간에서 뺀다.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

# 사용자의 응답 종류
PROCEED = "진행"
RETRY = "재시도"
TEXT = "지시"  # 메시지에 답장으로 쓴 글

POLL_SECONDS = 0.5


@dataclass
class Request:
    n: int
    question: str
    forced: bool  # approval_texts 때문에 도구가 강제로 묻는 경우
    screenshot: str | None  # 실행 건 폴더 안의 캡처 파일 이름. 검은 화면이면 None
    screen_text: str  # 캡처를 보낼 수 없을 때 대신 보낼 화면 글자


@dataclass
class Response:
    kind: str
    text: str = ""


def _request_path(run_dir: Path, n: int) -> Path:
    return Path(run_dir) / f"approval_{n:02d}_request.json"


def _response_path(run_dir: Path, n: int) -> Path:
    return Path(run_dir) / f"approval_{n:02d}_response.json"


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)  # 반쯤 쓰인 파일을 상대가 읽지 않게 한다


# ── 도구 서버 쪽 ─────────────────────────────────────────────
def ask(run_dir: Path, question: str, forced: bool, screenshot: str | None, screen_text: str) -> Response:
    """요청을 남기고 응답이 올 때까지 기다린다. 무응답과 중단은 러너가 이 프로세스를 끝내는 것으로 처리한다."""
    n = len(list(Path(run_dir).glob("approval_*_request.json"))) + 1
    _write(_request_path(run_dir, n), asdict(Request(n, question, forced, screenshot, screen_text)))
    path = _response_path(run_dir, n)
    while not path.exists():
        time.sleep(POLL_SECONDS)
    return Response(**json.loads(path.read_text(encoding="utf-8")))


# ── 러너 쪽 ─────────────────────────────────────────────────
def pending(run_dir: Path) -> Request | None:
    """아직 응답하지 않은 요청."""
    for path in sorted(Path(run_dir).glob("approval_*_request.json")):
        req = Request(**json.loads(path.read_text(encoding="utf-8")))
        if not _response_path(run_dir, req.n).exists():
            return req
    return None


def respond(run_dir: Path, n: int, response: Response) -> None:
    _write(_response_path(run_dir, n), asdict(response))
