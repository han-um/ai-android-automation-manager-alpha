"""check.bat이 띄우는 것. 필요한 것들이 준비됐는지 하나씩 확인해 ✅/❌로 보여주고, ❌에는 다음에 할 일을 한 줄로 안내한다.

러너가 떠 있는 동안 실행해도 된다.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import urllib.request

from . import guides as guides_mod
from . import schedule
from phone.adb import Adb
from .config import CONFIG_FILE, DEVICES_FILE, FAKE, ConfigError, load_devices, load_settings
from .guides import COMMON_FILE, GuideError

_failed = 0


def ok(what: str, detail: str = "") -> None:
    print(f"✅ {what}" + (f" — {detail}" if detail else ""))


def bad(what: str, todo: str) -> None:
    global _failed
    _failed += 1
    print(f"❌ {what}\n   → {todo}")


def check_devices(settings) -> dict[str, str]:
    try:
        devices = load_devices()
    except ConfigError as e:
        bad("기기 목록(devices.toml)", str(e))
        return {}
    if not devices:
        bad("기기 목록(devices.toml)", "등록된 기기가 없습니다. 디스코드에서 /pair 명령으로 기기를 등록하세요.")
        return {}
    if not shutil.which("adb"):
        bad("ADB", "adb 명령이 없습니다. `winget install Google.PlatformTools`로 설치한 뒤 새 창에서 다시 실행하세요.")
        return devices
    adb = Adb(settings.data_dir / "adb.json")
    for name, serial in devices.items():
        if serial == FAKE:
            ok(f"기기 {name}", "가짜 기기")
        elif adb.find(serial):
            ok(f"기기 {name}", "무선 ADB 연결됨")
        else:
            bad(f"기기 {name}", "연결되지 않습니다. 폰이 같은 Wi-Fi에 있는지, 개발자 옵션의 무선 디버깅이 켜져 있는지 확인하세요.")
    return devices


def check_claude() -> None:
    exe = shutil.which("claude")
    if not exe:
        bad("Claude Code", "claude 명령이 없습니다. `winget install Anthropic.ClaudeCode`로 설치한 뒤 새 창에서 다시 실행하세요.")
        return
    try:
        out = subprocess.run([exe, "auth", "status"], capture_output=True, text=True, encoding="utf-8", timeout=30).stdout
        info = json.loads(out)
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
        bad("Claude Code 로그인", "로그인 상태를 확인할 수 없습니다. 터미널에서 `claude auth status`를 직접 실행해 보세요.")
        return
    if not info.get("loggedIn"):
        bad("Claude Code 로그인", "로그인돼 있지 않습니다. 터미널에서 `claude auth login`을 실행하세요.")
    elif info.get("authMethod") != "claude.ai":
        bad("Claude Code 로그인", f"요금제 로그인이 아닙니다(지금: {info.get('authMethod')}). `claude auth login`으로 요금제 계정에 로그인하세요.")
    else:
        ok("Claude Code 로그인", f"요금제 계정 ({info.get('subscriptionType', '')})")


def check_discord(settings) -> None:
    if not settings.discord_token:
        bad("디스코드", "config.toml의 [discord] token이 비어 있습니다.")
        return
    import discord

    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)
    channels = (
        ("#결과", settings.result_channel_id, "result_channel_id", True),
        ("#알림", settings.alert_channel_id, "alert_channel_id", True),
        ("#현황", settings.dashboard_channel_id, "dashboard_channel_id", False),
        ("#기록", settings.log_channel_id, "log_channel_id", False),
    )

    @client.event
    async def on_ready():
        try:
            ok("디스코드 봇 로그인", str(client.user))
            guild = None
            for label, cid, key, required in channels:
                if not cid:
                    if required:
                        bad(f"디스코드 {label} 채널", f"config.toml의 {key}가 비어 있습니다.")
                    else:
                        ok(f"디스코드 {label} 채널", "설정 안 함(쓰지 않음)")
                    continue
                channel = client.get_channel(cid)
                if channel is None:
                    bad(f"디스코드 {label} 채널", f"{key}의 채널을 찾을 수 없습니다. 채널 ID가 맞는지, 봇이 그 서버에 초대됐는지 확인하세요.")
                    continue
                guild = guild or channel.guild
                p = channel.permissions_for(channel.guild.me)
                missing = [n for n, has in (("채널 보기", p.view_channel), ("메시지 보내기", p.send_messages),
                                             ("파일 첨부", p.attach_files), ("링크 첨부", p.embed_links),
                                             ("메시지 기록 보기", p.read_message_history)) if not has]
                if missing:
                    bad(f"디스코드 {label} 채널", f"봇에게 권한이 없습니다: {', '.join(missing)}. 채널 권한에서 켜 주세요.")
                else:
                    ok(f"디스코드 {label} 채널", f"#{channel.name}")
            if not settings.user_id:
                bad("디스코드 사용자 ID", "config.toml의 user_id가 비어 있습니다.")
            elif guild is not None:
                try:
                    member = await guild.fetch_member(settings.user_id)
                    ok("디스코드 사용자 ID", member.display_name)
                except discord.NotFound:
                    bad("디스코드 사용자 ID", "user_id가 이 서버의 구성원이 아닙니다. 내 프로필 우클릭 → '사용자 ID 복사'로 다시 넣으세요.")
        finally:
            await client.close()

    try:
        asyncio.run(asyncio.wait_for(client.start(settings.discord_token), timeout=40))
    except discord.LoginFailure:
        bad("디스코드 봇 로그인", "토큰이 올바르지 않습니다. 개발자 포털 → Bot → Reset Token으로 새 토큰을 받아 config.toml에 넣으세요.")
    except discord.PrivilegedIntentsRequired:
        bad("디스코드 봇 설정", "개발자 포털 → Bot에서 'Message Content Intent'를 켜 주세요.")
    except (asyncio.TimeoutError, OSError, discord.DiscordException) as e:
        bad("디스코드 연결", f"연결하지 못했습니다({type(e).__name__}). 인터넷 연결을 확인하세요.")


def check_healthchecks(settings) -> None:
    url = settings.healthchecks_url
    if not url:
        bad("외부 감시(healthchecks.io)", "config.toml의 [healthchecks] url이 비어 있습니다. 체크의 ping 주소를 넣으세요.")
        return
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            if r.status == 200:
                ok("외부 감시(healthchecks.io)", "신호 전송 성공")
                return
        bad("외부 감시(healthchecks.io)", "주소가 응답하지만 정상이 아닙니다. 체크의 ping 주소를 다시 복사해 넣으세요.")
    except OSError as e:
        bad("외부 감시(healthchecks.io)", f"신호를 보내지 못했습니다({e}). 주소가 맞는지와 인터넷 연결을 확인하세요.")


def check_guides(settings, devices: dict[str, str]) -> None:
    folder = settings.guides_dir
    files = [p for p in sorted(folder.glob("*.md")) if p.name != COMMON_FILE] if folder.exists() else []
    if not files:
        bad("지침서", f"`{folder}` 폴더에 지침서가 없습니다. examples\\guides의 예시를 복사해 시작하세요.")
        return
    names: dict[str, str] = {}
    for path in files:
        try:
            guide = guides_mod.load(path)
            problem = schedule.check(guide.schedule)
            if problem:
                raise GuideError(problem)
            if guide.devices != "all":
                missing = [d for d in guide.devices if d not in devices]
                if missing:
                    raise GuideError(f"기기 목록에 없는 기기입니다: {', '.join(missing)}")
            if guide.name in names:
                raise GuideError(f"작업 이름 `{guide.name}`이 `{names[guide.name]}` 파일과 겹칩니다.")
            names[guide.name] = path.name
            ok(f"지침서 {path.name}", f"작업 {guide.name}" + ("" if guide.enabled else " (꺼져 있음)"))
        except GuideError as e:
            bad(f"지침서 {path.name}", str(e))
    common = folder / COMMON_FILE
    ok("공통 지침서", "있음" if common.exists() and common.read_text(encoding="utf-8", errors="replace").strip() else "없음(없어도 됩니다)")


def main() -> int:
    print("폰 자동화 점검\n")
    try:
        settings = load_settings()
    except ConfigError as e:
        bad("설정 파일(config.toml)", str(e))
        return 1
    if not CONFIG_FILE.exists():
        bad("설정 파일(config.toml)", "파일이 없습니다. config.example.toml을 config.toml로 복사해 값을 채우세요.")
    else:
        ok("설정 파일(config.toml)")
    if not DEVICES_FILE.exists():
        print("   (devices.toml이 아직 없습니다. 첫 기기를 /pair로 등록하면 만들어집니다.)")
    devices = check_devices(settings)
    check_claude()
    check_discord(settings)
    check_healthchecks(settings)
    check_guides(settings, devices)
    print()
    print("모두 정상입니다." if _failed == 0 else f"고칠 것이 {_failed}개 있습니다. 위의 → 안내를 따라 하세요.")
    return 0 if _failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
