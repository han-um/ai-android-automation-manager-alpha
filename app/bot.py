"""디스코드 봇: 결과와 알림 보내기, 승인 버튼과 답장, 슬래시 명령.

명령과 버튼의 해석은 모두 코드로 한다(AI를 거치지 않는다). 설정에 적힌 사용자 한 명의 것만 받는다.
버튼에는 실행 건 번호가 심겨 있어서 러너가 재시작된 뒤에도 응답한다.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from . import approval
from . import store as st
from .config import Settings
from .executor import FINAL_SHOT, FINAL_TEXT
from .store import Run

if TYPE_CHECKING:
    from .runner import Runner

log = logging.getLogger(__name__)

LIMIT = 1900  # 디스코드 메시지 길이 제한(2000)보다 조금 작게
USER_STOP = "사용자가 중단했습니다."
ENDED = "이미 종료된 실행 건입니다."

_BUTTONS = {
    "go": ("진행", discord.ButtonStyle.success),
    "redo": ("재시도", discord.ButtonStyle.primary),
    "stop": ("중단", discord.ButtonStyle.danger),
    "retry": ("재시도", discord.ButtonStyle.primary),  # 실패 알림의 재시도: 새 실행 건을 만든다
}


def clip(text: str, limit: int = LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class RunButton(discord.ui.DynamicItem[discord.ui.Button], template=r"aam:(?P<action>[a-z]+):(?P<run>\d+)"):
    def __init__(self, action: str, run_id: int):
        label, style = _BUTTONS[action]
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"aam:{action}:{run_id}"))
        self.action, self.run_id = action, run_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item, match: re.Match):
        return cls(match["action"], int(match["run"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.on_button(interaction, self.action, self.run_id)  # type: ignore[attr-defined]


def _view(run_id: int, *actions: str) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for a in actions:
        view.add_item(RunButton(a, run_id))
    return view


class Bot(discord.Client):
    def __init__(self, settings: Settings, runner: "Runner"):
        intents = discord.Intents.default()
        intents.message_content = True  # 답장으로 쓴 글을 읽는 데 필요
        super().__init__(intents=intents)
        self.s = settings
        self.runner = runner
        self.tree = app_commands.CommandTree(self)
        self._started = False
        self._register_commands()

    # ── 연결 ─────────────────────────────────────────────────
    async def setup_hook(self) -> None:
        self.add_dynamic_items(RunButton)

    async def on_ready(self) -> None:
        if self._started:  # 연결이 끊겼다 다시 붙을 때도 불린다
            return
        self._started = True
        channel = self.get_channel(self.s.result_channel_id)
        if channel is not None:
            self.tree.copy_global_to(guild=channel.guild)
            await self.tree.sync(guild=channel.guild)
        await self.runner.on_ready()

    def _allowed(self, user: discord.abc.User) -> bool:
        return user.id == self.s.user_id

    # ── 보내기 ───────────────────────────────────────────────
    async def result(self, text: str) -> None:
        """#결과: 멘션 없이, 알림 소리 없이."""
        channel = self.get_channel(self.s.result_channel_id)
        await channel.send(clip(text), silent=True)  # type: ignore[union-attr]

    async def alert(self, text: str, file: Path | None = None, view: discord.ui.View | None = None,
                    run_id: int | None = None) -> None:
        """#알림: 사용자 멘션."""
        channel = self.get_channel(self.s.alert_channel_id)
        kwargs: dict = {}
        if file is not None and file.exists():
            kwargs["file"] = discord.File(file)
        if view is not None:
            kwargs["view"] = view
        message = await channel.send(clip(f"<@{self.s.user_id}> {text}"), **kwargs)  # type: ignore[union-attr]
        if run_id is not None:
            self.runner.store.link_message(message.id, run_id)

    @staticmethod
    def _capture(run_dir: Path, shot: str | None, screen_text: str | None) -> tuple[Path | None, str]:
        """(첨부할 캡처, 캡처를 보낼 수 없을 때 붙일 화면 글자)"""
        if shot and (run_dir / shot).exists():
            return run_dir / shot, ""
        if screen_text:
            return None, "\n캡처를 찍을 수 없는 화면입니다. 화면에 보이는 글자:\n```\n" + clip(screen_text, 900) + "\n```"
        return None, ""

    async def send_run_end(self, run: Run, retry: Run | None, run_dir: Path) -> None:
        if run.state == st.SUCCESS:
            again = " (재시도 후 성공)" if run.attempt > 1 else ""
            await self.result(f"✅ {run.label}{again} — {run.summary}")
            return
        if run.state == st.FAILED and retry is not None:
            when = (retry.not_before or "")[11:16]
            await self.result(f"❌ {run.label} 실패 — {run.summary} · {when}에 자동 재시도")
            return
        if run.state == st.STOPPED and run.summary == USER_STOP:
            await self.result(f"⏹ {run.label} 중단 — {run.summary}")
            return

        final_text = (run_dir / FINAL_TEXT).read_text(encoding="utf-8") if (run_dir / FINAL_TEXT).exists() else None
        file, extra = self._capture(run_dir, FINAL_SHOT, final_text)
        if run.state == st.FAILED:
            notes = []
            if run.attempt > 1:
                notes.append(f"재시도 {run.attempt - 1}회 후")
            if run.failure:
                notes.append(run.failure)
            if run.approved:
                notes.append("승인이 있었던 실행 건이라 자동 재시도하지 않음")
            tail = f" ({', '.join(notes)})" if notes else ""
            text = f"❌ {run.label} 실패: {run.summary}{tail}"
            await self.alert(clip(text, 900) + extra, file, _view(run.id, "retry"), run.id)
        else:
            await self.alert(clip(f"⏹ {run.label} 중단: {run.summary}", 900) + extra, file, None, run.id)

    async def send_approval(self, run: Run, request: approval.Request, run_dir: Path) -> None:
        file, extra = self._capture(run_dir, request.screenshot, request.screen_text)
        minutes = self.runner.approval_minutes(run.task)
        text = (
            f"⏸ {run.label} 승인 요청: {request.question}\n"
            f"버튼을 누르거나, 이 메시지에 답장으로 지시를 써 주세요. {minutes:g}분 동안 응답이 없으면 중단합니다."
        )
        await self.alert(clip(text, 900) + extra, file, _view(run.id, "go", "redo", "stop"), run.id)

    # ── 버튼 ─────────────────────────────────────────────────
    async def on_button(self, interaction: discord.Interaction, action: str, run_id: int) -> None:
        if not self._allowed(interaction.user):
            await interaction.response.send_message("이 봇은 주인의 명령만 받습니다.", ephemeral=True)
            return
        if action == "retry":
            text = self.runner.retry_failed(run_id)
            await interaction.response.edit_message(view=None)
            await interaction.followup.send(text)
            return
        run = self.runner.store.get(run_id)
        if run is None or not run.open or not self.runner.ex.awaiting(run_id):
            await interaction.response.edit_message(view=None)
            await interaction.followup.send(ENDED, ephemeral=True)
            return
        if action == "go":
            self.runner.ex.answer(run_id, approval.Response(approval.PROCEED))
        elif action == "redo":
            self.runner.ex.answer(run_id, approval.Response(approval.RETRY))
        else:
            self.runner.ex.stop(run_id, USER_STOP)
        label = _BUTTONS[action][0]
        content = (interaction.message.content if interaction.message else "") + f"\n→ **{label}** ({st.now():%H:%M})"
        await interaction.response.edit_message(content=clip(content, 2000), view=None)

    # ── 답장 ─────────────────────────────────────────────────
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not self._allowed(message.author):
            return
        ref = message.reference
        if ref is None or ref.message_id is None or not message.content.strip():
            return
        run = self.runner.store.run_for_message(ref.message_id)
        if run is None:
            return
        if not self.runner.ex.answer(run.id, approval.Response(approval.TEXT, message.content.strip())):
            await message.reply(ENDED if not run.open else "지금은 이 실행 건이 응답을 기다리고 있지 않습니다.")
            return
        await message.add_reaction("✅")
        try:
            original = await message.channel.fetch_message(ref.message_id)
            await original.edit(content=clip(original.content + f"\n→ **지시 전달** ({st.now():%H:%M})", 2000), view=None)
        except discord.HTTPException:
            log.warning("승인 메시지 수정 실패", exc_info=True)

    # ── 슬래시 명령 ──────────────────────────────────────────
    def _register_commands(self) -> None:
        runner = self.runner

        async def tasks(_i: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
            return [app_commands.Choice(name=n, value=n) for n in runner.task_names() if current in n][:25]

        async def devices(_i: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
            return [app_commands.Choice(name=n, value=n) for n in runner.device_names() if current in n][:25]

        async def refuse(interaction: discord.Interaction) -> bool:
            if self._allowed(interaction.user):
                return False
            await interaction.response.send_message("이 봇은 주인의 명령만 받습니다.", ephemeral=True)
            return True

        @self.tree.command(name="run", description="작업을 지금 실행합니다. 기기를 생략하면 대상 기기 전체")
        @app_commands.rename(task="작업", device="기기")
        @app_commands.autocomplete(task=tasks, device=devices)
        async def run(interaction: discord.Interaction, task: str, device: str | None = None):
            if not await refuse(interaction):
                await interaction.response.send_message(clip(runner.run_now(task, device)))

        @self.tree.command(name="status", description="오늘 현황 표와 기기 연결 상태")
        async def status(interaction: discord.Interaction):
            if not await refuse(interaction):
                await interaction.response.send_message(clip(runner.status_text()))

        @self.tree.command(name="stop", description="실행 중이거나 승인 대기 중인 실행 건을 중단합니다")
        @app_commands.rename(task="작업", device="기기")
        @app_commands.autocomplete(task=tasks, device=devices)
        async def stop(interaction: discord.Interaction, task: str, device: str):
            if not await refuse(interaction):
                await interaction.response.send_message(clip(runner.stop(task, device)))

        @self.tree.command(name="skip", description="오늘 남은 예정 건을 건너뜁니다. 기기를 생략하면 대상 기기 전체")
        @app_commands.rename(task="작업", device="기기")
        @app_commands.autocomplete(task=tasks, device=devices)
        async def skip(interaction: discord.Interaction, task: str, device: str | None = None):
            if not await refuse(interaction):
                await interaction.response.send_message(clip(runner.skip(task, device)))

        @self.tree.command(name="pair", description="새 기기를 페어링해 기기 목록에 등록합니다")
        @app_commands.rename(name="이름", pair_address="페어링주소", code="페어링코드", address="연결주소")
        @app_commands.describe(
            name="이 기기를 부를 이름 (예: s23)",
            pair_address="'페어링 코드로 기기 페어링' 창에 보이는 IP 주소와 포트",
            code="같은 창에 보이는 6자리 코드",
            address="무선 디버깅 화면 위쪽에 보이는 IP 주소와 포트",
        )
        async def pair(interaction: discord.Interaction, name: str, pair_address: str, code: str, address: str):
            if await refuse(interaction):
                return
            await interaction.response.defer()
            await interaction.followup.send(clip(await runner.pair(name, pair_address, code, address)))
