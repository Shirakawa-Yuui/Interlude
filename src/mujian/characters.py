"""角色常量与稳定 ID。"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, List


BUILTIN_CHARACTERS: Dict[str, Dict[str, Any]] = {
    "NARRATION": {
        "canonical_name": "旁白",
        "color": "#7c8b82",
        "is_builtin": True,
        "is_special": True,
        "is_protagonist": False,
        "description": "旁白与未归属的叙述文字",
    },
    "PROTAGONIST": {
        "canonical_name": "主角",
        "color": "#b4523a",
        "is_builtin": True,
        "is_special": True,
        "is_protagonist": False,
        "description": "尚未映射到具体角色名的主角占位",
    },
    "CHOICE": {
        "canonical_name": "选项",
        "color": "#a27a3c",
        "is_builtin": True,
        "is_special": True,
        "is_protagonist": False,
        "description": "分支选项",
    },
    "SYSTEM": {
        "canonical_name": "系统",
        "color": "#6f7d93",
        "is_builtin": True,
        "is_special": True,
        "is_protagonist": False,
        "description": "系统提示、章节标题和演出文字",
    },
    "UNKNOWN": {
        "canonical_name": "未识别",
        "color": "#9b6b7a",
        "is_builtin": True,
        "is_special": True,
        "is_protagonist": False,
        "description": "尚未识别或待人工复核的说话人",
    },
    "MULTI": {
        "canonical_name": "多人",
        "color": "#7b6ca8",
        "is_builtin": True,
        "is_special": True,
        "is_protagonist": False,
        "description": "多人同时发言或混合说话人，单独统计",
    },
}

CHARACTER_PALETTE: List[str] = [
    "#c15f3f",
    "#2f7d73",
    "#bd8a3a",
    "#7664a6",
    "#4e7ea8",
    "#a95168",
    "#5d8c58",
    "#aa6c44",
    "#6377a8",
    "#b07c50",
    "#3f8c94",
    "#8b6a8f",
]


def character_id_for(name: str) -> str:
    digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:10]
    return f"c_{digest}"


def color_for(name: str, builtin_id: str | None = None) -> str:
    if builtin_id and builtin_id in BUILTIN_CHARACTERS:
        return str(BUILTIN_CHARACTERS[builtin_id]["color"])
    # 稳定散列，同一个名字在重跑后保持同色。
    value = int(hashlib.sha1(name.encode("utf-8")).hexdigest()[:8], 16)
    return CHARACTER_PALETTE[value % len(CHARACTER_PALETTE)]

