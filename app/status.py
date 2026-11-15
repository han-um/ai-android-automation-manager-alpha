"""현황 표. 일일 보고, /status, 러너 시작 메시지가 모두 이 코드 하나로 만들어진다.

"일어난 일"이 아니라 "일어났어야 할 일" 기준이다. 지침서의 일정에서 그날의 예정 목록을 뽑고
기록과 대조해, 예정 시각이 지났는데 기록이 없으면 "실행 안 됨"으로 표시한다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from . import schedule
from . import store as st
from .guides import Guide
from .store import Run

GRACE = timedelta(minutes=2)  # 예정 시각에서 이만큼 지나도 기록이 없으면 "실행 안 됨"

_ICON = {
    st.SUCCESS: "✅",
    st.FAILED: "❌",
    st.STOPPED: "⏹",
    st.SKIPPED: "⏭",
    st.RUNNING: "▶",
    st.APPROVAL: "⏸",
    st.WAITING: "⏳",
}


def targets(guide: Guide, devices: list[str]) -> list[str]:
    return list(devices) if guide.devices == "all" else [d for d in guide.devices if d in devices]


def _hm(iso: str | None) -> str:
    return iso[11:16] if iso else ""


def _one(run: Run) -> str:
    icon = _ICON[run.state]
    if run.state == st.SUCCESS:
        return f"{icon} {_hm(run.ended_at)}"
    if run.state == st.FAILED:
        return f"{icon} {_hm(run.ended_at)} 실패"
    if run.state == st.STOPPED:
        return f"{icon} {_hm(run.ended_at)} 중단"
    if run.state == st.SKIPPED:
        return f"{icon} 건너뜀"
    if run.state == st.WAITING:
        return f"{icon} {_hm(run.not_before)} 예정" if run.not_before else f"{icon} 대기 중"
    return f"{icon} {run.state}"


def _chain(runs: list[Run]) -> str:
    """한 예정 건과 그 자동 재시도들을 한 줄로."""
    runs = sorted(runs, key=lambda r: r.attempt)
    return " → 재시도 ".join(_one(r) for r in runs)


def build(day: date, now: datetime, guides: list[Guide], devices: list[str], runs: list[Run]) -> str:
    scheduled: dict[tuple[str, str, str], list[Run]] = {}
    manual: dict[int, list[Run]] = {}  # 첫 실행 건 id -> 재시도 포함 묶음
    root: dict[int, int] = {}
    for r in sorted(runs, key=lambda r: r.id):
        if r.scheduled is not None:
            scheduled.setdefault((r.task, r.device, r.scheduled), []).append(r)
        else:
            first = root.get(r.retry_of, r.id) if r.retry_of else r.id
            root[r.id] = first
            manual.setdefault(first, []).append(r)

    rows: list[tuple[str, str, str]] = []  # (정렬용 시각, 이름, 내용)
    seen: set[tuple[str, str, str]] = set()
    for g in guides:
        if not g.enabled:
            continue
        for t in schedule.times_on(g.schedule, day):
            hm = t.strftime("%H:%M")
            for d in targets(g, devices):
                key = (g.name, d, hm)
                seen.add(key)
                if key in scheduled:
                    text = _chain(scheduled[key])
                elif now > t + GRACE:
                    text = "⚠️ 실행 안 됨"
                else:
                    text = f"⏳ {hm} 예정"
                rows.append((hm, f"{g.name}/{d}", text))
    # 지침서가 바뀌거나 지워져 예정 목록에는 없지만 기록은 있는 건
    for key, chain in scheduled.items():
        if key not in seen:
            rows.append((key[2], f"{key[0]}/{key[1]}", _chain(chain)))
    for chain in manual.values():
        first = chain[0]
        rows.append((_hm(first.created_at), f"{first.task}/{first.device}", _chain(chain) + " (수동)"))

    if not rows:
        return "(오늘 예정된 실행 건이 없습니다)"
    rows.sort(key=lambda r: (r[0], r[1]))
    width = max(_width(name) for _, name, _ in rows)
    lines = [f"{name}{' ' * (width - _width(name))}  {text}" for _, name, text in rows]
    return "```\n" + "\n".join(lines) + "\n```"


def title(day: date) -> str:
    return f"📋 {day.month}/{day.day} 현황"


def _width(s: str) -> int:
    """고정폭 글꼴에서 한글은 두 칸을 차지한다."""
    return sum(2 if ord(c) > 0x1100 else 1 for c in s)


def device_cards(
    devices: list[str],
    states: dict[str, bool | None],
    open_runs: list[Run],
    progress: dict[int, tuple[int, str]],
) -> list[tuple[str, str]]:
    """기기별로 지금 무엇을 하고 있는지. (제목, 내용)의 목록.

    progress는 실행 중인 건의 (지금까지의 스텝 수, 마지막 스텝의 이유).
    """
    icon = {True: "🟢", False: "🔴", None: "⚪"}
    cards = []
    for name in devices:
        mine = sorted((r for r in open_runs if r.device == name), key=lambda r: r.id)
        lines = []
        for r in mine:
            again = " (재시도)" if r.attempt > 1 else ""
            if r.state == st.RUNNING:
                n, reason = progress.get(r.id, (0, ""))
                line = f"▶ **{r.task}**{again} 실행 중 · {_hm(r.started_at)}부터 · {n}스텝째"
                if reason:
                    line += f"\n└ {reason[:80]}"
            elif r.state == st.APPROVAL:
                line = f"⏸ **{r.task}**{again} 승인을 기다리는 중"
            elif r.not_before and datetime.fromisoformat(r.not_before) > st.now():
                line = f"⏳ **{r.task}** 재시도 {_hm(r.not_before)} 예정"
            else:
                line = f"⏳ **{r.task}**{again} 차례를 기다리는 중"
            lines.append(line)
        if not lines:
            lines.append("연결 안 됨" if states.get(name) is False else "쉬는 중")
        cards.append((f"{icon[states.get(name)]} {name}", "\n".join(lines)))
    return cards
