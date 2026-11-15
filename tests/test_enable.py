"""명령으로 자동 실행을 켜고 끄기: 지침서 파일의 enabled 줄만 바뀐다."""
import asyncio

from app import guides
from app import runner as runner_mod
from app.config import FAKE, Settings
from app.runner import Runner

HEAD = '---\nname: 아침\nschedule: "0 8 * * *"\ndevices: [a]\n'
BODY = "---\n\n## 목표\n점검한다.\nenabled: 이 줄은 본문이라 건드리면 안 된다\n"


def test_line_is_added_changed_and_everything_else_is_kept(tmp_path):
    p = tmp_path / "아침.md"
    p.write_text(HEAD + BODY, encoding="utf-8")

    guides.set_enabled(p, False)  # 줄이 없으면 머리말 끝에 넣는다
    assert p.read_text(encoding="utf-8") == HEAD + "enabled: false\n" + BODY
    assert guides.load(p).enabled is False

    guides.set_enabled(p, True)  # 있으면 값만 바꾼다
    assert p.read_text(encoding="utf-8") == HEAD + "enabled: true\n" + BODY
    assert guides.load(p).enabled is True


def test_comment_and_windows_line_endings_survive(tmp_path):
    p = tmp_path / "아침.md"
    text = (HEAD + "enabled: true   # 쉬는 동안 끔\nmodel: haiku\n" + BODY).replace("\n", "\r\n")
    p.write_bytes(text.encode("utf-8"))
    guides.set_enabled(p, False)
    raw = p.read_bytes().decode("utf-8")
    assert "enabled: false  # 쉬는 동안 끔\r\nmodel: haiku\r\n" in raw
    assert "\n" not in raw.replace("\r\n", "")  # 줄바꿈 방식이 섞이지 않는다
    assert guides.load(p).enabled is False and guides.load(p).model == "haiku"


def test_command_turns_schedule_on_and_off(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_mod, "load_devices", lambda: {"a": FAKE})
    settings = Settings(data_dir=tmp_path / "data", guides_dir=tmp_path / "guides")
    settings.guides_dir.mkdir()
    path = settings.guides_dir / "아침.md"
    path.write_text(HEAD + BODY, encoding="utf-8")
    r = Runner(settings)

    class Quiet:
        async def result(self, *a, **k): ...
        async def result_note(self, *a, **k): ...
        async def alert_note(self, *a, **k): ...

    r.bot = Quiet()

    async def main():
        await r._load_devices()
        await r.scan_guides(announce=False)
        assert "없습니다" in r.set_enabled("없는작업", False)
        assert "이미 켜져" in r.set_enabled("아침", True)

        out = r.set_enabled("아침", False)
        assert "껐습니다" in out and r.guides["아침"].enabled is False
        assert "enabled: false" in path.read_text(encoding="utf-8")
        await r.scan_guides(announce=True)  # 폴더를 다시 읽어도 꺼진 상태 그대로
        assert r.guides["아침"].enabled is False

        out = r.set_enabled("아침", True)
        assert "켰습니다" in out and "매일 08:00" in out and "다음 실행" in out
        await r.scan_guides(announce=True)
        assert r.guides["아침"].enabled is True

    asyncio.run(main())
