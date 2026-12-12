"""기기 목록(devices.toml) 읽고 쓰기. 러너와 대화용 도구 서버가 같은 파일을 본다."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEVICES_FILE = ROOT / "devices.toml"
FAKE = "fake"  # devices.toml에서 가짜 기기를 뜻하는 값

_NAME = re.compile(r"^[0-9A-Za-z가-힣_-]{1,20}$")
_SERIAL = re.compile(r"^[0-9A-Za-z]{4,32}$")


class ConfigError(Exception):
    """설정이 잘못됐을 때. 메시지는 사용자에게 그대로 보인다."""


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
