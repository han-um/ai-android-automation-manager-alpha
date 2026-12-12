"""백업과 복원을 임시 폴더에서 시험한다."""
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from app import backup as bk
from app import single


def _install(root: Path, token: str = "tok-1") -> dict:
    """설정, 기기 목록, 지침서, 데이터, ADB 키가 있는 설치 한 벌을 만든다."""
    guides, data, adb = root / "guides", root / "data", root / "android"
    for d in (guides, data / "runs" / "7", adb):
        d.mkdir(parents=True)
    config = root / "config.toml"
    config.write_text(
        f'[discord]\ntoken = "{token}"\n[paths]\nguides = "{guides.as_posix()}"\ndata = "{data.as_posix()}"\n',
        encoding="utf-8")
    (root / "devices.toml").write_text('"폰" = "ABCD1234"\n', encoding="utf-8")
    (guides / "아침 점검.md").write_text("지침", encoding="utf-8")
    (data / "adb.json").write_text("{}", encoding="utf-8")
    (data / "runner.log").write_text("log", encoding="utf-8")
    (data / "runs" / "7" / "shot.jpg").write_bytes(b"x" * 10)
    db = sqlite3.connect(data / "records.db")
    db.execute("create table t (v text)")
    db.execute("insert into t values ('기록')")
    db.commit()
    db.close()
    (adb / "adbkey").write_text("KEY-1", encoding="utf-8")
    (adb / "adbkey.pub").write_text("PUB-1", encoding="utf-8")
    return dict(config_file=config, devices_file=root / "devices.toml", adb_dir=adb)


def test_backup_holds_settings_and_skips_bulky_run_files(tmp_path):
    paths = _install(tmp_path / "pc")
    target = bk.backup(tmp_path / "out", now=datetime(2026, 1, 2, 3, 4, 5), **paths)

    assert target.name == "phone-automation-backup-20260102-030405.zip"
    names = set(zipfile.ZipFile(target).namelist())
    assert names == {"backup.json", "config.toml", "devices.toml", "guides/아침 점검.md",
                     "data/adb.json", "data/records.db", "adb/adbkey", "adb/adbkey.pub"}


def test_restore_on_an_empty_install_brings_everything_back(tmp_path, monkeypatch):
    monkeypatch.setattr(bk, "running", lambda: False)
    monkeypatch.setattr(bk.shutil, "which", lambda name: None)
    old = _install(tmp_path / "pc")
    target = bk.backup(tmp_path / "out", **old)

    # 같은 경로에서 전부 지운 뒤 복원한다 (포맷한 뒤 같은 위치에 다시 설치한 경우)
    import shutil
    shutil.rmtree(tmp_path / "pc")
    (tmp_path / "pc").mkdir()
    done = bk.restore(target, safety_dir=tmp_path / "safety", **old)

    root = tmp_path / "pc"
    assert 'token = "tok-1"' in (root / "config.toml").read_text(encoding="utf-8")
    assert (root / "guides" / "아침 점검.md").read_text(encoding="utf-8") == "지침"
    assert sqlite3.connect(root / "data" / "records.db").execute("select v from t").fetchone() == ("기록",)
    assert (root / "android" / "adbkey").read_text(encoding="utf-8") == "KEY-1"
    assert not (tmp_path / "safety").exists()  # 덮어쓸 것이 없었으니 사전 백업도 없다
    assert any("ADB 키" in line for line in done)


def test_restore_first_backs_up_what_is_there_and_keeps_the_other_adb_key(tmp_path, monkeypatch):
    monkeypatch.setattr(bk, "running", lambda: False)
    monkeypatch.setattr(bk.shutil, "which", lambda name: None)
    paths = _install(tmp_path / "pc")
    target = bk.backup(tmp_path / "out", **paths)

    # 백업 뒤에 설정과 키가 바뀌었다
    paths["config_file"].write_text(paths["config_file"].read_text(encoding="utf-8").replace("tok-1", "tok-2"),
                                    encoding="utf-8")
    (paths["adb_dir"] / "adbkey").write_text("KEY-2", encoding="utf-8")
    bk.restore(target, safety_dir=tmp_path / "safety", now=datetime(2026, 1, 2, 3, 4, 5), **paths)

    assert "tok-1" in paths["config_file"].read_text(encoding="utf-8")
    kept = list((tmp_path / "safety").glob("before-restore-*.zip"))
    assert len(kept) == 1 and b"tok-2" in zipfile.ZipFile(kept[0]).read("config.toml")
    assert (paths["adb_dir"] / "adbkey").read_text(encoding="utf-8") == "KEY-1"
    assert (paths["adb_dir"] / "adbkey.before-restore-20260102-030405").read_text(encoding="utf-8") == "KEY-2"


def test_restore_refuses_while_the_runner_is_up(tmp_path, monkeypatch):
    monkeypatch.setattr(bk, "running", lambda: True)
    paths = _install(tmp_path / "pc")
    target = bk.backup(tmp_path / "out", **paths)
    with pytest.raises(bk.BackupError, match="실행 중"):
        bk.restore(target, safety_dir=tmp_path / "safety", **paths)


def test_restore_rejects_a_zip_that_is_not_ours_or_escapes_the_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(bk, "running", lambda: False)
    paths = dict(config_file=tmp_path / "config.toml", devices_file=tmp_path / "devices.toml",
                 adb_dir=tmp_path / "android")
    other = tmp_path / "other.zip"
    with zipfile.ZipFile(other, "w") as zf:
        zf.writestr("config.toml", "x")
    with pytest.raises(bk.BackupError, match="백업 파일이 아닙니다"):
        bk.restore(other, safety_dir=tmp_path / "safety", **paths)

    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("backup.json", "{}")
        zf.writestr("guides/../../밖.md", "x")
    with pytest.raises(bk.BackupError, match="이상한 경로"):
        bk.restore(evil, safety_dir=tmp_path / "safety", **paths)
    assert not paths["config_file"].exists()


def test_held_sees_a_lock_without_taking_it():
    name = "phone-automation-test-held"
    assert single.held(name) is False
    assert single.acquire(name) is True
    assert single.held(name) is True
