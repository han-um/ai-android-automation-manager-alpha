"""대화용 도구 서버: 기기를 이름으로 고르고, 러너가 쓰는 중인 기기는 건드리지 않는다."""
import json
import os
import time

import anyio

from phone import chat_server, lock
from phone.chat_server import Session


def _session(tmp_path, devices='"가짜" = "fake"\n'):
    f = tmp_path / "devices.toml"
    f.write_text(devices, encoding="utf-8")
    return Session(tmp_path / "data", devices_file=f)


def _runner_holds(data_dir, device, label="아침 점검"):
    path = data_dir / "locks" / f"{device}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"owner": lock.RUNNER, "label": label, "pid": os.getppid(), "until": 0}),
                    encoding="utf-8")


def test_tools_work_on_a_named_device_and_hold_the_lock(tmp_path):
    s = _session(tmp_path)
    assert s.list_devices() == "가짜: 쓸 수 있음"
    assert "현재 앱" in s.call("가짜", "read_screen", "화면 확인")
    held = lock.holder(tmp_path / "data", "가짜")
    assert held.owner == lock.CHAT and held.pid == os.getpid()
    assert any((tmp_path / "data" / "runs").glob("chat-*-가짜"))  # 스텝 로그는 러너가 정리하는 폴더에 남는다
    s.close()
    assert lock.holder(tmp_path / "data", "가짜") is None


def test_device_used_by_a_scheduled_run_is_not_touched(tmp_path):
    s = _session(tmp_path)
    _runner_holds(tmp_path / "data", "가짜")
    assert s.list_devices() == "가짜: 예약 작업이 쓰는 중: 아침 점검"
    answer = s.call("가짜", "tap", "누르기", None, 10, 10)
    assert "예약 작업(아침 점검)" in answer and "조작하지 않았습니다" in answer
    assert s._tools == {}  # 기기에 연결조차 하지 않았다
    assert lock.holder(tmp_path / "data", "가짜").owner == lock.RUNNER


def test_unknown_and_disconnected_devices_are_explained(tmp_path):
    s = _session(tmp_path, '"가짜" = "fake"\n"폰" = "ABCD1234"\n')
    s.finder = lambda serial: None
    assert "없습니다" in s.call("없는폰", "read_screen", "x") and "가짜, 폰" in s.call("없는폰", "read_screen", "x")
    assert "연결돼 있지 않습니다" in s.call("폰", "read_screen", "x")
    assert lock.holder(tmp_path / "data", "폰") is None  # 쓰지 못한 기기의 잠금은 쥐고 있지 않는다
    assert s.list_devices() == "가짜: 쓸 수 있음\n폰: 연결 안 됨"


def test_a_long_wait_keeps_the_lock_for_its_whole_length(tmp_path, monkeypatch):
    seen = {}
    s = _session(tmp_path)
    s.call("가짜", "read_screen", "x")
    tools = s._tools["가짜"][1]
    monkeypatch.setattr(tools, "wait", lambda reason, seconds: seen.setdefault(
        "until", lock.holder(tmp_path / "data", "가짜").until) and "기다림")
    s.call("가짜", "wait", "오래 기다리기", 600, hold=600)
    assert seen["until"] - time.time() > 600  # 기다리는 동안은 쓰지 않는 것으로 보지 않는다
    assert lock.holder(tmp_path / "data", "가짜").until - time.time() < lock.CHAT_IDLE_SECONDS + 5


def test_server_offers_phone_tools_with_a_device_argument_and_no_runner_only_tools(tmp_path):
    server = chat_server.build(_session(tmp_path))
    tools = {t.name: t for t in anyio.run(server.list_tools)}
    assert "list_devices" in tools and "tap" in tools
    assert "ask_human" not in tools and "report_result" not in tools
    for name, tool in tools.items():
        if name != "list_devices":
            assert "device" in tool.input_schema["required"], name
