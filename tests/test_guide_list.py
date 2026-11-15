from datetime import datetime
from pathlib import Path

import pytest

from app import cards, schedule
from app.guides import Guide
from app.store import KST


@pytest.mark.parametrize(
    "expr, text",
    [
        ("0 8 * * *", "매일 08:00"),
        ("7 9 * * *", "매일 09:07"),
        ("0 9,21 * * *", "매일 09:00, 21:00"),
        ("30 8 * * 1-5", "평일 08:30"),
        ("0 10 * * 6,0", "주말 10:00"),
        ("0 10 * * 0,6", "주말 10:00"),
        ("0 8 * * 1,3,5", "매주 월·수·금 08:00"),
        ("0 8 * * 0", "매주 일 08:00"),
        ("0 */6 * * *", "6시간마다"),
        ("15 */2 * * *", "2시간마다 (15분)"),
        ("0 * * * *", "매시 정각"),
        ("*/30 * * * *", "30분마다"),
        ("0 9 1 * *", "매달 1일 09:00"),
        ("0 9 1,15 * *", "매달 1일, 15일 09:00"),
        ("0 9 1 1 *", "`0 9 1 1 *`"),  # 풀어 쓰지 못하는 모양은 표기를 그대로 보여준다
        ("0 9 1 * 1", "`0 9 1 * 1`"),
        ("5-10 9 * * *", "`5-10 9 * * *`"),
    ],
)
def test_describe(expr, text):
    assert schedule.describe(expr) == text
    assert schedule.check(expr) is None  # 예시는 모두 실제로 쓸 수 있는 표기다


def guide(name, cron, devices="all", enabled=True):
    return Guide(name=name, schedule=cron, devices=devices, body="b", path=Path(f"{name}.md"), enabled=enabled)


def test_guide_list_card():
    now = datetime(2026, 11, 15, 23, 30, tzinfo=KST)
    guides = [
        guide("저녁 정리", "0 21 * * *", ["tab"]),
        guide("아침 점검", "0 8 * * *", ["s10e"]),
        guide("자정 직전", "45 23 * * *"),
        guide("쉬는 작업", "0 3 * * *", enabled=False),
    ]
    e = cards.guide_list(guides, ["s10e", "tab"], now)
    assert e.title == "🗂 켜져 있는 지침서 · 3개" and e.footer.text == "꺼져 있음: 쉬는 작업"
    assert [f.name for f in e.fields] == ["자정 직전", "아침 점검", "저녁 정리"]  # 다음 실행이 빠른 순
    assert e.fields[0].value == "🔁 매일 23:45\n📱 s10e, tab\n⏭ 다음 오늘 23:45"
    assert e.fields[1].value == "🔁 매일 08:00\n📱 s10e\n⏭ 다음 11/16 08:00"
    assert all(f.inline for f in e.fields)

    empty = cards.guide_list([guide("쉬는 작업", "0 3 * * *", enabled=False)], ["s10e"], now)
    assert empty.title == "🗂 켜져 있는 지침서 · 0개" and empty.description == "켜져 있는 지침서가 없습니다."
    assert empty.color.value == cards.GREY and empty.footer.text == "꺼져 있음: 쉬는 작업"
