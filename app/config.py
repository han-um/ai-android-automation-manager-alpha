"""설정 파일(config.toml) 읽기. 기기 목록(devices.toml)은 phone.devices가 읽는다."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from phone.devices import (  # noqa: F401 - 러너 쪽 코드가 여기서 가져다 쓴다
    DEVICES_FILE, FAKE, ROOT, ConfigError, add_device, check_device_entry, load_devices,
)

CONFIG_FILE = ROOT / "config.toml"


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
