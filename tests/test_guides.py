from pathlib import Path

import pytest

from app import guides
from app.agent import LOGIN, USAGE_LIMIT, _classify, build_prompt
from app.guides import GuideError

GOOD = """---
name: 버전확인
schedule: "7 9 * * *"
devices: [fold4, s23]
retries: 2
approval_texts: ["결제"]
model:
---

## 목표
버전을 찾는다.
"""


def test_parse_good():
    g = guides.parse(GOOD, Path("x.md"))
    assert (g.name, g.schedule, g.devices) == ("버전확인", "7 9 * * *", ["fold4", "s23"])
    assert g.retries == 2 and g.time_limit_min is None and g.model is None and g.enabled
    assert g.approval_texts == ["결제"] and g.body.startswith("## 목표")


def test_devices_all():
    assert guides.parse(GOOD.replace("[fold4, s23]", "all"), Path("x.md")).devices == "all"


@pytest.mark.parametrize(
    "broken, expect",
    [
        ("본문만 있음", "머리말이 없습니다"),
        ("---\nname: a\n본문", "두 번째"),
        (GOOD.replace("name: 버전확인\n", ""), "`name`"),
        (GOOD.replace('schedule: "7 9 * * *"\n', ""), "`schedule`"),
        (GOOD.replace("[fold4, s23]", "fold4"), "`devices`"),
        (GOOD.replace("retries: 2", "retries: 많이"), "`retries`"),
        (GOOD.replace("retries: 2", "retrys: 2"), "모르는 항목"),
        (GOOD.replace("name: 버전확인", "name: [a"), "읽을 수 없습니다"),
        (GOOD.split("## 목표")[0], "본문"),
    ],
)
def test_parse_errors_explain_themselves(broken, expect):
    with pytest.raises(GuideError, match=expect):
        guides.parse(broken, Path("x.md"))


def test_common_guide_missing_or_empty(tmp_path):
    assert guides.load_common(tmp_path) == ""
    (tmp_path / guides.COMMON_FILE).write_text("  \n", encoding="utf-8")
    assert guides.load_common(tmp_path) == ""
    (tmp_path / guides.COMMON_FILE).write_text("광고는 닫는다.", encoding="utf-8")
    assert guides.load_common(tmp_path) == "광고는 닫는다."


def test_prompt_has_three_parts():
    p = build_prompt("", "본문", "s23")
    assert "# 공통 지침서\n\n(없음)" in p and "# 개별 지침서\n\n본문" in p and p.rstrip().endswith("s23")


def test_classify_limit_and_login():
    assert _classify([{"type": "result", "result": "You've hit your weekly limit"}], "", "") == USAGE_LIMIT
    assert _classify([{"type": "result", "api_error_status": 429, "result": ""}], "", "") == USAGE_LIMIT
    assert _classify([], "Login expired · Please run /login", "") == LOGIN
    assert _classify([{"type": "result", "result": "안드로이드 버전은 12"}], "", "") is None
