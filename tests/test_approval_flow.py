"""승인 대기: 러너와 도구 서버 사이의 요청/응답, 무응답, 중단, 다른 기기와의 독립성."""
import asyncio
from dataclasses import asdict
from pathlib import Path

from phone import approval
from app import executor
from app import store as st
from phone.adb import Adb
from app.agent import Outcome
from phone.approval import PROCEED, RETRY, TEXT, Request, Response
from app.config import FAKE, Settings
from app.executor import Executor
from app.guides import Guide
from app.store import Store

GUIDE = Guide(name="작업", schedule="0 9 * * *", devices="all", body="본문", path=Path("guides/작업.md"))


async def ask_async(run_dir: Path, question: str) -> Response:
    """도구 서버의 approval.ask와 같은 일을 시험 안에서 비동기로 한다."""
    run_dir.mkdir(parents=True, exist_ok=True)
    n = len(list(run_dir.glob("approval_*_request.json"))) + 1
    approval._write(approval._request_path(run_dir, n), asdict(Request(n, question, False, None, "화면 글자")))
    while not approval._response_path(run_dir, n).exists():
        await asyncio.sleep(0.01)
    return approval.ask.__globals__["Response"](
        **__import__("json").loads(approval._response_path(run_dir, n).read_text(encoding="utf-8"))
    )


def make(tmp_path, monkeypatch, agent, **settings):
    monkeypatch.setattr(executor, "APPROVAL_POLL_SECONDS", 0.01)
    store = Store(tmp_path / "r.db")
    ended, asked = [], []

    async def on_end(run, retry):
        ended.append((run.label, run.state, run.summary, retry is not None))

    async def on_approval(run, request, run_dir):
        asked.append((run.label, run.state, request.question))

    ex = Executor(
        Settings(data_dir=tmp_path, retry_delay_min=0, **settings), store, Adb(tmp_path / "adb.json"),
        lambda: {"a": FAKE, "b": FAKE}, on_end, on_approval, agent_fn=agent,
    )
    return ex, store, ended, asked


async def until(cond, timeout=3.0):
    for _ in range(int(timeout / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("기다리던 일이 일어나지 않음")


def test_proceed_marks_approved_and_other_device_keeps_running(tmp_path, monkeypatch):
    async def agent(**kw):
        if kw["device_name"] == "a":
            got = await ask_async(kw["run_dir"], "= 버튼을 눌러도 될까요?")
            return Outcome(got.kind == PROCEED, f"응답: {got.kind}")
        return Outcome(True, "b는 승인과 무관하게 끝남")

    async def main():
        ex, store, ended, asked = make(tmp_path, monkeypatch, agent)
        a, b = store.create("작업", "a"), store.create("작업", "b")
        ex.submit(a, GUIDE)
        ex.submit(b, GUIDE)
        await until(lambda: asked)
        assert store.get(a.id).state == st.APPROVAL and ex.awaiting(a.id)
        await until(lambda: store.get(b.id).state == st.SUCCESS)  # a가 기다리는 동안 b는 끝난다
        assert ex.answer(a.id, Response(PROCEED))
        await ex.drain()
        assert not ex.answer(a.id, Response(PROCEED))  # 이미 끝난 건
        return store.get(a.id), asked

    a, asked = asyncio.run(main())
    assert a.state == st.SUCCESS and a.approved
    assert asked == [("작업/a", st.APPROVAL, "= 버튼을 눌러도 될까요?")]


def test_reply_text_reaches_the_agent(tmp_path, monkeypatch):
    async def agent(**kw):
        got = await ask_async(kw["run_dir"], "어떻게 할까요?")
        return Outcome(True, f"{got.kind}: {got.text}")

    async def main():
        ex, store, ended, asked = make(tmp_path, monkeypatch, agent)
        run = store.create("작업", "a")
        ex.submit(run, GUIDE)
        await until(lambda: asked)
        ex.answer(run.id, Response(TEXT, "취소를 눌러"))
        await ex.drain()
        return store.get(run.id)

    run = asyncio.run(main())
    assert run.summary == "지시: 취소를 눌러" and run.approved


def test_retry_answer_is_not_an_approval(tmp_path, monkeypatch):
    async def agent(**kw):
        got = await ask_async(kw["run_dir"], "?")
        return Outcome(False, got.kind)

    async def main():
        ex, store, ended, asked = make(tmp_path, monkeypatch, agent, retries=0)
        run = store.create("작업", "a")
        ex.submit(run, GUIDE)
        await until(lambda: asked)
        ex.answer(run.id, Response(RETRY))
        await ex.drain()
        return store.get(run.id)

    run = asyncio.run(main())
    assert run.summary == RETRY and not run.approved


def test_no_answer_stops_only_that_run(tmp_path, monkeypatch):
    async def agent(**kw):
        await ask_async(kw["run_dir"], "?")
        return Outcome(True, "여기 오면 안 됨")

    async def main():
        ex, store, ended, asked = make(tmp_path, monkeypatch, agent, approval_timeout_min=0.002)
        run = store.create("작업", "a")
        ex.submit(run, GUIDE)
        await ex.drain()
        return store.get(run.id), ended

    run, ended = asyncio.run(main())
    assert run.state == st.STOPPED and "응답이 없어" in run.summary
    assert len(ended) == 1 and ended[0][3] is False  # 중단은 재시도하지 않는다


def test_stop_while_waiting_for_approval(tmp_path, monkeypatch):
    async def agent(**kw):
        await ask_async(kw["run_dir"], "?")
        return Outcome(True, "여기 오면 안 됨")

    async def main():
        ex, store, ended, asked = make(tmp_path, monkeypatch, agent)
        run = store.create("작업", "a")
        ex.submit(run, GUIDE)
        await until(lambda: asked)
        assert ex.stop(run.id, "사용자가 중단했습니다.")
        await ex.drain()
        return store.get(run.id)

    run = asyncio.run(main())
    assert run.state == st.STOPPED and run.summary == "사용자가 중단했습니다."


def test_pending_and_respond_files(tmp_path):
    assert approval.pending(tmp_path) is None
    approval._write(approval._request_path(tmp_path, 1), asdict(Request(1, "질문", True, "a.jpg", "글자")))
    req = approval.pending(tmp_path)
    assert req.n == 1 and req.forced and req.screenshot == "a.jpg"
    approval.respond(tmp_path, 1, Response(TEXT, "지시"))
    assert approval.pending(tmp_path) is None
