"""디스코드 봇: 결과와 알림 보내기, 현황판, 승인 버튼과 답장, 슬래시 명령.

- 사용자에게 가는 메시지는 모두 카드(cards.py)로 보낸다.
- 명령과 버튼의 해석은 코드로 한다(AI를 거치지 않는다). 설정에 적힌 사용자 한 명의 것만 받는다.
- 버튼에는 실행 건 번호가 심겨 있어서 러너가 재시작된 뒤에도 응답한다.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from phone import approval
from . import cards
from . import store as st
from .cards import USER_STOP
from .config import Settings
from .executor import FINAL_SHOT, FINAL_TEXT
from phone.steplog import read_steps
from .store import Run

if TYPE_CHECKING:
    from .runner import Runner

log = logging.getLogger(__name__)

ENDED = "이미 종료된 실행 건입니다."
NOT_OWNER = "이 봇은 주인의 명령만 받습니다."

_BUTTONS = {
    "go": ("진행", discord.ButtonStyle.success),
    "redo": ("재시도", discord.ButtonStyle.primary),
    "stop": ("중단", discord.ButtonStyle.danger),
    "retry": ("재시도", discord.ButtonStyle.primary),  # 실패 알림의 재시도: 새 실행 건을 만든다
    "missed": ("오늘 놓친 건 다시 실행", discord.ButtonStyle.primary),  # 번호는 놓친 건 중 하나 (날짜를 아는 데 쓴다)
}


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
        self._board_file = settings.data_dir / "dashboard.json"
        self._log_file = settings.data_dir / "log_messages.json"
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
    async def result(self, *embeds: discord.Embed) -> None:
        """#결과: 멘션 없이, 알림 소리 없이."""
        channel = self.get_channel(self.s.result_channel_id)
        log.info("#결과: %s", " / ".join(e.title or "" for e in embeds))
        await channel.send(embeds=list(embeds), silent=True)  # type: ignore[union-attr]

    async def alert(self, embed: discord.Embed, shot: Path | None = None, view: discord.ui.View | None = None,
                    run_id: int | None = None) -> None:
        """#알림: 사용자 멘션. 멘션은 카드 밖에 있어야 알림이 울린다."""
        channel = self.get_channel(self.s.alert_channel_id)
        log.info("#알림: %s — %s", embed.title, (embed.description or "").replace("\n", " ")[:120])
        kwargs: dict = {"embed": embed}
        if shot is not None:
            kwargs["file"] = discord.File(shot, filename=cards.SHOT_NAME)
        if view is not None:
            kwargs["view"] = view
        message = await channel.send(f"<@{self.s.user_id}>", **kwargs)  # type: ignore[union-attr]
        if run_id is not None:
            self.runner.store.link_message(message.id, run_id)

    async def result_note(self, title: str, body: str = "", color: int = cards.BLUE) -> None:
        await self.result(cards.card(title, body, color))

    async def alert_note(self, title: str, body: str = "", color: int = cards.RED) -> None:
        await self.alert(cards.card(title, body, color))

    async def send_run_end(self, run: Run, retry: Run | None, run_dir: Path) -> None:
        shot = run_dir / FINAL_SHOT if (run_dir / FINAL_SHOT).exists() else None
        text_file = run_dir / FINAL_TEXT
        screen_text = text_file.read_text(encoding="utf-8") if text_file.exists() else None
        try:
            steps = len(read_steps(run_dir))
        except (OSError, json.JSONDecodeError):
            steps = 0
        quiet = (
            run.state in (st.SUCCESS, st.SKIPPED)
            or (run.state == st.FAILED and retry is not None)
            or (run.state == st.STOPPED and run.summary == USER_STOP)
        )
        embed = cards.run_end(run, retry, steps, shot is not None and not quiet, screen_text)
        if quiet:
            await self.result(embed)
        elif run.state == st.FAILED:
            await self.alert(embed, shot, _view(run.id, "retry"), run.id)
        else:
            await self.alert(embed, shot, None, run.id)

    async def send_missed(self, embed: discord.Embed, anchor_id: int | None) -> None:
        """러너가 꺼져 있던 동안 놓친 건의 요약. 오늘 놓친 건이 있으면 다시 실행 버튼을 단다."""
        await self.alert(embed, view=_view(anchor_id, "missed") if anchor_id is not None else None)

    async def send_approval(self, run: Run, request: approval.Request, run_dir: Path) -> None:
        shot = run_dir / request.screenshot if request.screenshot and (run_dir / request.screenshot).exists() else None
        embed = cards.approval_request(run, request, self.runner.approval_minutes(run.task), shot is not None)
        await self.alert(embed, shot, _view(run.id, "go", "redo", "stop"), run.id)

    # ── 현황판 ───────────────────────────────────────────────
    async def update_dashboard(self, embeds: list[discord.Embed], key: str = "message_id") -> None:
        """#현황 채널의 메시지를 계속 고쳐 쓴다. 러너가 재시작돼도 같은 메시지를 이어 쓴다.

        key로 메시지를 구분한다: 현황(message_id)과 지침서 목록(guides_message_id).
        """
        channel = self.get_channel(self.s.dashboard_channel_id)
        if channel is None:
            return
        ids: dict = {}
        if self._board_file.exists():
            try:
                ids = json.loads(self._board_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                ids = {}
        if ids.get(key):
            try:
                await channel.get_partial_message(ids[key]).edit(embeds=embeds)  # type: ignore[union-attr]
                return
            except discord.NotFound:
                pass  # 사용자가 지웠으면 새로 만든다
        message = await channel.send(embeds=embeds, silent=True)  # type: ignore[union-attr]
        ids[key] = message.id
        self._board_file.write_text(json.dumps(ids), encoding="utf-8")

    async def update_log(self, changed: dict[str, discord.Embed], devices: list[str]) -> None:
        """기록 채널: 기기마다 메시지 하나를 두고 계속 고쳐 쓴다. 목록에서 빠진 기기의 메시지는 지운다."""
        channel = self.get_channel(self.s.log_channel_id)
        if channel is None:
            return
        ids: dict[str, int] = {}
        if self._log_file.exists():
            try:
                ids = json.loads(self._log_file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                ids = {}
        for name in [n for n in ids if n not in devices]:
            try:
                await channel.get_partial_message(ids.pop(name)).delete()  # type: ignore[union-attr]
            except discord.HTTPException:
                pass
        for name in devices:  # 기기 목록 순서대로 만들어 채널에서도 같은 순서로 보이게 한다
            if name not in changed:
                continue
            if name in ids:
                try:
                    await channel.get_partial_message(ids[name]).edit(embed=changed[name])  # type: ignore[union-attr]
                    continue
                except discord.NotFound:
                    pass  # 사용자가 지웠으면 새로 만든다
            message = await channel.send(embed=changed[name], silent=True)  # type: ignore[union-attr]
            ids[name] = message.id
        self._log_file.write_text(json.dumps(ids, ensure_ascii=False), encoding="utf-8")

    # ── 버튼 ─────────────────────────────────────────────────
    async def on_button(self, interaction: discord.Interaction, action: str, run_id: int) -> None:
        if not self._allowed(interaction.user):
            await interaction.response.send_message(NOT_OWNER, ephemeral=True)
            return
        if action in ("retry", "missed"):
            text = self.runner.retry_failed(run_id) if action == "retry" else self.runner.retry_missed(run_id)
            await interaction.response.edit_message(view=None)
            await interaction.followup.send(embed=cards.card("재시도", text))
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
        message = interaction.message
        if message is not None and message.embeds:
            await interaction.response.edit_message(embed=cards.answered(message.embeds[0], _BUTTONS[action][0]), view=None)
        else:
            await interaction.response.edit_message(view=None)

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
        text = message.content.strip()
        if not self.runner.ex.answer(run.id, approval.Response(approval.TEXT, text)):
            await message.reply(ENDED if not run.open else "지금은 이 실행 건이 응답을 기다리고 있지 않습니다.")
            return
        await message.add_reaction("✅")
        try:
            original = await message.channel.fetch_message(ref.message_id)
            if original.embeds:
                await original.edit(embed=cards.answered(original.embeds[0], f"지시: {text}"), view=None)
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
            await interaction.response.send_message(NOT_OWNER, ephemeral=True)
            return True

        @self.tree.command(name="run", description="작업을 지금 실행합니다. 기기를 생략하면 대상 기기 전체")
        @app_commands.rename(task="작업", device="기기")
        @app_commands.autocomplete(task=tasks, device=devices)
        async def run(interaction: discord.Interaction, task: str, device: str | None = None):
            if not await refuse(interaction):
                await interaction.response.send_message(embed=cards.card(f"/run {task}", runner.run_now(task, device)))

        @self.tree.command(name="status", description="오늘 현황 표와 기기 연결 상태")
        async def status(interaction: discord.Interaction):
            if not await refuse(interaction):
                await interaction.response.send_message(embeds=runner.status_cards())

        @self.tree.command(name="stop", description="실행 중이거나 승인 대기 중인 실행 건을 중단합니다")
        @app_commands.rename(task="작업", device="기기")
        @app_commands.autocomplete(task=tasks, device=devices)
        async def stop(interaction: discord.Interaction, task: str, device: str):
            if not await refuse(interaction):
                await interaction.response.send_message(embed=cards.card(f"/stop {task}", runner.stop(task, device)))

        @self.tree.command(name="skip", description="오늘 남은 예정 건을 건너뜁니다. 기기를 생략하면 대상 기기 전체")
        @app_commands.rename(task="작업", device="기기")
        @app_commands.autocomplete(task=tasks, device=devices)
        async def skip(interaction: discord.Interaction, task: str, device: str | None = None):
            if not await refuse(interaction):
                await interaction.response.send_message(embed=cards.card(f"/skip {task}", runner.skip(task, device)))

        @self.tree.command(name="enable", description="작업의 자동 실행(일정)을 켭니다")
        @app_commands.rename(task="작업")
        @app_commands.autocomplete(task=tasks)
        async def enable(interaction: discord.Interaction, task: str):
            if not await refuse(interaction):
                await interaction.response.send_message(embed=cards.card(f"/enable {task}", runner.set_enabled(task, True)))

        @self.tree.command(name="disable", description="작업의 자동 실행(일정)을 끕니다. /run으로는 계속 실행할 수 있습니다")
        @app_commands.rename(task="작업")
        @app_commands.autocomplete(task=tasks)
        async def disable(interaction: discord.Interaction, task: str):
            if not await refuse(interaction):
                await interaction.response.send_message(embed=cards.card(f"/disable {task}", runner.set_enabled(task, False)))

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
            text = await runner.pair(name, pair_address, code, address)
            await interaction.followup.send(embed=cards.card(f"/pair {name}", text))
