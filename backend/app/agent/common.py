"""Agent 各工作流共享的小型纯函数。"""

from __future__ import annotations

from typing import Any


def merge_warnings(*groups: Any) -> list[str]:
    merged: list[str] = []
    for group in groups:
        if not group:
            continue
        for item in group if isinstance(group, list) else [group]:
            if item and item not in merged:
                merged.append(str(item))
    return merged


__all__ = ["merge_warnings"]
