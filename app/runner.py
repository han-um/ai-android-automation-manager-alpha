"""러너: 상주 프로세스 하나. 일정, 기기별 대기열, 디스코드 봇, 기록, 외부 감시 신호가 모두 여기서 돈다.

실행: python -m app.runner
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import shutil
import time
import urllib.request
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import guides as guides_mod
from phone import steplog
from . import cards, schedule, single, status
from . import store as st
from phone.adb import Adb
from phone.adb import available as adb_available
from .agent import LOGIN, kill_leftover
from phone.approval import Request
from .bot import Bot
from .cards import USER_STOP
from .config import FAKE, ConfigError, Settings, add_device, load_devices, load_settings
from .executor import Executor
from .guides import COMMON_FILE, Guide, GuideError
from .store import Run, Store

log = logging.getLogger(__name__)

TICK_SECONDS = 15
DUE_WINDOW = timedelta(seconds=90)  # 예정 시각에서 이 안에 있을 때만 실행한다. 놓친 건은 알리고, 사용자가 누르면 다시 실행한다
MONITOR_SECONDS = 60
HEARTBEAT_SECONDS = 1800  # 외부 감시 신호 간격. healthchecks.io 쪽 주기는 이보다 길게 잡는다
KEEP_DAYS = 14  # 스텝 로그와 캡처 보관 기간
DASHBOARD_POLL_SECONDS = 5
DASHBOARD_REFRESH_SECONDS = 60
LOG_DAYS = 3  # 기록 채널에 보여줄 날 수
RESTARTED = "러너가 재시작되어 중단했습니다."
MISSED_DAYS = 7  # 꺼져 있던 동안 놓친 건을 이만큼 전까지만 기록한다
DOWN_SUMMARY = "러너가 꺼져 있어 실행하지 못했습니다."
DISCONNECTED_HELP = (
    "폰이 켜져 있고 같은 Wi-Fi에 있는지, 개발자 옵션의 무선 디버깅이 켜져 있는지 확인해 주세요.\n"
    "폰을 재부팅했다면 무선 디버깅 스위치를 다시 켜야 합니다. 연결될 때까지 이 기기의 실행 건은 실패합니다."
)

_ADDRESS = re.compile(r"^\d{1,3}(\.\d{1,3}){3}:\d{2,5}$")
_CODE = re.compile(r"^\d{6}$")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Runner:
    def __init__(self, settings: Settings):
        self.s = settings
        self.store = Store(settings.data_dir / "records.db")
        self.adb = Adb(settings.data_dir / "adb.json")
        self.ex = Executor(settings, self.store, self.adb, self.devices, self._on_end, self._on_approval)
        self.bot = Bot(settings, self)
        self.guides: dict[str, Guide] = {}
        self.device_state: dict[str, bool | None] = {}
        self._devices: dict[str, str] = {}
        self._devices_error: str | None = None
        self._seen: dict[str, str] = {}  # 지침서 파일 이름 -> 마지막으로 처리한 내용의 해시
        self._common: str | None = None
        self._report_day: str | None = None
        self._cleanup_day: str | None = None
        self._login_alerted = False
        self._adb_alerted = False
        self._last_beat = 0.0

    # ── 기기와 지침서 ────────────────────────────────────────
    def devices(self) -> dict[str, str]:
        return self._devices

    def device_names(self) -> list[str]:
        return list(self._devices)

    def task_names(self) -> list[str]:
        return sorted(self.guides)

    def approval_minutes(self, task: str) -> float:
        guide = self.guides.get(task)
        return (guide.approval_timeout_min if guide else None) or self.s.approval_timeout_min

    async def _load_devices(self) -> None:
        try:
            self._devices = load_devices()
            self._devices_error = None
        except ConfigError as e:
            if self._devices_error != str(e):  # 같은 오류를 반복해서 알리지 않는다
                self._devices_error = str(e)
                await self.bot.alert_note("⚠️ 기기 목록 오류", f"{e}\n고칠 때까지 이전 목록을 씁니다.")

    def _validate(self, guide: Guide, names: dict[str, str]) -> None:
        problem = schedule.check(guide.schedule)
        if problem:
            raise GuideError(problem)
        if guide.devices != "all":
            missing = [d for d in guide.devices if d not in self._devices]
            if missing:
                known = ", ".join(self._devices) or "없음"
                raise GuideError(f"기기 목록에 없는 기기입니다: {', '.join(missing)} (등록된 기기: {known})")
        if guide.name in names:
            raise GuideError(f"작업 이름 `{guide.name}`이 `{names[guide.name]}` 파일과 겹칩니다.")

    async def scan_guides(self, announce: bool) -> None:
        """지침서 폴더를 다시 읽는다. 바뀐 파일만 알리고, 잘못된 파일은 그 파일만 빼고 나머지는 그대로 쓴다."""
        folder = self.s.guides_dir
        folder.mkdir(parents=True, exist_ok=True)
        device_key = ",".join(self._devices)
        good: dict[str, Guide] = {}
        owner: dict[str, str] = {}
        seen: dict[str, str] = {}
        for path in sorted(folder.glob("*.md")):
            if path.name == COMMON_FILE:
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            key = _hash(raw.hex() + device_key)
            seen[path.name] = key
            changed = self._seen.get(path.name) != key
            try:
                guide = guides_mod.load(path)
                self._validate(guide, owner)
            except GuideError as e:
                if changed:
                    await self.bot.alert_note(f"⚠️ 지침서 오류: {path.name}", f"{e}\n\n고칠 때까지 이 작업은 실행되지 않습니다. 다른 작업은 영향받지 않습니다.")
                continue
            good[guide.name] = guide
            owner[guide.name] = path.name
            if changed and announce:
                await self.bot.result(self._describe(guide))
        if announce:
            for name in self._seen.keys() - seen.keys():
                await self.bot.result_note(f"📄 지침서 삭제됨: {name}", color=cards.GREY)
        self._seen = seen
        self.guides = good

        common = _hash(guides_mod.load_common(folder))
        if self._common is not None and common != self._common:
            await self.bot.result_note("📄 공통 지침서 변경", "다음 실행 건부터 모든 작업에 반영됩니다.")
        self._common = common

    def _describe(self, guide: Guide):
        targets = status.targets(guide, self.device_names())
        embed = cards.card(f"📄 지침서 반영: {guide.name}")
        embed.add_field(name="대상 기기", value=", ".join(targets) or "(없음)", inline=True)
        if guide.enabled:
            nxt = schedule.next_time(guide.schedule, st.now())
            embed.add_field(name="다음 실행", value=f"{nxt:%m/%d %H:%M}", inline=True)
        else:
            embed.add_field(name="다음 실행", value="꺼져 있음 (enabled: false)", inline=True)
        return embed

    # ── 실행 건 종료와 승인 요청 ─────────────────────────────
    async def _on_end(self, run: Run, retry: Run | None) -> None:
        await self.bot.send_run_end(run, retry, self.ex.run_dir(run.id))
        if run.failure == LOGIN:
            if not self._login_alerted:
                self._login_alerted = True
                await self.bot.alert_note(
                    "🔑 Claude Code 로그인 만료",
                    "PC에서 `claude auth login`을 실행해 다시 로그인해 주세요.\n로그인할 때까지 모든 실행 건이 실패합니다.",
                )
        elif run.state == st.SUCCESS:
            self._login_alerted = False

    async def _on_approval(self, run: Run, request: Request, run_dir: Path) -> None:
        await self.bot.send_approval(run, request, run_dir)

    # ── 명령 ─────────────────────────────────────────────────
    def _start(self, guide: Guide, device: str, **kw) -> Run | None:
        run = self.store.create(guide.name, device, **kw)
        if run is not None:
            self.ex.submit(run, guide)
        return run

    def run_now(self, task: str, device: str | None) -> str:
        guide = self.guides.get(task)
        if guide is None:
            return f"`{task}`라는 작업이 없습니다. (있는 작업: {', '.join(self.task_names()) or '없음'})"
        if device is not None and device not in self._devices:
            return f"`{device}`라는 기기가 없습니다. (등록된 기기: {', '.join(self._devices) or '없음'})"
        targets = [device] if device else status.targets(guide, self.device_names())
        if not targets:
            return f"`{task}`의 대상 기기가 없습니다."
        lines = []
        for d in targets:
            busy = self.store.find_open(task, d)
            if busy is not None:
                lines.append(f"🚫 {task}/{d}: 이미 {busy.state} 상태인 실행 건이 있어 시작하지 않았습니다.")
            else:
                self._start(guide, d)
                lines.append(f"▶ {task}/{d}: 실행을 시작합니다.")
        return "\n".join(lines)

    def stop(self, task: str, device: str) -> str:
        run = self.store.find_open(task, device)
        if run is None:
            return f"{task}/{device}: 실행 중이거나 대기 중인 실행 건이 없습니다."
        if not self.ex.stop(run.id, USER_STOP):
            self.store.set_state(run.id, st.STOPPED, summary=USER_STOP)
        return f"⏹ {run.label}: 중단합니다."

    def skip(self, task: str, device: str | None) -> str:
        guide = self.guides.get(task)
        if guide is None:
            return f"`{task}`라는 작업이 없습니다."
        now = st.now()
        targets = [device] if device else status.targets(guide, self.device_names())
        done = []
        for t in schedule.times_on(guide.schedule, now.date()):
            if t <= now:
                continue
            for d in targets:
                run = self.store.create(task, d, scheduled=t.strftime("%H:%M"), state=st.SKIPPED,
                                        date=now.strftime("%Y-%m-%d"))
                if run is not None:
                    done.append(f"⏭ {task}/{d} {t:%H:%M} 건너뜀")
        if not done:
            return f"{task}: 오늘 남은 예정 건이 없습니다."
        asyncio.get_running_loop().create_task(self.bot.result_note(f"⏭ {task} 건너뜀", "\n".join(done), cards.GREY))
        return f"오늘 남은 예정 건 {len(done)}개를 건너뜀으로 처리했습니다."

    def set_enabled(self, task: str, enabled: bool) -> str:
        """작업의 자동 실행을 켜거나 끈다. 지침서 파일의 enabled 줄을 고치는 것과 같다."""
        guide = self.guides.get(task)
        if guide is None:
            return f"`{task}`라는 작업이 없습니다. (있는 작업: {', '.join(self.task_names()) or '없음'})"
        if guide.enabled == enabled:
            return f"**{task}**: 이미 {'켜져' if enabled else '꺼져'} 있습니다."
        try:
            guides_mod.set_enabled(guide.path, enabled)
        except (OSError, GuideError) as e:
            return f"**{task}**: 지침서 파일을 고치지 못했습니다. ({e})"
        guide.enabled = enabled  # 다음에 폴더를 다시 읽기 전에도 바로 반영되게 한다
        if not enabled:
            return f"⏸ **{task}**: 자동 실행을 껐습니다. `/run`으로는 계속 실행할 수 있습니다."
        nxt = schedule.next_time(guide.schedule, st.now())
        return f"▶ **{task}**: 자동 실행을 켰습니다. {schedule.describe(guide.schedule)} · 다음 실행 {nxt:%m/%d %H:%M}"

    def retry_failed(self, run_id: int) -> str:
        run = self.store.get(run_id)
        if run is None:
            return "그 실행 건의 기록이 없습니다."
        guide = self.guides.get(run.task)
        if guide is None:
            return f"`{run.task}` 지침서가 지금은 없어서 다시 실행할 수 없습니다."
        return self.run_now(run.task, run.device)

    # ── 꺼져 있던 동안 놓친 건 ───────────────────────────────
    def note_missed(self, since: datetime, now: datetime) -> list[Run]:
        """since부터 지금까지 예정됐지만 실행 기록이 없는 건을 '러너 꺼짐' 실패로 남기고, 새로 남긴 것을 돌려준다.

        같은 예정 건은 기록이 하나뿐이라 여러 번 불러도 다시 만들어지지 않는다.
        """
        start = max(since, now - timedelta(days=MISSED_DAYS))
        made: list[Run] = []
        day = start.date()
        while day <= now.date():
            for guide in self.guides.values():
                if not guide.enabled:
                    continue
                for t in schedule.times_on(guide.schedule, day):
                    if not (start < t <= now - DUE_WINDOW):  # 방금 지난 건은 주 루프가 실행한다
                        continue
                    for d in status.targets(guide, self.device_names()):
                        run = self.store.create(
                            guide.name, d, scheduled=t.strftime("%H:%M"), date=day.strftime("%Y-%m-%d"),
                            state=st.FAILED, summary=DOWN_SUMMARY, failure=st.RUNNER_DOWN,
                        )
                        if run is not None:
                            made.append(run)
            day += timedelta(days=1)
        return made

    def missed_today(self, day: str) -> list[Run]:
        """그날 놓친 건 중 다시 실행할 대상. 같은 작업·기기가 여러 번 놓쳤으면 마지막 것 하나만."""
        latest: dict[tuple[str, str], Run] = {}
        for run in self.store.on_date(day):
            if run.failure == st.RUNNER_DOWN and run.attempt == 1 and run.scheduled:
                key = (run.task, run.device)
                if key not in latest or run.scheduled > latest[key].scheduled:
                    latest[key] = run
        return sorted(latest.values(), key=lambda r: (r.scheduled, r.task, r.device))

    def retry_missed(self, anchor_id: int) -> str:
        """놓친 건 알림의 버튼: 오늘 놓친 건을 다시 실행한다. 원래 예정 건에 재시도로 이어 붙인다."""
        anchor = self.store.get(anchor_id)
        if anchor is None:
            return "그 알림의 기록이 없습니다."
        if anchor.date != st.now().strftime("%Y-%m-%d"):
            return f"{anchor.date}의 건이라 다시 실행하지 않습니다. 필요하면 `/run`을 써 주세요."
        lines = []
        for run in self.missed_today(anchor.date):
            guide = self.guides.get(run.task)
            if guide is None:
                lines.append(f"🚫 {run.label}: 지침서가 지금은 없습니다.")
            elif run.device not in self._devices:
                lines.append(f"🚫 {run.label}: 기기가 지금은 목록에 없습니다.")
            elif self.store.retry_of(run.id) is not None:
                lines.append(f"🚫 {run.label}: 이미 다시 실행했습니다.")
            elif (busy := self.store.find_open(run.task, run.device)) is not None:
                lines.append(f"🚫 {run.label}: 이미 {busy.state} 상태인 실행 건이 있어 시작하지 않았습니다.")
            else:
                retry = self.store.create(run.task, run.device, retry_of=run)
                if retry is not None:
                    self.ex.submit(retry, guide)
                    lines.append(f"▶ {run.label} ({run.scheduled} 예정 건): 실행을 시작합니다.")
        return "\n".join(lines) or "다시 실행할 건이 없습니다."

    async def _report_missed(self) -> None:
        now = st.now()
        since = self.store.last_alive()
        self.store.set_alive(now)
        if since is None:  # 처음 켠 것
            return
        missed = self.note_missed(since, now)
        if missed:
            again = self.missed_today(now.strftime("%Y-%m-%d"))
            await self.bot.send_missed(cards.missed(since, now, missed, again), again[0].id if again else None)

    def status_cards(self, heading: str | None = None, live: bool = False):
        """현황 카드. 현황판, /status, 일일 보고, 시작 메시지가 모두 이것을 쓴다."""
        now = st.now()
        rows = self._rows(now.date(), now)
        open_runs = self.store.open_runs()
        progress = {r.id: steplog.progress(self.ex.run_dir(r.id)) for r in open_runs if r.state == st.RUNNING}
        devices = status.device_views(self.device_names(), self.device_state, open_runs, progress)
        # 현황판(live)은 지금 하는 일만 보여준다. 기록은 기록 채널에 있다
        return cards.status_cards(now.date(), rows, devices, now if live else None, heading, with_today=not live)

    def _rows(self, day, now: datetime) -> list[status.Row]:
        """그날의 예정과 결과. 오늘은 지금의 지침서 기준, 지난 날은 그날 남겨 둔 예정 목록 기준."""
        key = day.strftime("%Y-%m-%d")
        if day == now.date():
            should = status.expected(day, list(self.guides.values()), self.device_names())
        else:
            should = self.store.expected_on(key)
        return status.rows(day, now, should, self.store.on_date(key))

    def log_cards(self) -> dict[str, object]:
        """기록 채널에 둘 기기별 카드: 최근 며칠의 기록."""
        now = st.now()
        rows: list[status.Row] = []
        for back in range(LOG_DAYS - 1, -1, -1):
            rows.extend(self._rows(now.date() - timedelta(days=back), now))
        return {name: cards.device_log(name, [r for r in rows if r.device == name], LOG_DAYS)
                for name in self.device_names()}

    async def _dashboard_loop(self) -> None:
        """#현황의 현황판을 최신으로 유지한다. 내용이 바뀌면 바로, 안 바뀌어도 1분마다 갱신 시각을 고친다."""
        last, last_at = None, 0.0
        logs: dict[str, dict] | None = None  # 기기 이름 -> 마지막으로 올린 기록 카드. None이면 아직 한 번도 안 맞춤
        guide_list: dict | None = None  # 마지막으로 올린 지침서 목록 카드
        while True:
            try:
                key = [e.to_dict() for e in self.status_cards(live=True)[1:]] + [self.status_cards()[0].to_dict()]
                if key != last or time.monotonic() - last_at >= DASHBOARD_REFRESH_SECONDS:
                    await self.bot.update_dashboard(self.status_cards(live=True))
                    last, last_at = key, time.monotonic()
                # 기록 채널: 내용이 바뀐 기기의 카드만 고친다
                # 현황판의 두 번째 메시지: 켜져 있는 지침서 목록
                listing = cards.guide_list(list(self.guides.values()), self.device_names(), st.now())
                if listing.to_dict() != guide_list:
                    await self.bot.update_dashboard([listing], key="guides_message_id")
                    guide_list = listing.to_dict()
                # 시작 직후에는 한 번 전체를 맞춘다(꺼져 있는 동안 빠진 기기의 메시지를 지우기 위해)
                current = self.log_cards()
                before = logs or {}
                changed = {n: e for n, e in current.items() if before.get(n) != e.to_dict()}
                if logs is None or changed or before.keys() - current.keys():
                    await self.bot.update_log(changed, list(current))
                    logs = {n: e.to_dict() for n, e in current.items()}
            except Exception:  # noqa: BLE001
                log.exception("현황판 갱신 오류")
            await asyncio.sleep(DASHBOARD_POLL_SECONDS)

    async def pair(self, name: str, pair_address: str, code: str, address: str) -> str:
        name, pair_address, code, address = (v.strip() for v in (name, pair_address, code, address))
        if not _ADDRESS.match(pair_address) or not _ADDRESS.match(address):
            return "주소는 `192.168.0.15:37123`처럼 IP와 포트로 적어야 합니다."
        if not _CODE.match(code):
            return "페어링 코드는 숫자 6자리입니다."
        known = self._devices.get(name)  # 이미 있는 이름이면 같은 기기를 다시 페어링하는 것이다
        if known == FAKE:
            return f"`{name}`은 연습용 가짜 기기 이름입니다. 다른 이름을 써 주세요."
        ok, out = await asyncio.to_thread(self.adb.pair, pair_address, code)
        if not ok:
            return f"페어링에 실패했습니다. 코드와 주소가 맞는지, 폰의 페어링 창이 아직 열려 있는지 확인해 주세요.\n`{out[:200]}`"
        serial = await asyncio.to_thread(self.adb.connect, address)
        if not serial:
            return "페어링은 됐지만 연결에 실패했습니다. 무선 디버깅 화면 위쪽의 주소(연결주소)가 맞는지 확인해 주세요."
        if known:
            if serial != known:
                return (f"페어링은 됐지만 `{name}`으로 등록된 기기가 아닙니다. (등록된 고유번호 {known}, 지금 연결된 기기 {serial})\n"
                        "기기 목록은 바꾸지 않았습니다. 새 기기라면 다른 이름으로 등록해 주세요.")
            self.device_state[name] = True
            return f"✅ `{name}` 기기를 다시 페어링했습니다. 기기 목록과 지침서, 기록은 그대로입니다."
        try:
            add_device(name, serial)
        except ConfigError as e:
            return f"페어링과 연결은 됐지만 등록하지 못했습니다: {e}"
        await self._load_devices()
        self.device_state[name] = True
        return f"✅ `{name}` 기기를 등록했습니다. (고유번호 {serial}) 이제 지침서의 devices에 `{name}`을 쓸 수 있습니다."

    # ── 주기적으로 하는 일 ───────────────────────────────────
    async def _check_devices(self) -> None:
        if any(s != FAKE for s in self._devices.values()) and not adb_available():
            if not self._adb_alerted:  # 기기 탓이 아니므로 기기별 '연결 끊김' 대신 이것 하나만 알린다
                self._adb_alerted = True
                await self.bot.alert_note(
                    "⚠️ ADB를 찾을 수 없습니다",
                    "이 PC에서 adb 명령이 실행되지 않아 기기에 연결할 수 없습니다.\n"
                    "check.bat을 실행해 안내를 따라 주세요. 고친 뒤에는 start.bat 창을 닫고 다시 실행해야 합니다.",
                )
            return
        self._adb_alerted = False
        for name, serial in list(self._devices.items()):
            ok = True if serial == FAKE else await asyncio.to_thread(self.adb.find, serial) is not None
            before = self.device_state.get(name)
            self.device_state[name] = ok
            if before is True and not ok:
                await self.bot.alert_note(f"🔴 기기 연결 끊김: {name}", DISCONNECTED_HELP)
            elif before is False and ok:
                await self.bot.alert_note(f"🟢 기기 연결 복구: {name}", color=cards.GREEN)
            elif before is None and not ok:
                await self.bot.alert_note(f"🔴 기기 연결 안 됨: {name}", DISCONNECTED_HELP)
        for gone in self.device_state.keys() - self._devices.keys():
            del self.device_state[gone]

    def _launch_due(self, now: datetime) -> None:
        today = now.strftime("%Y-%m-%d")
        for guide in self.guides.values():
            if not guide.enabled:
                continue
            for t in schedule.times_on(guide.schedule, now.date()):
                if timedelta(0) <= now - t < DUE_WINDOW:
                    for d in status.targets(guide, self.device_names()):
                        self._start(guide, d, scheduled=t.strftime("%H:%M"), date=today)

    async def _daily_report(self, now: datetime) -> None:
        today = now.strftime("%Y-%m-%d")
        try:
            hour, minute = (int(v) for v in str(self.s.daily_report).split(":"))
        except ValueError:
            hour, minute = 23, 0
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if self._report_day != today and timedelta(0) <= now - at < DUE_WINDOW:
            self._report_day = today
            await self.bot.result(*self.status_cards(f"📋 {now.month}/{now.day} 일일 보고"))

    def _clean_old_logs(self, now: datetime) -> None:
        """오래된 스텝 로그와 캡처를 지운다. 실행 건 기록 자체(한 줄 요약)는 지우지 않는다."""
        today = now.strftime("%Y-%m-%d")
        if self._cleanup_day == today:
            return
        self._cleanup_day = today
        limit = time.time() - KEEP_DAYS * 86400
        runs = self.s.data_dir / "runs"
        if runs.exists():
            for d in runs.iterdir():
                if d.is_dir() and d.stat().st_mtime < limit:
                    shutil.rmtree(d, ignore_errors=True)

    def _beat(self) -> None:
        if not self.s.healthchecks_url or time.monotonic() - self._last_beat < HEARTBEAT_SECONDS:
            return
        self._last_beat = time.monotonic()

        def ping() -> None:
            try:
                urllib.request.urlopen(self.s.healthchecks_url, timeout=10).close()
                log.info("외부 감시 신호를 보냈습니다")
            except OSError as e:
                log.warning("외부 감시 신호 전송 실패: %s", e)

        asyncio.get_running_loop().run_in_executor(None, ping)

    async def _main_loop(self) -> None:
        while True:
            try:
                now = st.now()
                await self._load_devices()
                await self.scan_guides(announce=True)
                self.store.note_expected(
                    now.strftime("%Y-%m-%d"),
                    status.expected(now.date(), list(self.guides.values()), self.device_names()),
                )
                self._launch_due(now)
                self.store.set_alive(now)  # 꺼졌다 켜졌을 때 어디서부터 놓쳤는지 알기 위해
                await self._daily_report(now)
                self._clean_old_logs(now)
                self._beat()  # 주 루프가 한 바퀴를 무사히 돌았을 때만 신호를 보낸다
            except Exception:  # noqa: BLE001
                log.exception("주 루프 오류")
            await asyncio.sleep(TICK_SECONDS)

    async def _monitor_loop(self) -> None:
        while True:
            await asyncio.sleep(MONITOR_SECONDS)
            try:
                await self._check_devices()
            except Exception:  # noqa: BLE001
                log.exception("기기 연결 확인 오류")

    # ── 시작 ─────────────────────────────────────────────────
    async def on_ready(self) -> None:
        """디스코드에 연결된 뒤 한 번 불린다."""
        # 지난번에 끝내지 못한 실행 건은 이어서 하지 않고 모두 중단으로 정리한다
        for run in self.store.open_runs():
            if await asyncio.to_thread(kill_leftover, self.ex.run_dir(run.id)):
                log.warning("실행 건 %s의 남은 에이전트 프로세스를 끝냈습니다", run.id)
            run = self.store.set_state(run.id, st.STOPPED, summary=RESTARTED)
            await self.bot.send_run_end(run, None, self.ex.run_dir(run.id))
        await self._load_devices()
        await self.scan_guides(announce=False)
        await self._check_devices()
        # 시작 메시지는 짧게. 자세한 현황은 현황판에 있다
        connected = sum(1 for ok in self.device_state.values() if ok)
        await self.bot.result_note(
            "🟢 러너를 시작했습니다",
            f"기기 {connected}/{len(self._devices)}대 연결 · 작업 {len(self.guides)}개",
            cards.GREEN,
        )
        try:
            await self._report_missed()
        except Exception:  # noqa: BLE001 - 이것 때문에 러너가 못 켜지면 안 된다
            log.exception("놓친 실행 건 확인 오류")
        asyncio.create_task(self._main_loop())
        asyncio.create_task(self._monitor_loop())
        asyncio.create_task(self._dashboard_loop())

    async def run(self) -> None:
        await self.bot.start(self.s.discord_token)


def main() -> None:
    if not single.acquire("phone-automation-runner"):
        print("러너가 이미 실행 중입니다.")
        raise SystemExit(0)
    settings = load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            RotatingFileHandler(settings.data_dir / "runner.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"),
        ],
    )
    asyncio.run(Runner(settings).run())


if __name__ == "__main__":
    main()
