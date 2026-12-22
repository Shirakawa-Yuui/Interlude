"""Profile 的发现、加载与校验。解析规则全部来自 YAML，主程序不认识某部作品。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml


BUILTIN_PROFILE_DIR = Path(__file__).resolve().parent / "profiles"
BUILTIN_RULEPACK_DIR = Path(__file__).resolve().parent / "default_rulepacks"
_ACTIONS = {
    "set_speaker",
    "emit",
    "append_text",
    "drop",
    "mark_choice",
    "chapter",
    "extract_ruby",
    "replace",
}


class ProfileError(ValueError):
    pass


@dataclass
class Profile:
    id: str
    name: str
    layout: str
    data: Dict[str, Any]
    source_path: Path

    @property
    def steps(self) -> List[Dict[str, Any]]:
        return self.data.get("steps") or []

    def dump_yaml(self) -> str:
        return yaml.safe_dump(self.data, allow_unicode=True, sort_keys=False, width=110)


def validate_profile(data: Any, source: str = "<profile>") -> None:
    if not isinstance(data, dict):
        raise ProfileError(f"{source}: Profile 顶层必须是映射")
    for key in ("id", "name", "layout", "steps"):
        if not data.get(key):
            raise ProfileError(f"{source}: 缺少字段 {key}")
    steps = data["steps"]
    if not isinstance(steps, list):
        raise ProfileError(f"{source}: steps 必须是列表")
    seen = set()
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ProfileError(f"{source}: steps[{i}] 必须是映射")
        rid = step.get("id")
        if not rid:
            raise ProfileError(f"{source}: steps[{i}] 缺少 id")
        if rid in seen:
            raise ProfileError(f"{source}: 规则 id 重复：{rid}")
        seen.add(rid)
        action = step.get("action")
        if action not in _ACTIONS:
            raise ProfileError(f"{source}: 规则 {rid} 的 action 未知：{action}")
        try:
            re.compile(step.get("match", ""))
        except re.error as exc:
            raise ProfileError(f"{source}: 规则 {rid} 的正则无效：{exc}") from exc


def load_profile_file(path: Path | str) -> Profile:
    p = Path(path).resolve()
    if p.suffix.lower() == ".json":
        from .rulepacks import load_rulepack
        return load_rulepack(p)
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ProfileError(f"无法读取 Profile {p}: {exc}") from exc
    validate_profile(data, str(p))
    return Profile(id=str(data["id"]), name=str(data["name"]), layout=str(data["layout"]), data=data, source_path=p)


def discover_profiles(extra_dir: Optional[Path | str] = None) -> List[Profile]:
    """Discover default / explicitly supplied rulepacks.

    Legacy YAML profiles in ``profiles/`` are migration/reference fixtures and are
    not auto-selected; an example rule must be explicitly selected by the user.
    """
    from .rulepacks import load_rulepack

    profiles: List[Profile] = []
    dirs = [BUILTIN_RULEPACK_DIR]
    if extra_dir:
        dirs.insert(0, Path(extra_dir))
    seen = set()
    for directory in dirs:
        if not directory.exists():
            continue
        for p in sorted(directory.glob("*.rulepack.json")):
            try:
                profile = load_rulepack(p)
            except ValueError:
                continue
            if profile.id not in seen:
                seen.add(profile.id)
                profiles.append(profile)
    return profiles


def load_profile(spec: str, extra_dir: Optional[Path | str] = None) -> Profile:
    """Load a profile by built-in id, a YAML path, or a path to a directory."""
    if not spec or spec == "auto":
        raise ProfileError("auto 模式需要先检测布局")
    candidate = Path(spec).expanduser()
    if candidate.exists() and candidate.is_file():
        return load_profile_file(candidate)
    if candidate.exists() and candidate.is_dir():
        directory = candidate / "config.yaml"
        if directory.exists():
            return load_profile_file(directory)
    for profile in discover_profiles(extra_dir):
        if profile.id == spec:
            return profile
    # 显式按 id 仍可加载旧 YAML（用作迁移/参考，不参与默认自动选择）。
    for p in sorted(BUILTIN_PROFILE_DIR.glob("*.y*ml")):
        try:
            legacy = load_profile_file(p)
        except ProfileError:
            continue
        if legacy.id == spec:
            return legacy
    raise ProfileError(f"未找到 Profile：{spec}")


# 延迟导入，避免 profiles 与 detection 的循环。
import re  # noqa: E402  (used by validate_profile)
