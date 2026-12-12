"""실행 건 하나를 위해 Claude Code를 비대화형으로 한 번 띄운다.

- 쓸 수 있는 도구는 폰 조작 도구(MCP 서버 하나)뿐이다. 내장 도구는 모두 끈다.
- 개발용 문서가 읽히지 않도록 저장소 밖의 별도 작업 폴더에서 띄운다.
- 요금제 로그인만 쓴다. API 키 환경 변수는 넘기지 않는다.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from phone import approval
from phone.phone_tools import RESULT_FILE
from phone.rules import RULES_FILE as PHONE_RULES_FILE

REPO = Path(__file__).resolve().parent.parent
RULES_FILE = Path(__file__).with_name("agent_rules.md")
SYSTEM_PROMPT_FILE = "system_prompt.md"
STREAM_FILE = "agent.jsonl"
PID_FILE = "agent.pid"
SERVER_NAME = "phone"

# 실패 종류
USAGE_LIMIT = "사용량 한도"
LOGIN = "로그인 만료"
TIMEOUT = "제한 시간 초과"
NO_REPORT = "결과 보고 없음"

_LIMIT = re.compile(r"hit your (session|weekly|usage) limit|usage limit|rate limit|\(429\)", re.I)
_LOGIN = re.compile(r"not logged in|login expired|please run /login|invalid authentication|\b401\b", re.I)


@dataclass
class Outcome:
    success: bool
    summary: str
    evidence: str = ""
    failure: str | None = None  # 성공이 아닐 때의 종류. 에이전트가 스스로 실패를 보고했으면 None


def build_prompt(common: str, guide_body: str, device_name: str) -> str:
    return (
        "# 공통 지침서\n\n"
        + (common.strip() or "(없음)")
        + "\n\n# 개별 지침서\n\n"
        + guide_body.strip()
        + f"\n\n# 대상 기기\n\n{device_name}\n"
    )


def _write_mcp_config(run_dir: Path, device_spec: str, approval_texts: list[str]) -> Path:
    config = {
        "mcpServers": {
            SERVER_NAME: {
                "command": sys.executable,
                "args": ["-m", "phone.mcp_server"],
                "env": {
                    "PHONE_DEVICE": device_spec,
                    "PHONE_RUN_DIR": str(run_dir),
                    "PHONE_APPROVAL_TEXTS": json.dumps(approval_texts, ensure_ascii=False),
                    "PHONE_RUNNER_PID": str(os.getpid()),  # 러너가 죽으면 도구 서버도 스스로 끝난다
                    "PYTHONPATH": str(REPO),
                    "PYTHONUTF8": "1",
                },
            }
        }
    }
    path = run_dir / "mcp.json"
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def system_prompt() -> str:
    """실행용 에이전트의 규칙. 폰 조작 규칙은 대화용 도구 서버와 같은 글(phone/rules.md)을 끼워 넣는다."""
    return RULES_FILE.read_text(encoding="utf-8").replace("{phone_rules}", PHONE_RULES_FILE.read_text(encoding="utf-8").strip())


def _write_system_prompt(run_dir: Path) -> Path:
    path = run_dir / SYSTEM_PROMPT_FILE
    path.write_text(system_prompt(), encoding="utf-8")
    return path


def _command(claude: str, mcp_config: Path, model: str, rules: Path) -> list[str]:
    return [
        claude, "-p",
        "--output-format", "stream-json", "--verbose",
        "--model", model,
        "--tools", "",  # 내장 도구(셸, 파일, 웹 등)를 모두 끈다
        "--strict-mcp-config", "--mcp-config", str(mcp_config),  # 이 서버 하나만 붙인다
        "--permission-mode", "dontAsk",
        "--allowedTools", f"mcp__{SERVER_NAME}__*",
        "--permission-prompts", "none",
        "--no-session-persistence",
        "--system-prompt-file", str(rules),
    ]


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
    # 긴 도구 호출(대기, 승인)을 Claude Code가 백그라운드로 돌려 결과를 잃지 않게 한다
    env["CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS"] = "0"
    env["CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT"] = "0"
    return env


def _kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)


def kill_leftover(run_dir: Path) -> bool:
    """러너가 비정상 종료했을 때 남은 에이전트 프로세스를 끝낸다. 끝낸 것이 있으면 True."""
    try:
        pid = int((Path(run_dir) / PID_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    listing = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True, check=False
    ).stdout.lower()
    if "claude" not in listing:  # 이미 끝났거나, 같은 번호를 다른 프로그램이 쓰고 있다
        return False
    _kill_tree(pid)
    return True


def _classify(stream: list[dict], raw_tail: str, stderr: str) -> str | None:
    """에이전트가 일을 못 한 이유가 한도나 로그인인지 출력에서 알아낸다."""
    result = next((e for e in reversed(stream) if e.get("type") == "result"), {})
    text = " ".join([str(result.get("result", "")), raw_tail, stderr])
    status = str(result.get("api_error_status") or "")
    limited = any(
        e.get("type") == "rate_limit_event"
        and str(e.get("rate_limit_info", {}).get("status", "")).startswith("rejected")
        for e in stream
    )
    if limited or status == "429" or _LIMIT.search(text):
        return USAGE_LIMIT
    if status == "401" or _LOGIN.search(text):
        return LOGIN
    return None


async def run_agent(
    *,
    run_dir: Path,
    work_dir: Path,
    device_spec: str,
    device_name: str,
    guide_body: str,
    common: str,
    model: str,
    approval_texts: list[str],
    time_limit_s: float,
    claude: str | None = None,
) -> Outcome:
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    Path(work_dir).mkdir(parents=True, exist_ok=True)
    (run_dir / RESULT_FILE).unlink(missing_ok=True)

    exe = claude or shutil.which("claude")
    if not exe:
        return Outcome(False, "Claude Code(claude 명령)를 찾을 수 없습니다.", failure="실행 불가")

    cmd = _command(exe, _write_mcp_config(run_dir, device_spec, approval_texts), model, _write_system_prompt(run_dir))
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(work_dir),
        env=_env(),
        limit=64 * 1024 * 1024,  # 캡처 이미지가 실린 줄은 매우 길다
    )
    (run_dir / PID_FILE).write_text(str(proc.pid), encoding="utf-8")
    prompt = build_prompt(common, guide_body, device_name).encode("utf-8")
    stream: list[dict] = []
    raw_tail = ""

    async def pump() -> bytes:
        nonlocal raw_tail
        assert proc.stdin and proc.stdout and proc.stderr
        proc.stdin.write(prompt)
        await proc.stdin.drain()
        proc.stdin.close()
        err_task = asyncio.create_task(proc.stderr.read())
        with (run_dir / STREAM_FILE).open("w", encoding="utf-8") as f:
            async for line in proc.stdout:
                text = line.decode("utf-8", errors="replace")
                f.write(text)
                f.flush()
                try:
                    stream.append(json.loads(text))
                except json.JSONDecodeError:
                    raw_tail = (raw_tail + text)[-2000:]
        await proc.wait()
        return await err_task

    timed_out = False
    stderr = ""
    pumping = asyncio.create_task(pump())
    active = 0.0  # 실제로 일한 시간. 승인을 기다린 시간은 세지 않는다
    last = time.monotonic()
    try:
        while True:
            done, _ = await asyncio.wait({pumping}, timeout=1)
            if done:
                stderr = pumping.result().decode("utf-8", errors="replace")
                break
            now = time.monotonic()
            if approval.pending(run_dir) is None:
                active += now - last
            last = now
            if active >= time_limit_s:
                timed_out = True
                break
    finally:
        if proc.returncode is None:  # 시간 초과 또는 바깥에서 취소(중단)된 경우
            _kill_tree(proc.pid)
        if not pumping.done():
            pumping.cancel()
        await asyncio.gather(pumping, return_exceptions=True)
        await proc.wait()

    report_path = run_dir / RESULT_FILE
    if report_path.exists():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        return Outcome(bool(report["success"]), report["summary"], report.get("evidence", ""))

    if timed_out:
        return Outcome(False, f"제한 시간({time_limit_s / 60:g}분) 안에 끝나지 않았습니다.", failure=TIMEOUT)
    kind = _classify(stream, raw_tail, stderr)
    result = next((e for e in reversed(stream) if e.get("type") == "result"), {})
    said = str(result.get("result") or raw_tail or stderr).strip().replace("\n", " ")[:300]
    if kind == USAGE_LIMIT:
        return Outcome(False, f"Claude 요금제 사용량 한도에 걸려 실행하지 못했습니다. ({said})", failure=USAGE_LIMIT)
    if kind == LOGIN:
        return Outcome(False, f"Claude Code 로그인이 만료되어 실행하지 못했습니다. ({said})", failure=LOGIN)
    return Outcome(False, f"에이전트가 결과를 보고하지 않고 끝났습니다. ({said or '출력 없음'})", failure=NO_REPORT)
