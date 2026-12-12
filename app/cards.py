"""사용자에게 보내는 메시지의 모양. 모든 메시지는 카드(디스코드 임베드) 하나 이상으로 보낸다.

여기서는 모양만 만든다. 어느 채널로 보낼지, 멘션할지는 bot.py가 정한다.
"""
from __future__ import annotations

from datetime import date, datetime

import discord

from phone import approval
from . import schedule, status
from . import store as st
from .store import Run

GREEN = 0x2ECC71
RED = 0xE74C3C
ORANGE = 0xE67E22
YELLOW = 0xF1C40F
GREY = 0x95A5A6
BLUE = 0x3498DB

USER_STOP = "사용자가 중단했습니다."
SHOT_NAME = "screen.jpg"  # 카드 안에 넣는 캡처의 첨부 이름


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def card(title: str, body: str = "", color: int = BLUE, footer: str | None = None) -> discord.Embed:
    embed = discord.Embed(title=clip(title, 250), description=clip(body, 3900) or None, color=color)
    if footer:
        embed.set_footer(text=clip(footer, 500))
    return embed


def _field(embed: discord.Embed, name: str, value: str, inline: bool = False) -> None:
    if value and value.strip():
        embed.add_field(name=name, value=clip(value, 1000), inline=inline)


MISSED_LINES = 15  # 놓친 건 알림에 나열할 최대 줄 수


def _span(a: datetime, b: datetime) -> str:
    minutes = int((b - a).total_seconds() // 60)
    days, hours, mins = minutes // 1440, minutes % 1440 // 60, minutes % 60
    parts = [f"{days}일" if days else "", f"{hours}시간" if hours else "", f"{mins}분" if mins or minutes < 60 else ""]
    return " ".join(p for p in parts if p)


def missed(since: datetime, now: datetime, runs: list[Run], again: list[Run]) -> discord.Embed:
    """러너가 꺼져 있던 동안 놓친 건의 요약. again은 버튼을 누르면 다시 실행할 오늘의 건."""
    embed = card(
        f"⚠️ 러너가 꺼져 있던 동안 놓친 실행 {len(runs)}건",
        f"꺼져 있던 시간: {since:%m/%d %H:%M} ~ {now:%m/%d %H:%M} ({_span(since, now)})\n"
        "모두 실행하지 못한 것으로 기록했습니다.",
        ORANGE,
    )
    lines = [f"{r.date[5:7]}/{r.date[8:10]} {r.scheduled}  {r.task} / {r.device}" for r in runs]
    if len(lines) > MISSED_LINES:
        lines = lines[:MISSED_LINES] + [f"… 외 {len(runs) - MISSED_LINES}건"]
    _field(embed, "놓친 건", "\n".join(lines))
    if again:
        _field(embed, "버튼을 누르면 다시 실행할 건 (오늘 것만)",
               "\n".join(f"{r.scheduled}  {r.task} / {r.device}" for r in again[:MISSED_LINES]))
    else:
        _field(embed, "다시 실행", "오늘 놓친 건이 없어 다시 실행할 것이 없습니다. 필요하면 `/run`을 써 주세요.")
    return embed


def _took(run: Run) -> str:
    if not run.started_at or not run.ended_at:
        return ""
    seconds = (datetime.fromisoformat(run.ended_at) - datetime.fromisoformat(run.started_at)).total_seconds()
    return f"{seconds // 60:.0f}분 {seconds % 60:.0f}초" if seconds >= 60 else f"{seconds:.0f}초"


def _when(run: Run) -> str:
    return f"{run.scheduled} 예정" if run.scheduled else "수동 실행"


def _screen(embed: discord.Embed, has_shot: bool, screen_text: str | None) -> None:
    """캡처가 있으면 카드 안에 넣고, 찍을 수 없는 화면이면 대신 화면 글자를 넣는다."""
    if has_shot:
        embed.set_image(url=f"attachment://{SHOT_NAME}")
    elif screen_text:
        _field(embed, "화면 (캡처할 수 없는 화면이라 글자로 대신함)", "```\n" + clip(screen_text, 900) + "\n```")


def run_end(run: Run, retry: Run | None, steps: int, has_shot: bool, screen_text: str | None) -> discord.Embed:
    """실행 건이 끝났을 때의 카드."""
    footer = " · ".join(p for p in (_when(run), _took(run), f"{steps}스텝" if steps else "") if p)
    if run.state == st.SUCCESS:
        title = f"✅ {run.label}" + (" · 재시도 후 성공" if run.attempt > 1 else "")
        embed = card(title, run.summary, GREEN, footer)
        _field(embed, "근거", run.evidence)
        return embed
    if run.state == st.SKIPPED:
        return card(f"⏭ {run.label} 건너뜀", f"{run.scheduled} 예정 건을 건너뛰었습니다.", GREY)
    if run.state == st.STOPPED:
        embed = card(f"⏹ {run.label} 중단", run.summary, GREY, footer)
        if run.summary != USER_STOP:
            _screen(embed, has_shot, screen_text)
        return embed

    embed = card(f"❌ {run.label} 실패", run.summary, RED, footer)
    if run.failure:
        _field(embed, "실패 종류", run.failure, inline=True)
    if run.attempt > 1:
        _field(embed, "시도", f"재시도 {run.attempt - 1}회 후", inline=True)
    if retry is not None:
        _field(embed, "다음", f"{(retry.not_before or '')[11:16]}에 자동 재시도", inline=True)
        return embed
    if run.approved:
        _field(embed, "자동 재시도 안 함", "승인이 있었던 실행 건입니다. 승인된 동작이 이미 실행됐을 수 있습니다.")
    _field(embed, "근거", run.evidence)
    _screen(embed, has_shot, screen_text)
    return embed


def approval_request(run: Run, request: approval.Request, minutes: float, has_shot: bool) -> discord.Embed:
    embed = card(f"⏸ {run.label} 승인 요청", request.question, ORANGE,
                 f"{minutes:g}분 동안 응답이 없으면 이 실행 건만 중단합니다")
    _field(embed, "응답 방법", "버튼을 누르거나, 이 메시지에 **답장**으로 지시를 써 주세요.")
    _screen(embed, has_shot, request.screen_text)
    return embed


def answered(embed: discord.Embed, answer: str) -> discord.Embed:
    """응답이 끝난 승인 요청 카드: 회색으로 바꾸고 무엇을 골랐는지 적는다."""
    embed.color = GREY
    embed.set_footer(text=None)
    for i, f in enumerate(embed.fields):
        if f.name == "응답 방법":
            embed.set_field_at(i, name="응답", value=f"**{clip(answer, 900)}** · {st.now():%H:%M}", inline=False)
            return embed
    _field(embed, "응답", f"**{clip(answer, 900)}** · {st.now():%H:%M}")
    return embed


_DEVICE_COLOR = {
    status.IDLE: GREEN,
    status.WORKING: YELLOW,
    status.QUEUED: YELLOW,
    status.ASKING: ORANGE,
    status.OFFLINE: RED,
    status.UNKNOWN: GREY,
}
_LEGEND = "🟢 쉬는 중  🟡 작업 중  🟠 승인 대기  🔴 연결 안 됨"
MAX_DEVICE_CARDS = 8  # 메시지 하나에 카드는 10장까지. 요약 한 장과 '그 밖의 기기' 한 장을 뺀 수


def _lines(rows: list[status.Row], with_date: bool, limit: int) -> str:
    """예정 건을 한 줄씩. 너무 길면 오래된 줄부터 뺀다."""
    lines = []
    for r in rows:
        when = f"{r.day.month}/{r.day.day} {r.hm}" if with_date else r.hm
        text = "⏳ 예정" if r.kind == status.PENDING else r.text
        lines.append(f"`{when}` **{r.task}**{' (수동)' if r.manual else ''}  {text}")
    while len("\n".join(lines)) > limit and len(lines) > 1:
        lines.pop(0)
    hidden = len(rows) - len(lines)
    return (f"(앞의 {hidden}건 생략)\n" if hidden else "") + "\n".join(lines)


def status_cards(day: date, rows: list[status.Row], devices: list[status.DeviceView],
                 updated: datetime | None = None, heading: str | None = None,
                 with_today: bool = True) -> list[discord.Embed]:
    """현황 카드: 요약 한 장과 기기마다 한 장.

    현황판, /status, 일일 보고, 시작 메시지가 같이 쓴다. 현황판은 지금 하는 일만 보여주고(with_today=False),
    나머지는 그 기기의 오늘 예정과 결과도 함께 보여준다.
    """
    n = status.counts(rows)
    summary = card(heading or f"📋 {day.month}/{day.day} 현황", color=BLUE)
    for label, key in (("✅ 성공", status.OK), ("❌ 실패·중단", status.BAD), ("▶ 진행 중", status.ACTIVE),
                       ("⏳ 남음", status.PENDING), ("⚠️ 실행 안 됨", status.MISSED), ("⏭ 건너뜀", status.SKIP)):
        summary.add_field(name=label, value=f"**{n[key]}**", inline=True)
    foot = _LEGEND
    if updated:
        foot += f"\n갱신 {updated:%H:%M:%S} · 이 시각이 멈춰 있으면 러너가 멈춘 것입니다"
    summary.set_footer(text=foot)
    if not devices:
        summary.description = "등록된 기기가 없습니다."
    out = [summary]

    def today(view: status.DeviceView) -> str:
        mine = [r for r in rows if r.device == view.name]
        return _lines(mine, False, 950) if mine else "오늘 예정 없음"

    for view in devices[:MAX_DEVICE_CARDS]:
        embed = card(f"{view.icon} {view.name} · {view.state}", "\n".join(view.doing), _DEVICE_COLOR[view.state])
        if with_today:
            _field(embed, "오늘", today(view))
        out.append(embed)
    if len(devices) > MAX_DEVICE_CARDS:
        rest = card("그 밖의 기기", color=GREY)
        for view in devices[MAX_DEVICE_CARDS:][:24]:
            text = "\n".join(view.doing + ([today(view)] if with_today else []))
            _field(rest, f"{view.icon} {view.name} · {view.state}", text or "—")
        out.append(rest)
    return out


def guide_list(guides: list, devices: list[str], now: datetime) -> discord.Embed:
    """현황판의 두 번째 메시지: 켜져 있는 지침서와 그 대상 기기, 반복 주기."""
    on = sorted((g for g in guides if g.enabled), key=lambda g: schedule.next_time(g.schedule, now))
    off = sorted(g.name for g in guides if not g.enabled)
    embed = card(f"🗂 켜져 있는 지침서 · {len(on)}개", "" if on else "켜져 있는 지침서가 없습니다.", BLUE if on else GREY)
    for g in on[:24]:
        targets = status.targets(g, devices)
        nxt = schedule.next_time(g.schedule, now)
        when = "오늘" if nxt.date() == now.date() else f"{nxt.month}/{nxt.day}"
        embed.add_field(
            name=clip(g.name, 250),
            value=clip(
                f"🔁 {schedule.describe(g.schedule)}\n"
                f"📱 {', '.join(targets) if targets else '(대상 기기 없음)'}\n"
                f"⏭ 다음 {when} {nxt:%H:%M}",
                1000,
            ),
            inline=True,
        )
    if len(on) > 24:
        _field(embed, "그 밖", ", ".join(g.name for g in on[24:]))
    if off:
        embed.set_footer(text=clip("꺼져 있음: " + ", ".join(off), 1000))
    return embed


def device_log(name: str, rows: list[status.Row], days: int) -> discord.Embed:
    """기록 채널의 기기 카드: 그 기기의 최근 며칠 기록. 오래된 것이 위, 최근 것이 아래."""
    body = _lines(rows, True, 3900) if rows else "기록이 없습니다."
    return card(f"📜 {name} · 최근 {days}일 기록", body, BLUE if rows else GREY)
