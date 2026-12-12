"""대화 폴더에 폰 도구 연결 설정(.mcp.json)을 써 준다.

실행:  python -m app.link [대화 폴더]   (폴더를 주지 않으면 고르는 창이 뜬다)

그 폴더에서 시작한 Claude Code 세션은 이 프로젝트의 대화용 폰 도구 서버를 쓰게 된다.
설정에는 이 PC의 경로가 들어가므로, 이 프로젝트나 대화 폴더를 옮기면 다시 실행한다.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .config import ROOT, ConfigError, load_settings

SERVER_NAME = "phone"
FILE_NAME = ".mcp.json"


def server_entry(data_dir: Path, python: str = sys.executable) -> dict:
    return {
        "command": python,
        "args": ["-m", "phone.chat_server"],
        "env": {"PHONE_DATA_DIR": str(data_dir), "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"},
    }


def link(folder: Path, data_dir: Path, python: str = sys.executable) -> Path:
    """폴더의 .mcp.json에 폰 도구 서버를 적는다. 다른 서버가 적혀 있으면 그대로 둔다."""
    folder = Path(folder).resolve()
    if not folder.is_dir():
        raise ConfigError(f"폴더가 없습니다: {folder}")
    if folder == ROOT or ROOT in folder.parents:
        raise ConfigError("대화 폴더는 이 프로젝트 폴더 밖에 있어야 합니다.")
    path = folder / FILE_NAME
    config: dict = {}
    if path.exists():
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise ConfigError(f"{path}을 읽을 수 없습니다: {e}") from e
    if not isinstance(config, dict) or not isinstance(config.setdefault("mcpServers", {}), dict):
        raise ConfigError(f"{path}의 형태가 올바르지 않습니다.")
    config["mcpServers"][SERVER_NAME] = server_entry(data_dir, python)
    path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _pick_folder() -> Path | None:
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    chosen = filedialog.askdirectory(title="대화 폴더를 고르세요", initialdir=str(ROOT.parent))
    root.destroy()
    return Path(chosen) if chosen else None


def main(argv: list[str]) -> int:
    folder = Path(argv[0]) if argv else _pick_folder()
    if folder is None:
        print("고른 폴더가 없어 아무것도 하지 않았습니다.")
        return 1
    try:
        path = link(folder, load_settings().data_dir)
    except ConfigError as e:
        print(f"실패: {e}")
        return 1
    print(f"폰 도구 연결을 적었습니다: {path}")
    print("이미 열려 있는 대화 세션은 새로 시작해야 반영됩니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
