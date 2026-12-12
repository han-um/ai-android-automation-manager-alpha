import json

import pytest

from app import link
from app.config import ROOT, ConfigError


def test_link_writes_the_phone_server_and_keeps_other_servers(tmp_path):
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    path = link.link(tmp_path, tmp_path / "data", python="py.exe")
    servers = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
    assert servers["other"] == {"command": "x"}
    assert servers["phone"]["command"] == "py.exe" and servers["phone"]["args"] == ["-m", "phone.chat_server"]
    assert servers["phone"]["env"]["PHONE_DATA_DIR"] == str(tmp_path / "data")
    assert servers["phone"]["env"]["PYTHONPATH"] == str(ROOT)


def test_link_refuses_a_folder_inside_this_project_or_a_missing_one(tmp_path):
    with pytest.raises(ConfigError, match="밖에"):
        link.link(ROOT / "app", tmp_path)
    with pytest.raises(ConfigError, match="없습니다"):
        link.link(tmp_path / "없음", tmp_path)
