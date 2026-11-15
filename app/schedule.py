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
