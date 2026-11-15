"""일정 표기(분 시 일 월 요일) 계산. 시각은 모두 한국 시간이다."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from croniter import croniter

from .store import KST


def check(expr: str) -> str | None:
    """표기가 올바르면 None, 아니면 사용자에게 보여줄 이유."""
    if len(expr.split()) != 5:
        return f'일정 `{expr}`은 "분 시 일 월 요일" 다섯 칸이어야 합니다. 예: "7 9 * * *" (매일 09:07)'
    if not croniter.is_valid(expr):
        return f'일정 `{expr}`을 이해할 수 없습니다. 예: "7 9 * * *" (매일 09:07)'
    return None


def times_on(expr: str, day: date) -> list[datetime]:
    """그날(한국 날짜)의 예정 시각들."""
    start = datetime.combine(day, time(0, 0), tzinfo=KST)
    end = start + timedelta(days=1)
    it = croniter(expr, start - timedelta(seconds=1))
    out: list[datetime] = []
    while True:
        t = it.get_next(datetime)
        if t >= end:
            return out
        out.append(t)


def next_time(expr: str, after: datetime) -> datetime:
    return croniter(expr, after).get_next(datetime)


_DAYS = "일월화수목금토"


def _numbers(field: str, low: int, high: int) -> list[int] | None:
    """`1,3-5` 같은 칸을 숫자 목록으로. 그 밖의 모양이면 None."""
    out: list[int] = []
    for part in field.split(","):
        a, _, b = part.partition("-")
        if not a.isdigit() or (b and not b.isdigit()):
            return None
        out.extend(range(int(a), int(b or a) + 1))
    return out if out and all(low <= n <= high for n in out) else None


def describe(expr: str) -> str:
    """일정 표기를 사람이 읽는 말로. 흔한 모양만 풀어 쓰고, 나머지는 표기를 그대로 보여준다."""
    parts = expr.split()
    if len(parts) != 5:
        return f"`{expr}`"
    minute, hour, dom, month, dow = parts
    raw = f"`{expr}`"

    # 언제(시각)
    mins, hours = _numbers(minute, 0, 59), _numbers(hour, 0, 23)
    if mins and len(mins) == 1 and hours:
        at = ", ".join(f"{h:02d}:{mins[0]:02d}" for h in hours)
    elif mins and len(mins) == 1 and hour.startswith("*/") and hour[2:].isdigit():
        at = f"{hour[2:]}시간마다" + ("" if mins[0] == 0 else f" ({mins[0]}분)")
    elif mins and len(mins) == 1 and hour == "*":
        at = "매시 정각" if mins[0] == 0 else f"매시 {mins[0]}분"
    elif minute.startswith("*/") and minute[2:].isdigit() and hour == "*":
        at = f"{minute[2:]}분마다"
    else:
        return raw

    # 어느 날
    if month != "*":
        return raw
    if dom == "*" and dow == "*":
        if "마다" in at or at.startswith("매시"):  # "매일 6시간마다"는 어색하다
            return at
        day = "매일"
    elif dom == "*":
        days = _numbers(dow.replace("7", "0"), 0, 6)
        if days is None:
            return raw
        chosen = sorted(set(days))
        if chosen == [1, 2, 3, 4, 5]:
            day = "평일"
        elif chosen == [0, 6]:
            day = "주말"
        else:
            day = "매주 " + "·".join(_DAYS[d] for d in sorted(chosen, key=lambda d: (d - 1) % 7))
    elif dow == "*":
        dates = _numbers(dom, 1, 31)
        if dates is None:
            return raw
        day = "매달 " + ", ".join(f"{d}일" for d in dates)
    else:
        return raw
    return f"{day} {at}"
