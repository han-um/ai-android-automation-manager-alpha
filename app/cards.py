"""사용자에게 보내는 메시지의 모양. 모든 메시지는 카드(디스코드 임베드) 하나 이상으로 보낸다.

여기서는 모양만 만든다. 어느 채널로 보낼지, 멘션할지는 bot.py가 정한다.
"""
from __future__ import annotations

from datetime import date, datetime

import discord

from . import approval, status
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
MAX_DEVICE_CARDS = 8  # 메시지 하나에 카드는 10장까지. 요약 한 장과 '그 밖' 한 장을 뺀 수


def _today(rows: list[status.Row]) -> str:
    """기기 하나의 오늘 예정과 결과."""
    lines = []
    for r in rows:
        text = "⏳ 예정" if r.kind == status.PENDING else r.text
        lines.append(f"`{r.hm}` **{r.task}**  {text}")
    while len("\n".join(lines)) > 950 and len(lines) > 1:  # 칸 하나에 들어가는 글자 수 제한
        lines.pop(0)
    hidden = len(rows) - len(lines)
    return (f"(앞의 {hidden}건 생략)\n" if hidden else "") + "\n".join(lines)


def status_cards(day: date, rows: list[status.Row], devices: list[status.DeviceView],
                 updated: datetime | None = None, heading: str | None = None) -> list[discord.Embed]:
    """현황 카드: 요약 한 장과 기기마다 한 장. 현황판, /status, 일일 보고, 시작 메시지가 같이 쓴다."""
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

    def fill(embed: discord.Embed, view: status.DeviceView, as_field: bool) -> None:
        mine = [r for r in rows if r.device == view.name]
        today = _today(mine) if mine else "오늘 예정 없음"
        if as_field:
            doing = "\n".join(view.doing)
            _field(embed, f"{view.icon} {view.name} · {view.state}", (doing + "\n" if doing else "") + today)
        else:
            embed.description = clip("\n".join(view.doing), 1500) or None
            _field(embed, "오늘", today)

    for view in devices[:MAX_DEVICE_CARDS]:
        embed = card(f"{view.icon} {view.name} · {view.state}", color=_DEVICE_COLOR[view.state])
        fill(embed, view, as_field=False)
        out.append(embed)

    known = {v.name for v in devices}
    orphans = [r for r in rows if r.device not in known]  # 기기 목록에서 빠진 기기의 기록
    if len(devices) > MAX_DEVICE_CARDS or orphans:
        rest = card("그 밖", color=GREY)
        for view in devices[MAX_DEVICE_CARDS:][:20]:
            fill(rest, view, as_field=True)
        if orphans:
            _field(rest, "기기 목록에 없는 기기", "\n".join(f"`{r.hm}` **{r.task}/{r.device}**  {r.text}" for r in orphans))
        out.append(rest)
    return out
