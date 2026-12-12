"""기기 주소 찾기: 자동 발견(mDNS)이 끊겨도 마지막 주소(ip:port)로 다시 붙는다."""
import json

from phone import adb as adb_mod
from phone.adb import Adb

SERIAL = "SER123"
MDNS_NAME = f"adb-{SERIAL}-abc._adb-tls-connect._tcp"


class FakeAdbExe:
    """adb 명령을 흉내 낸다. listening: 기기가 실제로 받아 주는 주소, advertised: 자동 발견에 보이는지."""

    def __init__(self, listening, advertised=True, connected=()):
        self.listening, self.advertised, self.connected = listening, advertised, list(connected)

    def __call__(self, *args, timeout=15):
        if args[0] == "devices":
            return "List of devices attached\n" + "".join(f"{n}\tdevice\n" for n in self.connected)
        if args[:2] == ("mdns", "services"):
            return f"adb-{SERIAL}-abc\t_adb-tls-connect._tcp\t{self.listening}\n" if self.advertised else ""
        if args[0] == "connect":
            if args[1] == self.listening and args[1] not in self.connected:
                self.connected.append(args[1])
            return ""
        if args[0] == "-s":
            return SERIAL + "\n" if args[1] in self.connected else ""
        return ""


def make(tmp_path, monkeypatch, exe, last=None):
    tmp_path.mkdir(parents=True, exist_ok=True)
    state = tmp_path / "adb.json"
    if last:
        state.write_text(json.dumps({SERIAL: last}), encoding="utf-8")
    monkeypatch.setattr(adb_mod, "_adb", exe)
    return Adb(state), state


def saved(state):
    return json.loads(state.read_text(encoding="utf-8"))[SERIAL]


def test_remembers_ip_and_port_not_the_discovery_name(tmp_path, monkeypatch):
    exe = FakeAdbExe("10.0.0.5:40000", connected=[MDNS_NAME, "10.0.0.5:40000"])
    adb, state = make(tmp_path, monkeypatch, exe)
    assert adb.find(SERIAL) == "10.0.0.5:40000"
    assert saved(state) == "10.0.0.5:40000"

    exe = FakeAdbExe("10.0.0.5:40000", connected=[MDNS_NAME])  # 이름으로만 연결돼 있어도 주소로 적는다
    adb, state = make(tmp_path / "b", monkeypatch, exe)
    assert adb.find(SERIAL) == MDNS_NAME
    assert saved(state) == "10.0.0.5:40000"


def test_reconnects_by_last_address_when_discovery_is_gone(tmp_path, monkeypatch):
    exe = FakeAdbExe("10.0.0.5:40000", advertised=False)
    adb, _ = make(tmp_path, monkeypatch, exe, last="10.0.0.5:40000")
    assert adb.find(SERIAL) == "10.0.0.5:40000"


def test_old_discovery_name_in_state_is_not_used_as_an_address(tmp_path, monkeypatch):
    exe = FakeAdbExe("10.0.0.5:40000", advertised=False)
    adb, _ = make(tmp_path, monkeypatch, exe, last=MDNS_NAME)
    assert adb.find(SERIAL) is None
