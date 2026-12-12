"""폰 조작 도구를 쓰는 에이전트가 지킬 공통 규칙. 러너의 실행용 에이전트와 대화 세션이 같은 글을 받는다."""
from pathlib import Path

RULES_FILE = Path(__file__).with_name("rules.md")


def load() -> str:
    return RULES_FILE.read_text(encoding="utf-8").strip()
