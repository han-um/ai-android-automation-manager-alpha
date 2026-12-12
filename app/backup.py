"""git에 들어가지 않는 설정과 기록을 zip 하나로 백업하고, 그 zip으로 되돌린다.

백업:  python -m app.backup [저장할 폴더]
복원:  python -m app.backup restore [zip 파일]   (파일을 주지 않으면 고르는 창이 뜬다)

zip에 담는 것: config.toml, devices.toml, 지침서 폴더, 데이터 폴더(실행별 화면 기록과 로그 제외),
이 PC의 ADB 키. ADB 키가 함께 옮겨지므로 다른 PC에서 복원해도 폰을 다시 페어링하지 않아도 된다.
zip에는 디스코드 봇 토큰과 ADB 키가 들어 있으니 남에게 주지 않는다.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from . import single
from .config import CONFIG_FILE, DEVICES_FILE, ROOT, ConfigError, load_settings

BACKUP_DIR = ROOT / "backups"
ADB_DIR = Path.home() / ".android"
ADB_KEYS = ("adbkey", "adbkey.pub")
MANIFEST = "backup.json"
DB_NAME = "records.db"
SKIP_IN_DATA = ("runs",)  # 실행별 화면 기록. 크고, 며칠 뒤면 러너가 스스로 지운다
SKIP_PREFIX_IN_DATA = ("runner.log",)


class BackupError(Exception):
    """백업이나 복원을 할 수 없을 때. 메시지는 사용자에게 그대로 보인다."""


def _files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.is_file()) if folder.is_dir() else []


def _data_files(data_dir: Path) -> list[Path]:
    out = []
    for p in _files(data_dir):
        rel = p.relative_to(data_dir)
        if rel.parts[0] in SKIP_IN_DATA or rel.name.startswith(SKIP_PREFIX_IN_DATA):
            continue
        if rel.name.startswith(DB_NAME):  # DB와 그 보조 파일은 따로 안전하게 복사한다
            continue
        out.append(p)
    return out


def _add_db(zf: zipfile.ZipFile, db: Path) -> None:
    """러너가 쓰는 중이어도 깨지지 않게 SQLite의 백업 기능으로 복사해 담는다."""
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / DB_NAME
        src = sqlite3.connect(db)
        dst = sqlite3.connect(copy)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        zf.write(copy, f"data/{DB_NAME}")


def backup(dest_dir: Path = BACKUP_DIR, *, config_file: Path = CONFIG_FILE, devices_file: Path = DEVICES_FILE,
           adb_dir: Path = ADB_DIR, prefix: str = "phone-automation-backup", now: datetime | None = None) -> Path:
    """백업 zip을 만들고 그 경로를 돌려준다. 러너가 돌고 있어도 된다."""
    settings = load_settings(config_file)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"{prefix}-{stamp}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST, json.dumps({"format": 1, "created": stamp}))
        for f in (config_file, devices_file):
            if f.exists():
                zf.write(f, f.name)
        for f in _files(settings.guides_dir):
            zf.write(f, "guides/" + f.relative_to(settings.guides_dir).as_posix())
        for f in _data_files(settings.data_dir):
            zf.write(f, "data/" + f.relative_to(settings.data_dir).as_posix())
        if (settings.data_dir / DB_NAME).exists():
            _add_db(zf, settings.data_dir / DB_NAME)
        for name in ADB_KEYS:
            if (adb_dir / name).exists():
                zf.write(adb_dir / name, f"adb/{name}")
    return target


def running() -> bool:
    return single.held("phone-automation-supervisor") or single.held("phone-automation-runner")


def _safe(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or ":" in name:
        raise BackupError(f"백업 파일 안에 이상한 경로가 있습니다: {name}")
    return path


def _extract(zf: zipfile.ZipFile, name: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with zf.open(name) as src, open(target, "wb") as dst:
        shutil.copyfileobj(src, dst)


def _restore_adb_keys(zf: zipfile.ZipFile, names: list[str], adb_dir: Path, stamp: str) -> bool:
    """ADB 키를 되돌린다. 이 PC에 다른 키가 있으면 이름을 바꿔 남겨 둔다. 키가 바뀌었으면 True."""
    changed = False
    for name in names:
        target = adb_dir / PurePosixPath(name).name
        data = zf.read(name)
        if target.exists():
            if target.read_bytes() == data:
                continue
            target.rename(target.with_name(f"{target.name}.before-restore-{stamp}"))
        _extract(zf, name, target)
        changed = True
    return changed


def restore(zip_path: Path, *, config_file: Path = CONFIG_FILE, devices_file: Path = DEVICES_FILE,
            adb_dir: Path = ADB_DIR, safety_dir: Path = BACKUP_DIR, now: datetime | None = None) -> list[str]:
    """zip의 내용을 제자리에 되돌린다. 한 일을 사람이 읽을 줄들로 돌려준다.

    되돌리기 전에 지금 상태를 먼저 백업해 둔다. 같은 이름의 파일은 덮어쓰고, zip에 없는 파일은 그대로 둔다.
    """
    if running():
        raise BackupError("러너가 실행 중입니다. 러너 창을 닫은 뒤 다시 해 주세요.")
    if not zip_path.is_file():
        raise BackupError(f"파일이 없습니다: {zip_path}")
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    done: list[str] = []
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as e:
        raise BackupError("zip 파일을 열 수 없습니다.") from e
    with zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        if MANIFEST not in names:
            raise BackupError("이 프로그램이 만든 백업 파일이 아닙니다.")
        for n in names:
            _safe(n)

        if config_file.exists() or devices_file.exists():
            kept = backup(safety_dir, config_file=config_file, devices_file=devices_file, adb_dir=adb_dir,
                          prefix="before-restore", now=now)
            done.append(f"지금 상태를 먼저 백업했습니다: {kept}")

        for name, target in (("config.toml", config_file), ("devices.toml", devices_file)):
            if name in names:
                _extract(zf, name, target)
                done.append(f"{name} 복원")
        settings = load_settings(config_file)  # 방금 되돌린 설정의 폴더 위치를 따른다
        for top, folder in (("guides", settings.guides_dir), ("data", settings.data_dir)):
            members = [n for n in names if n.startswith(top + "/")]
            for n in members:
                _extract(zf, n, folder / PurePosixPath(n).relative_to(top))
            if members:
                done.append(f"{top} 폴더 복원: 파일 {len(members)}개 → {folder}")
        keys = [n for n in names if n.startswith("adb/")]
        if keys and _restore_adb_keys(zf, keys, adb_dir, stamp):
            adb = shutil.which("adb")
            if adb:  # 떠 있는 adb 서버가 새 키를 읽도록 끝낸다. 다음 사용 때 저절로 다시 뜬다
                subprocess.run([adb, "kill-server"], capture_output=True, timeout=20)
            done.append("ADB 키 복원: 이전에 페어링한 폰에 다시 페어링 없이 연결됩니다")
    return done


def _pick_zip() -> Path | None:
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    start = BACKUP_DIR if BACKUP_DIR.is_dir() else ROOT
    chosen = filedialog.askopenfilename(title="복원할 백업 파일을 고르세요", initialdir=str(start),
                                        filetypes=[("백업 파일", "*.zip")])
    root.destroy()
    return Path(chosen) if chosen else None


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["restore"]:
            zip_path = Path(argv[1]) if len(argv) > 1 else _pick_zip()
            if zip_path is None:
                print("고른 파일이 없어 아무것도 하지 않았습니다.")
                return 1
            for line in restore(zip_path):
                print(line)
            print("복원을 마쳤습니다. start.bat으로 러너를 시작하세요.")
        else:
            target = backup(Path(argv[0]) if argv else BACKUP_DIR)
            print(f"백업을 만들었습니다: {target}")
            print("디스코드 봇 토큰과 ADB 키가 들어 있으니 남에게 주지 마세요.")
    except (BackupError, ConfigError) as e:
        print(f"실패: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
