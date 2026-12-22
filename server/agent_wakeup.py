"""Parse intentional Agent handoffs and bound each collaboration chain."""
from __future__ import annotations

from collections.abc import Iterable
import json
import re
from dataclasses import dataclass, field


MAX_HANDOFFS_PER_REPLY = 3
MAX_WAKEUPS_PER_TASK = 6
MAX_WAKEUPS_PER_MEMBER = 2
_ADDRESS = re.compile(
    r"^(?: {0,3})(?:(?:[-*+]|\d+[.)])\s+)?"
    r"(?:\*\*|__)?@([A-Za-z0-9][A-Za-z0-9_-]{0,63})(?:\*\*|__)?"
    r"(?:\s*[:：]\s*|\s+)(\S.*)$"
)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_DIRECTIVE = re.compile(r"(?:^|\n)\[DELEGATE\](.*?)\[/DELEGATE\]\s*$", re.DOTALL)
_NOTICE = re.compile(r"\[NOTICE\].*?\[/NOTICE\]", re.DOTALL)


@dataclass
class _WakeBudget:
    remaining: int = MAX_WAKEUPS_PER_TASK
    counts: dict[str, int] = field(default_factory=dict)


@dataclass
class WakeChain:
    active: set[str] = field(default_factory=set)
    remaining: int = MAX_WAKEUPS_PER_TASK
    max_per_member: int = MAX_WAKEUPS_PER_MEMBER
    _budget: _WakeBudget | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.active = set(self.active)
        if self._budget is None:
            self._budget = _WakeBudget(remaining=self.remaining)
        else:
            self.remaining = self._budget.remaining

    def can_claim(self, member: str) -> bool:
        assert self._budget is not None
        if member in self.active or self._budget.remaining <= 0:
            return False
        return self._budget.counts.get(member, 0) < self.max_per_member

    def skip_reason(self, member: str) -> str:
        assert self._budget is not None
        if member in self.active:
            return f"@{member} 正在等待本轮结果，你的回复会自动回传，无需重复唤醒。"
        if self._budget.remaining <= 0:
            return f"@{member} 本次未新增派发（已达到本任务总唤醒上限）。"
        return f"@{member} 本次未新增派发（该成员已达到本任务唤醒上限）。"

    def claim(self, member: str) -> bool:
        assert self._budget is not None
        if not self.can_claim(member):
            return False
        self._budget.counts[member] = self._budget.counts.get(member, 0) + 1
        self._budget.remaining -= 1
        self.remaining = self._budget.remaining
        return True

    def for_root(self, member: str) -> WakeChain:
        """Create an independent root branch sharing the same wakeup budget."""
        return WakeChain(
            active={member},
            max_per_member=self.max_per_member,
            _budget=self._budget,
        )

    def for_child(self, member: str, *, waiting: bool) -> WakeChain:
        """Create a child branch; waiting ancestors remain active to prevent cycles."""
        next_active = (self.active | {member}) if waiting else {member}
        return WakeChain(
            active=next_active,
            max_per_member=self.max_per_member,
            _budget=self._budget,
        )

    def mark_exhausted(self, members: Iterable[str]) -> None:
        assert self._budget is not None
        for member in members:
            self._budget.counts[member] = max(self._budget.counts.get(member, 0), self.max_per_member)


def parse_handoffs(text: str, *, allow_mentions: bool) -> list[tuple[str, str]]:
    """Recognize addressed task lines and the existing explicit delegation block."""
    lines: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = marker[1]
        elif not line.startswith(("    ", "\t")) and not line.lstrip().startswith(">"):
            lines.append(line)

    visible = _NOTICE.sub("", "\n".join(lines))
    directive = _DIRECTIVE.search(visible)
    if directive:
        try:
            items = json.loads(directive[1])
        except ValueError as exc:
            raise ValueError("派活格式无效") from exc
        if not isinstance(items, list):
            raise ValueError("派活格式应包含任务列表")
        return [
            (item["member"], item["task"].strip()) for item in items
            if isinstance(item, dict) and isinstance(item.get("member"), str)
            and isinstance(item.get("task"), str) and item["task"].strip()
        ]

    if not allow_mentions:
        return []
    return [(match[1], match[2].strip()) for line in visible.splitlines() if (match := _ADDRESS.match(line))]
