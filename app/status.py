"""현황 계산. 현황판, /status, 일일 보고, 러너 시작 메시지가 모두 이 코드 하나로 만들어진다.

"일어난 일"이 아니라 "일어났어야 할 일" 기준이다. 지침서의 일정에서 그날의 예정 목록을 뽑고
기록과 대조해, 예정 시각이 지났는데 기록이 없으면 "실행 안 됨"으로 표시한다.

여기서는 무엇을 보여줄지만 정한다. 카드 모양은 cards.py가 만든다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from . import schedule
from . import store as st
from .guides import Guide
from .store import Run

GRACE = timedelta(minutes=2)  # 예정 시각에서 이만큼 지나도 기록이 없으면 "실행 안 됨"

# 예정 건 한 줄의 종류 (요약 숫자를 세는 데 쓴다)
OK, BAD, ACTIVE, PENDING, MISSED, SKIP = "성공", "실패", "진행 중", "남음", "실행 안 됨", "건너뜀"

# 기기의 지금 상태
IDLE, WORKING, QUEUED, ASKING, OFFLINE, UNKNOWN = "쉬는 중", "작업 중", "대기 중", "승인 대기", "연결 안 됨", "확인 중"
DEVICE_ICON = {IDLE: "🟢", WORKING: "🟡", QUEUED: "🟡", ASKING: "🟠", OFFLINE: "🔴", UNKNOWN: "⚪"}

_ICON = {
    st.SUCCESS: "✅",
    st.FAILED: "❌",
    st.STOPPED: "⏹",
    st.SKIPPED: "⏭",
    st.RUNNING: "▶",
    st.APPROVAL: "⏸",
    st.WAITING: "⏳",
}
_KIND = {st.SUCCESS: OK, st.FAILED: BAD, st.STOPPED: BAD, st.SKIPPED: SKIP}


@dataclass
class Row:
    """오늘의 예정 건(또는 수동 실행 건) 하나."""

    hm: str
    task: str
    device: str
    text: str
    kind: str
    manual: bool = False  # 예정에 없이 /run이나 재시도 버튼으로 실행한 건
    day: date | None = None


@dataclass
class DeviceView:
    name: str
    state: str
    doing: list[str] = field(default_factory=list)  # 지금 하고 있는 일, 기다리는 일

    @property
    def icon(self) -> str:
        return DEVICE_ICON[self.state]


def targets(guide: Guide, devices: list[str]) -> list[str]:
    return list(devices) if guide.devices == "all" else [d for d in guide.devices if d in devices]


def _hm(iso: str | None) -> str:
    return iso[11:16] if iso else ""


def _one(run: Run) -> str:
    icon = _ICON[run.state]
    if run.state == st.SUCCESS:
        return f"{icon} {_hm(run.ended_at)}"
    if run.failure == st.RUNNER_DOWN:  # 실행한 적이 없으므로 끝난 시각이 의미 없다
        return "⚠️ 실행 안 됨"
    if run.state == st.FAILED:
        return f"{icon} {_hm(run.ended_at)} 실패"
    if run.state == st.STOPPED:
        return f"{icon} {_hm(run.ended_at)} 중단"
    if run.state == st.SKIPPED:
        return f"{icon} 건너뜀"
    if run.state == st.WAITING:
        return f"{icon} {_hm(run.not_before)} 예정" if run.not_before else f"{icon} 대기 중"
    return f"{icon} {run.state}"


def _chain(runs: list[Run]) -> tuple[str, str]:
    """한 예정 건과 그 자동 재시도들을 한 줄로. (글, 종류)"""
    runs = sorted(runs, key=lambda r: r.attempt)
    last = runs[-1]
    kind = MISSED if last.failure == st.RUNNER_DOWN else _KIND.get(last.state, ACTIVE)
    return " → 재시도 ".join(_one(r) for r in runs), kind


def expected(day: date, guides: list[Guide], devices: list[str]) -> list[tuple[str, str, str]]:
    """그날 일어났어야 할 일: (작업, 기기, 예정 시각 HH:MM)의 목록."""
    out = []
    for g in guides:
        if g.enabled:
            for t in schedule.times_on(g.schedule, day):
                out.extend((g.name, d, t.strftime("%H:%M")) for d in targets(g, devices))
    return out


def rows(day: date, now: datetime, should: list[tuple[str, str, str]], runs: list[Run]) -> list[Row]:
    """예정 목록(should)과 그날의 기록(runs)을 대조한 결과."""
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

    out: list[Row] = []
    seen: set[tuple[str, str, str]] = set()
    for key in should:
        task, d, hm = key
        if key in seen:
            continue
        seen.add(key)
        t = datetime.combine(day, time(int(hm[:2]), int(hm[3:])), tzinfo=st.KST)
        if key in scheduled:
            out.append(Row(hm, task, d, *_chain(scheduled[key])))
        elif now > t + GRACE:
            out.append(Row(hm, task, d, "⚠️ 실행 안 됨", MISSED))
        else:
            out.append(Row(hm, task, d, f"⏳ {hm} 예정", PENDING))
    # 지침서가 바뀌거나 지워져 예정 목록에는 없지만 기록은 있는 건
    for key, chain in scheduled.items():
        if key not in seen:
            out.append(Row(key[2], key[0], key[1], *_chain(chain)))
    for chain in manual.values():
        first = chain[0]
        text, kind = _chain(chain)
        out.append(Row(_hm(first.created_at), first.task, first.device, text, kind, manual=True))
    for r in out:
        r.day = day
    out.sort(key=lambda r: (r.hm, r.task, r.device))
    return out


def counts(all_rows: list[Row]) -> dict[str, int]:
    return {k: sum(1 for r in all_rows if r.kind == k) for k in (OK, BAD, ACTIVE, PENDING, MISSED, SKIP)}


def device_views(
    devices: list[str],
    connected: dict[str, bool | None],
    open_runs: list[Run],
    progress: dict[int, tuple[int, str]],
) -> list[DeviceView]:
    """기기별로 지금 무엇을 하고 있는지. progress는 실행 중인 건의 (스텝 수, 마지막 스텝의 이유)."""
    views = []
    for name in devices:
        mine = sorted((r for r in open_runs if r.device == name), key=lambda r: r.id)
        states = {r.state for r in mine}
        if connected.get(name) is False:
            state = OFFLINE
        elif st.APPROVAL in states:
            state = ASKING
        elif st.RUNNING in states:
            state = WORKING
        elif mine:
            state = QUEUED
        else:
            state = UNKNOWN if connected.get(name) is None else IDLE
        view = DeviceView(name, state)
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
            view.doing.append(line)
        views.append(view)
    return views
