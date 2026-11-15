"""지침서 파일 읽기. 맨 위 머리말(설정 몇 줄)과 자유로운 본문으로 나눈다."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

COMMON_FILE = "_공통.md"  # 모든 작업에 적용되는 공통 지침서. 작업으로 취급하지 않는다.


class GuideError(Exception):
    """지침서 형식이 잘못됐을 때. 메시지는 사용자에게 그대로 보인다."""


@dataclass
class Guide:
    name: str
    schedule: str
    devices: list[str] | str  # 기기 이름 목록 또는 "all"
    body: str
    path: Path
    enabled: bool = True
    retries: int | None = None  # None이면 설정 파일의 기본값
    approval_timeout_min: int | None = None
    time_limit_min: int | None = None
    approval_texts: list[str] = field(default_factory=list)
    model: str | None = None


def _split(text: str) -> tuple[str, str]:
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        raise GuideError("맨 위에 `---`로 시작하는 머리말이 없습니다.")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1 :]).strip()
    raise GuideError("머리말을 닫는 두 번째 `---` 줄이 없습니다.")


def _int(head: dict, key: str, minimum: int) -> int | None:
    v = head.get(key)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
        raise GuideError(f"`{key}`는 {minimum} 이상의 숫자여야 합니다. (지금 값: {v!r})")
    return v


def parse(text: str, path: Path) -> Guide:
    head_text, body = _split(text)
    try:
        head = yaml.safe_load(head_text) or {}
    except yaml.YAMLError as e:
        raise GuideError(f"머리말을 읽을 수 없습니다: {str(e).splitlines()[0]}") from e
    if not isinstance(head, dict):
        raise GuideError("머리말은 `이름: 값` 형태의 줄들이어야 합니다.")

    known = {"name", "schedule", "devices", "enabled", "retries", "approval_timeout_min",
             "time_limit_min", "approval_texts", "model"}
    unknown = sorted(set(map(str, head)) - known)
    if unknown:
        raise GuideError(f"모르는 항목이 있습니다: {', '.join(unknown)}")

    name = head.get("name")
    if not isinstance(name, str) or not name.strip():
        raise GuideError("`name`(작업 이름)이 없습니다.")
    if "/" in name:
        raise GuideError("`name`에는 `/`를 쓸 수 없습니다.")

    schedule = head.get("schedule")
    if not isinstance(schedule, str) or not schedule.strip():
        raise GuideError('`schedule`(일정)이 없습니다. 예: "7 9 * * *"')

    devices = head.get("devices")
    if devices == "all":
        pass
    elif isinstance(devices, list) and devices and all(isinstance(d, str) for d in devices):
        devices = [d.strip() for d in devices]
    else:
        raise GuideError("`devices`는 `[기기1, 기기2]` 같은 목록이거나 `all`이어야 합니다.")

    enabled = head.get("enabled", True)
    if not isinstance(enabled, bool):
        raise GuideError("`enabled`는 true 또는 false여야 합니다.")

    texts = head.get("approval_texts") or []
    if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
        raise GuideError("`approval_texts`는 문구의 목록이어야 합니다.")

    model = head.get("model")
    if model is not None and not isinstance(model, str):
        raise GuideError("`model`은 모델 이름이어야 합니다.")

    if not body:
        raise GuideError("머리말 아래에 본문(무엇을 할지)이 없습니다.")

    return Guide(
        name=name.strip(),
        schedule=schedule.strip(),
        devices=devices,
        body=body,
        path=path,
        enabled=enabled,
        retries=_int(head, "retries", 0),
        approval_timeout_min=_int(head, "approval_timeout_min", 1),
        time_limit_min=_int(head, "time_limit_min", 1),
        approval_texts=[t for t in texts if t.strip()],
        model=(model or "").strip() or None,
    )


def load(path: Path) -> Guide:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise GuideError("파일이 UTF-8이 아닙니다. 메모장에서 '다른 이름으로 저장 → 인코딩 UTF-8'로 저장하세요.") from e
    return parse(text, Path(path))


def set_enabled(path: Path, enabled: bool) -> None:
    """지침서 파일의 머리말에서 enabled 줄만 고친다. 나머지 내용은 한 글자도 건드리지 않는다.

    켜고 끄는 상태를 파일 한 곳에만 두기 위해서다(명령으로 바꿔도 파일을 열어 보면 그대로 보인다).
    """
    path = Path(path)
    raw = path.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.split(newline)
    start = next((i for i, ln in enumerate(lines) if ln.lstrip("﻿").strip() == "---"), None)
    if start is None:
        raise GuideError("맨 위에 `---`로 시작하는 머리말이 없습니다.")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        raise GuideError("머리말을 닫는 두 번째 `---` 줄이 없습니다.")
    value = f"enabled: {'true' if enabled else 'false'}"
    for i in range(start + 1, end):
        if lines[i].split("#", 1)[0].strip().startswith("enabled:"):
            comment = lines[i].split("#", 1)[1] if "#" in lines[i] else None
            lines[i] = value + (f"  #{comment}" if comment is not None else "")
            break
    else:
        lines.insert(end, value)
    path.write_bytes(newline.join(lines).encode("utf-8"))


def load_common(folder: Path) -> str:
    """공통 지침서 본문. 파일이 없거나 비어 있으면 빈 문자열."""
    path = Path(folder) / COMMON_FILE
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="replace").lstrip("﻿").strip()
