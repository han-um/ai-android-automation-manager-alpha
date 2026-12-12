"""기기 잠금: 러너의 실행 건과 대화가 같은 기기를 동시에 쓰지 않게 한다."""
import asyncio
import json
import os
import time

from app import executor as ex
from app import store as st
from app.agent import Outcome
from app.config import FAKE, Settings
from app.executor import Executor
from app.guides import Guide
from app.store import Store
from phone import lock


def _other(data_dir, device, owner=lock.CHAT, until=None, pid=None):
    """다른 프로세스가 쥔 잠금을 흉내 낸다. 살아 있는 다른 프로세스로 부모 프로세스를 쓴다."""
    path = data_dir / "locks" / f"{device}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"owner": owner, "label": "대화", "pid": pid or os.getppid(),
            "until": time.time() + 300 if until is None else until}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_first_taker_holds_and_can_refresh_and_release(tmp_path):
    assert lock.acquire(tmp_path, "폰", lock.RUNNER, "아침 점검") is None
    assert lock.holder(tmp_path, "폰").label == "아침 점검"
    assert lock.acquire(tmp_path, "폰", lock.RUNNER, "아침 점검") is None  # 내 것이면 갱신
    lock.release(tmp_path, "폰")
    assert lock.holder(tmp_path, "폰") is None


def test_someone_else_holding_is_reported_and_not_released_by_me(tmp_path):
    path = _other(tmp_path, "폰")
    got = lock.acquire(tmp_path, "폰", lock.RUNNER, "아침 점검")
    assert got is not None and got.owner == lock.CHAT
    lock.release(tmp_path, "폰")
    assert path.exists()


def test_idle_chat_and_dead_owner_locks_are_taken_over(tmp_path):
    _other(tmp_path, "a", until=time.time() - 1)  # 대화가 오래 쓰지 않았다
    assert lock.holder(tmp_path, "a") is None
    assert lock.acquire(tmp_path, "a", lock.RUNNER, "t") is None

    _other(tmp_path, "b", owner=lock.RUNNER, pid=999_999_999)  # 주인이 죽었다
    assert lock.acquire(tmp_path, "b", lock.CHAT, "대화") is None


def test_a_runner_lock_does_not_expire_by_time(tmp_path):
    _other(tmp_path, "폰", owner=lock.RUNNER, until=0)
    assert lock.holder(tmp_path, "폰").owner == lock.RUNNER


def test_run_waits_while_chat_holds_the_device_then_runs_and_releases(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "CLAIM_POLL_SECONDS", 0.02)
    monkeypatch.setattr(ex, "_cleanup", lambda *a: None)

    async def scenario():
        settings = Settings(data_dir=tmp_path, guides_dir=tmp_path, work_dir=tmp_path / "w")
        store = Store(tmp_path / "records.db")
        seen = []

        async def agent(**kw):
            seen.append(lock.holder(tmp_path, "폰").owner)
            return Outcome(True, "ok")

        async def on_end(run, retry):
            pass

        e = Executor(settings, store, None, lambda: {"폰": FAKE}, on_end, agent_fn=agent)
        path = _other(tmp_path, "폰")
        run = store.create("아침 점검", "폰")
        e.submit(run, Guide(name="아침 점검", schedule="0 8 * * *", devices="all", body="", path=tmp_path / "g.md"))
        await asyncio.sleep(0.15)
        assert store.get(run.id).state == st.WAITING and not seen  # 대화가 쓰는 동안은 시작하지 않는다
        path.unlink()  # 대화가 기기를 놓았다
        await e.drain()
        assert store.get(run.id).state == st.SUCCESS
        assert seen == [lock.RUNNER]  # 도는 동안은 러너가 잠금을 쥔다
        assert lock.holder(tmp_path, "폰") is None  # 끝나면 놓는다

    asyncio.run(scenario())
