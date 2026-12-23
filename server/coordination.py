"""Channel-local coordinator selection shared by team preparation flows."""

from __future__ import annotations


def coordinator_instructions(enabled: bool, names: list[str] | None = None, selected: str = "") -> str:
    if not enabled or (names is not None and len(names) <= 2):
        return '统筹者已关闭；coordinator_name 必须为空字符串。保留成员正常的角色分工。\n'
    if selected:
        if names is not None and selected not in names:
            raise ValueError("指定的统筹者必须是当前成员")
        requirement = f'用户已指定 @{selected} 为统筹者，coordinator_name 必须返回 "{selected}"。'
    elif names is None:
        requirement = '如果生成的 Agent 成员超过两位，coordinator_name 必须为最适合统筹的一位现有成员的 name；否则为空字符串。'
    else:
        requirement = '请选择一位最适合统筹的现有成员，将其原调用名写入 coordinator_name。已有合适的统筹者时优先保留。'
    return (
        requirement + '统筹者负责目标确认、任务拆分、分工、协调依赖、跟进进度和汇总成果。'
        '统筹职责会由群聊运行时自动附加；请保留成员原有专业角色与职责，coordinator_name 单独表示统筹身份。\n'
    )


def choose_coordinator(names: list[str], enabled: bool, *, selected: str = "", suggested=None, previous=None) -> str:
    """Use the user's selection, model recommendation or a stable fallback."""
    if not enabled or len(names) <= 2:
        return ""
    if selected and selected not in names:
        raise ValueError("指定的统筹者必须是当前成员")
    for candidate in (selected, suggested, previous):
        if isinstance(candidate, str) and candidate in names:
            return candidate
    return names[0]
