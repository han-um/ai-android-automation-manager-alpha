"""설정 파일(config.toml)과 기기 목록(devices.toml) 읽기."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "config.toml"
DEVICES_FILE = ROOT / "devices.toml"
FAKE = "fake"  # devices.toml에서 가짜 기기를 뜻하는 값

_NAME = re.compile(r"^[0-9A-Za-z가-힣_-]{1,20}$")
_SERIAL = re.compile(r"^[0-9A-Za-z]{4,32}$")


class ConfigError(Exception):
    """설정이 잘못됐을 때. 메시지는 사용자에게 그대로 보인다."""


@dataclass
class Settings:
    # 실행 기본값 (지침서 머리말에서 작업별로 바꿀 수 있다)
    model: str = "haiku"
    retries: int = 1
    retry_delay_min: int = 30
    approval_timeout_min: int = 30
    time_limit_min: int = 20
    # 플랫폼
    max_parallel: int = 4
    daily_report: str = "23:00"
    guides_dir: Path = ROOT / "guides"
    data_dir: Path = ROOT / "data"
    work_dir: Path = Path.home() / ".phone-agent-work"  # 실행용 에이전트의 작업 폴더 (저장소 밖)
    # 디스코드
    discord_token: str = ""
    user_id: int = 0
    result_channel_id: int = 0
    alert_channel_id: int = 0
    dashboard_channel_id: int = 0  # 현황판 채널. 0이면 현황판을 쓰지 않는다
    log_channel_id: int = 0  # 기록 채널(기기별 최근 기록). 0이면 쓰지 않는다
    # 외부 감시
    healthchecks_url: str = ""


def _table(data: dict, key: str) -> dict:
    v = data.get(key, {})
    if not isinstance(v, dict):
        raise ConfigError(f"config.toml의 [{key}]가 올바른 형태가 아닙니다.")
    return v


def load_settings(path: Path = CONFIG_FILE) -> Settings:
    s = Settings()
    if not path.exists():
        return s
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"config.toml을 읽을 수 없습니다: {e}") from e

    d = _table(data, "defaults")
    for key in ("model", "retries", "retry_delay_min", "approval_timeout_min", "time_limit_min",
                "max_parallel", "daily_report"):
        if key in d:
            setattr(s, key, d[key])
    p = _table(data, "paths")
    for key, attr in (("guides", "guides_dir"), ("data", "data_dir"), ("work", "work_dir")):
        if key in p:
            value = Path(str(p[key])).expanduser()
            setattr(s, attr, value if value.is_absolute() else ROOT / value)
    dc = _table(data, "discord")
    s.discord_token = str(dc.get("token", ""))
    s.user_id = int(dc.get("user_id", 0) or 0)
    s.result_channel_id = int(dc.get("result_channel_id", 0) or 0)
    s.alert_channel_id = int(dc.get("alert_channel_id", 0) or 0)
    s.dashboard_channel_id = int(dc.get("dashboard_channel_id", 0) or 0)
    s.log_channel_id = int(dc.get("log_channel_id", 0) or 0)
    s.healthchecks_url = str(_table(data, "healthchecks").get("url", ""))
    return s


def check_device_entry(name: str, value: str) -> None:
    if not _NAME.match(name):
        raise ConfigError(f"기기 이름 `{name}`은 쓸 수 없습니다. 한글, 영문, 숫자, `_`, `-`만 20자까지.")
    if value != FAKE and not _SERIAL.match(value):
        raise ConfigError(f"기기 `{name}`의 고유번호 `{value}`가 올바른 형태가 아닙니다.")


def load_devices(path: Path = DEVICES_FILE) -> dict[str, str]:
    """기기 이름 -> 고유번호(또는 가짜 기기는 "fake"). 파일에 적힌 순서를 지킨다."""
    if not path.exists():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"devices.toml을 읽을 수 없습니다: {e}") from e
    devices: dict[str, str] = {}
    for name, value in data.items():
        if not isinstance(value, str):
            raise ConfigError(f'devices.toml의 `{name}`은 `이름 = "고유번호"` 형태여야 합니다.')
        check_device_entry(name, value)
        devices[name] = value
    return devices


def add_device(name: str, serial: str, path: Path = DEVICES_FILE) -> None:
    """기기 목록에 한 줄을 추가한다. 이름이나 고유번호가 이미 있으면 거절한다."""
    check_device_entry(name, serial)
    devices = load_devices(path)
    if name in devices:
        raise ConfigError(f"기기 이름 `{name}`은 이미 있습니다.")
    owner = next((n for n, s in devices.items() if s == serial and serial != FAKE), None)
    if owner:
        raise ConfigError(f"이 기기는 이미 `{owner}`라는 이름으로 등록돼 있습니다.")
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    sep = "" if old.endswith("\n") or not old else "\n"
    # 이름에 한글이 들어갈 수 있어 따옴표로 감싼다 (TOML 규칙)
    path.write_text(f'{old}{sep}"{name}" = "{serial}"\n', encoding="utf-8")
