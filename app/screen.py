"""UI 트리(XML)를 에이전트가 읽기 좋은 요소 목록으로 바꾼다. 특정 앱에 대한 지식은 없다."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

_BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


@dataclass
class Element:
    cls: str
    text: str
    desc: str
    res_id: str
    bounds: tuple[int, int, int, int]  # 실제 픽셀 (x1, y1, x2, y2)
    clickable: bool = False
    editable: bool = False
    scrollable: bool = False
    checkable: bool = False
    checked: bool = False
    selected: bool = False
    focused: bool = False
    enabled: bool = True
    subtree_text: str = ""  # 자신과 하위 요소의 글자 전부 (승인 문구 검사용)
    children: list["Element"] = field(default_factory=list, repr=False)

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def area(self) -> int:
        x1, y1, x2, y2 = self.bounds
        return max(0, x2 - x1) * max(0, y2 - y1)

    def contains(self, x: int, y: int) -> bool:
        x1, y1, x2, y2 = self.bounds
        return x1 <= x < x2 and y1 <= y < y2

    @property
    def signature(self) -> tuple[str, str, str, str]:
        """화면을 다시 읽었을 때 같은 요소인지 알아보는 기준."""
        return (self.cls, self.text, self.desc, self.res_id)

    @property
    def shown(self) -> bool:
        """목록에 보여줄 만한 요소인지."""
        if self.area == 0:
            return False
        return bool(
            self.text or self.desc or self.clickable or self.editable or self.scrollable or self.checkable
        )


def _flag(node: ET.Element, name: str) -> bool:
    return node.get(name) == "true"


def _build(node: ET.Element) -> Element | None:
    m = _BOUNDS.match(node.get("bounds", ""))
    if not m:
        return None
    cls = node.get("class", "")
    el = Element(
        cls=cls.rsplit(".", 1)[-1],
        text=node.get("text", "").strip(),
        desc=node.get("content-desc", "").strip(),
        res_id=node.get("resource-id", "").rsplit("/", 1)[-1],
        bounds=tuple(int(v) for v in m.groups()),  # type: ignore[arg-type]
        clickable=_flag(node, "clickable") or _flag(node, "long-clickable"),
        editable="EditText" in cls or "AutoCompleteTextView" in cls,
        scrollable=_flag(node, "scrollable"),
        checkable=_flag(node, "checkable"),
        checked=_flag(node, "checked"),
        selected=_flag(node, "selected"),
        focused=_flag(node, "focused"),
        enabled=node.get("enabled", "true") == "true",
    )
    parts = [el.text, el.desc]
    for child in node:
        c = _build(child)
        if c is not None:
            el.children.append(c)
            parts.append(c.subtree_text)
    el.subtree_text = " ".join(p for p in parts if p)
    return el


def _walk(el: Element):
    yield el
    for c in el.children:
        yield from _walk(c)


def parse(xml: str) -> list[Element]:
    """XML 전체를 요소의 평평한 목록으로 (문서 순서)."""
    if not xml.strip():
        return []
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []
    out: list[Element] = []
    for node in root:
        el = _build(node)
        if el is not None:
            out.extend(_walk(el))
    return out


def only_display(xml: str, display: str) -> str:
    """UI 트리에서 그 디스플레이의 창만 남긴다.

    외부 모니터가 연결된 기기는 모든 화면의 창이 한꺼번에 나오고, 창마다 display-id가 붙어 있다.
    display-id가 없는(구분하지 않는) 기기의 트리는 그대로 돌려준다.
    """
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return xml
    others = [node for node in root if node.get("display-id") not in (None, display)]
    if not others:
        return xml
    for node in others:
        root.remove(node)
    return ET.tostring(root, encoding="unicode")


def visible(elements: list[Element]) -> list[Element]:
    return [e for e in elements if e.shown]


def fingerprint(elements: list[Element]) -> int:
    """화면이 바뀌었는지 비교하기 위한 값."""
    return hash(tuple((e.signature, e.bounds, e.checked, e.selected) for e in elements if e.shown))


def plain_text(elements: list[Element]) -> str:
    """화면에 보이는 글자만 줄 단위로 (캡처를 보낼 수 없을 때 대신 보내는 용도)."""
    seen: list[str] = []
    for e in elements:
        for s in (e.text, e.desc):
            if s and s not in seen:
                seen.append(s)
    return "\n".join(seen)


def hit(elements: list[Element], x: int, y: int) -> Element | None:
    """좌표가 가리키는 요소. 탭할 수 있는 것 중 가장 작은 것, 없으면 그냥 가장 작은 것."""
    inside = [e for e in elements if e.contains(x, y) and e.area > 0]
    if not inside:
        return None
    clickable = [e for e in inside if e.clickable]
    return min(clickable or inside, key=lambda e: e.area)
