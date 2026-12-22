"""清洗管线：扫描 → 编码 → 布局 → 规则 → 规范化 → 重建 → UID → 文本包。"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import __version__
from .anchors import read_uid_map, rebind_lines, write_uid_map
from .characters import BUILTIN_CHARACTERS, character_id_for, color_for
from .detection import LayoutDetection, detect_layout
from .encoding_resolver import EncodingResolutionError, detect_bytes, resolve_file_encoding
from .engine import SourceDocument, parse_documents
from .profiles import Profile, ProfileError, discover_profiles, load_profile
from .reports import write_report


TEXT_SUFFIXES = {".txt", ".text", ".json", ".jsonl", ".csv", ".tsv"}


class CleanError(RuntimeError):
    pass


def natural_sort_key(value: str) -> Tuple[Tuple[int, Any], ...]:
    parts = re.split(r"(\d+)", value.lower())
    return tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p != "")


def discover_text_files(input_dir: Path | str, recursive: bool = False) -> List[Path]:
    root = Path(input_dir).expanduser().resolve()
    if not root.exists() or not root.is_dir():
        raise CleanError(f"输入目录不存在：{root}")
    iterator = root.rglob("*") if recursive else root.iterdir()
    files = [
        p for p in iterator
        if p.is_file() and p.suffix.lower() in TEXT_SUFFIXES
        and ".git" not in p.parts and "node_modules" not in p.parts
    ]
    # 同一目录下自然排序：ep2 在 ep10 前。
    files.sort(key=lambda p: natural_sort_key(p.relative_to(root).as_posix()))
    if not files:
        raise CleanError(f"在 {root} 中没有发现可清洗的文本文件（{'/'.join(sorted(TEXT_SUFFIXES))}）")
    return files


def _file_override(profile: Optional[Profile], rel_path: str, explicit: Optional[str]) -> Optional[str]:
    if explicit and explicit.strip().lower() not in ("", "auto"):
        return explicit
    if not profile:
        return None
    data = profile.data
    overrides = data.get("encoding_overrides") or {}
    if rel_path in overrides:
        return str(overrides[rel_path])
    enc = str(data.get("encoding", "auto") or "auto")
    if enc.lower() not in ("auto", ""):
        return enc
    return None


def _decode_files(
    root: Path,
    files: Sequence[Path],
    profile: Optional[Profile] = None,
    encoding_override: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[str], List[Dict[str, Any]]]:
    encodings: List[Dict[str, Any]] = []
    texts: List[str] = []
    warnings: List[str] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        override = _file_override(profile, rel, encoding_override)
        try:
            result, text = resolve_file_encoding(path, override=override)
        except EncodingResolutionError as exc:
            raise CleanError(f"{rel}: {exc}") from exc
        info = {"file": rel, **result.to_dict()}
        encodings.append(info)
        texts.append(text)
        for warning in result.warnings:
            warnings.append(f"{rel}: {warning}")
    return encodings, texts, warnings


def scan_directory(
    input_dir: Path | str,
    recursive: bool = False,
    encoding_override: Optional[str] = None,
    extra_profile_dir: Optional[Path | str] = None,
    profile_spec: Optional[str] = None,
) -> Dict[str, Any]:
    root = Path(input_dir).expanduser().resolve()
    files = discover_text_files(root, recursive=recursive)
    profiles = discover_profiles(extra_profile_dir)
    profile: Optional[Profile] = None
    if profile_spec and profile_spec != "auto":
        profile = load_profile(profile_spec, extra_profile_dir)
    encodings, texts, warnings = _decode_files(root, files, profile=profile, encoding_override=encoding_override)
    names = [p.relative_to(root).as_posix() for p in files]
    layout = detect_layout(texts, names, profiles=profiles, extra_dir=extra_profile_dir)
    if profile is None and profile_spec in (None, "auto") and layout.profile_id:
        # 重读一遍，让 Profile 里的 encoding_overrides 生效。
        profile = load_profile(layout.profile_id, extra_profile_dir)
        encodings, texts, warnings = _decode_files(root, files, profile=profile, encoding_override=encoding_override)
    file_infos = []
    for path, text, enc in zip(files, texts, encodings):
        file_infos.append(
            {
                "file": path.relative_to(root).as_posix(),
                "size_bytes": path.stat().st_size,
                "text_lines": len(text.splitlines()),
                "encoding": enc["encoding"],
                "confidence": enc["confidence"],
                "ambiguous": enc["ambiguous"],
                "language": enc["language"],
                "has_bom": enc["has_bom"],
            }
        )
    return {
        "directory": str(root),
        "file_count": len(files),
        "files": file_infos,
        "encodings": encodings,
        "layout": layout.to_dict(),
        "profile": {"id": profile.id, "name": profile.name, "source_path": str(profile.source_path)} if profile else None,
        "warnings": warnings + list(layout.warnings),
    }


def detect_file(path: Path | str, encoding_override: Optional[str] = None,
                extra_profile_dir: Optional[Path | str] = None) -> Dict[str, Any]:
    p = Path(path).expanduser().resolve()
    if not p.exists() or not p.is_file():
        raise CleanError(f"文件不存在：{p}")
    result, text = resolve_file_encoding(p, override=encoding_override)
    layout = detect_layout([text], [p.name], profiles=discover_profiles(extra_profile_dir), extra_dir=extra_profile_dir)
    return {
        "file": str(p),
        "size_bytes": p.stat().st_size,
        "text_lines": len(text.splitlines()),
        "encoding": result.to_dict(),
        "layout": layout.to_dict(),
    }


def slugify(value: str, fallback: str = "game") -> str:
    value = value.strip().lower()
    value = re.sub(r"[^\w\u3400-\u9fff-]+", "-", value, flags=re.UNICODE)
    value = re.sub(r"[-_]{2,}", "-", value).strip("-_.")
    return value[:64] or fallback


def _game_id(root: Path) -> str:
    norm = os.path.normcase(os.path.normpath(str(root)))
    return "g_" + hashlib.sha1(norm.encode("utf-8")).hexdigest()[:10]


def _build_characters(
    game_id: str,
    lines: Sequence[Dict[str, Any]],
    profile: Profile,
    speaker_counts: Dict[str, Dict[str, int]],
) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[str]]:
    cfg = profile.data.get("game") or {}
    display_overrides = cfg.get("builtin_display_names") or {}
    speaker_map = {str(k): str(v) for k, v in (cfg.get("speaker_map") or {}).items()}
    aliases_cfg = cfg.get("aliases") or {}
    protagonist_name = cfg.get("protagonist")
    protagonist_id = character_id_for(str(protagonist_name)) if protagonist_name else None
    real: Dict[str, Dict[str, Any]] = {}
    first_order: Dict[str, int] = {}
    for idx, line in enumerate(lines):
        sid = str(line["speaker_id"])
        if sid in BUILTIN_CHARACTERS:
            continue
        raw = line.get("raw_speaker")
        mapped = speaker_map.get(str(raw), str(raw)) if raw else None
        canonical = mapped if mapped and mapped not in BUILTIN_CHARACTERS else (str(raw) if raw else sid)
        if canonical in BUILTIN_CHARACTERS:
            continue
        entry = real.get(sid)
        if entry is None:
            entry = {
                "id": sid,
                "game_id": game_id,
                "canonical_name": canonical,
                "avatar": None,
                "is_protagonist": canonical == protagonist_name,
                "is_builtin": False,
                "is_special": False,
                "description": "",
                "color": color_for(canonical),
                "aliases": [],
                "line_count": 0,
                "char_count": 0,
            }
            real[sid] = entry
            first_order[sid] = idx
        if raw and str(raw) != canonical:
            entry["aliases"].append({"alias": str(raw), "source": "speaker_map", "confidence": 0.95})
    for canonical, names in aliases_cfg.items():
        cid = character_id_for(str(canonical))
        if cid in real:
            for name in names or []:
                if str(name) != str(canonical):
                    real[cid]["aliases"].append({"alias": str(name), "source": "profile", "confidence": 0.9})

    characters: List[Dict[str, Any]] = []
    for sid, entry in sorted(real.items(), key=lambda kv: first_order.get(kv[0], 10**9)):
        entry["aliases"] = list({a["alias"]: a for a in entry["aliases"]}.values())
        counts = speaker_counts.get(sid, {})
        entry["line_count"] = int(counts.get("lines", 0))
        entry["char_count"] = int(counts.get("chars", 0))
        characters.append(entry)
    for sid, meta in BUILTIN_CHARACTERS.items():
        counts = speaker_counts.get(sid, {})
        entry = {
            "id": sid,
            "game_id": game_id,
            "canonical_name": str(display_overrides.get(sid, meta["canonical_name"])),
            "avatar": None,
            "is_protagonist": bool(meta.get("is_protagonist", False)),
            "is_builtin": True,
            "is_special": True,
            "description": meta.get("description", ""),
            "color": meta.get("color", "#7c8b82"),
            "aliases": [],
            "line_count": int(counts.get("lines", 0)),
            "char_count": int(counts.get("chars", 0)),
        }
        characters.append(entry)
    # 若配置了主角但样本中未出现，也注册实体，便于后续别名与显示名映射。
    if protagonist_id and protagonist_id not in real:
        characters.insert(
            0,
            {
                "id": protagonist_id,
                "game_id": game_id,
                "canonical_name": str(protagonist_name),
                "avatar": None,
                "is_protagonist": True,
                "is_builtin": False,
                "is_special": False,
                "description": "",
                "color": color_for(str(protagonist_name)),
                "aliases": [],
                "line_count": 0,
                "char_count": 0,
            },
        )
    return characters, protagonist_id, str(protagonist_name) if protagonist_name else None


def _build_scenes(
    game_id: str,
    route_id: str,
    docs: Sequence[SourceDocument],
    lines: Sequence[Dict[str, Any]],
    scene_names: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    by_scene: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for line in lines:
        by_scene[str(line["scene_id"])].append(line)
    scenes: List[Dict[str, Any]] = []
    for doc in docs:
        sid = f"{game_id}:scene:{doc.episode_index + 1:03d}"
        scene_lines = by_scene.get(sid, [])
        stem = Path(doc.rel_path).stem
        custom_name = (scene_names or {}).get(doc.rel_path)
        name = str(custom_name or "").strip()[:80] or stem
        scenes.append(
            {
                "id": sid,
                "game_id": game_id,
                "route_id": route_id,
                "name": name,
                "order": doc.episode_index,
                "source_path": doc.rel_path,
                "episode_index": doc.episode_index,
                "line_count": len(scene_lines),
                "char_count": sum(int(x["char_count"]) for x in scene_lines),
                "first_gidx": scene_lines[0]["gidx"] if scene_lines else None,
                "last_gidx": scene_lines[-1]["gidx"] if scene_lines else None,
                "first_line_uid": scene_lines[0]["line_uid"] if scene_lines else None,
                "last_line_uid": scene_lines[-1]["line_uid"] if scene_lines else None,
                "created_at": doc.created_at,
                "updated_at": doc.updated_at,
            }
        )
    return {
        "game_id": game_id,
        "routes": [{"id": route_id, "game_id": game_id, "name": "本篇", "order": 0}],
        "scenes": scenes,
    }


def _write_json(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def _write_jsonl(path: Path, records: Iterable[Dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def clean_directory(
    input_dir: Path | str,
    out_root: Path | str,
    profile_spec: str = "auto",
    rulepack: Optional[Path | str] = None,
    display_name: Optional[str] = None,
    slug: Optional[str] = None,
    recursive: bool = False,
    encoding_override: Optional[str] = None,
    extra_profile_dir: Optional[Path | str] = None,
    developer: Optional[str] = None,
    scene_names: Optional[Dict[str, str]] = None,
    include_paths: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    root = Path(input_dir).expanduser().resolve()
    files = discover_text_files(root, recursive=recursive)
    if include_paths is not None:
        allowed = {str(x) for x in include_paths}
        files = [p for p in files if p.relative_to(root).as_posix() in allowed]
        if not files:
            raise CleanError("没有选择要导入的脏文本章节")
    profiles = discover_profiles(extra_profile_dir)
    # 初次解码用于选 Profile；选完后重读一次，确保 encoding 配置真正生效。
    _, initial_texts, _ = _decode_files(root, files, profile=None, encoding_override=encoding_override)
    names = [p.relative_to(root).as_posix() for p in files]
    detection = detect_layout(initial_texts, names, profiles=profiles, extra_dir=extra_profile_dir)
    if rulepack:
        from .rulepacks import load_rulepack
        profile = load_rulepack(rulepack)
    elif profile_spec == "auto":
        if not detection.profile_id:
            raise CleanError(
                "默认规则无法识别该布局。请先运行 clean scan，或通过 --rulepack 指定规则包。"
            )
        profile = load_profile(detection.profile_id, extra_profile_dir)
    else:
        profile = load_profile(profile_spec, extra_profile_dir)
    encodings, texts, encoding_warnings = _decode_files(
        root, files, profile=profile, encoding_override=encoding_override
    )
    # 用最终解码文本重算检测，报告中给的是实际使用的排布。
    detection = detect_layout(texts, names, profiles=profiles, extra_dir=extra_profile_dir)
    if rulepack or profile_spec != "auto":
        # 用户显式选定了规则：布局报告记录实际采用的规则包，不再提示“无默认 Profile”。
        detection.profile_id = profile.id
        detection.warnings = [w for w in detection.warnings if "Profile" not in w and "--profile" not in w]
    docs = []
    for i, (name, text) in enumerate(zip(names, texts)):
        st = files[i].stat()
        created = datetime.fromtimestamp(st.st_ctime, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        updated = datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        docs.append(SourceDocument(rel_path=name, text=text, episode_index=i, created_at=created, updated_at=updated))

    game_id = _game_id(root)
    route_id = f"{game_id}:route:main"
    name = display_name or str((profile.data.get("game") or {}).get("display_name") or root.name)
    default_slug = slugify(str((profile.data.get("game") or {}).get("slug") or name), fallback=slugify(root.name))
    # slug 可能来自客户端；在真正建目录前统一 slugify 并再次确认路径没有逃出 out_root。
    out_slug = slugify(str(slug), fallback=default_slug) if slug else default_slug
    out_root_resolved = Path(out_root).expanduser().resolve()
    out_dir = (out_root_resolved / out_slug).resolve()
    if out_dir == out_root_resolved or out_root_resolved not in out_dir.parents:
        raise CleanError("清洗输出目录不安全，已拒绝写入")
    out_dir.mkdir(parents=True, exist_ok=True)

    engine = parse_documents(docs, profile, game_id=game_id, route_id=route_id, route_name="本篇")
    lines = engine.lines
    # V0.8：为每句保存原脏文本的上下文（本句对应行上下各 5 行），便于在阅读器查看原句时高亮对比。
    raw_lines_by_path = {doc.rel_path: doc.text.splitlines() for doc in docs}
    for line in lines:
        raw_lines = raw_lines_by_path.get(str(line.get("source_path") or ""), [])
        if not raw_lines:
            line["raw_context"] = []
            continue
        first = max(1, int(line.get("source_line_start") or 1) - 5)
        last = min(len(raw_lines), int(line.get("source_line_end") or line.get("source_line_start") or 1) + 5)
        line["raw_context"] = [{"line_no": i, "text": raw_lines[i - 1]} for i in range(first, last + 1)]
    previous = read_uid_map(out_dir / "line_uid_map.jsonl")
    lines, uid_records, rebind = rebind_lines(lines, previous, game_id=game_id)
    # 映射在回填 UID 后再写入，保证场景和角色统计引用的是最终 UID。
    by_speaker: Dict[str, Dict[str, int]] = defaultdict(lambda: {"lines": 0, "chars": 0})
    for line in lines:
        c = by_speaker[str(line["speaker_id"])]
        c["lines"] += 1
        c["chars"] += int(line["char_count"])
    characters, protagonist_id, protagonist_name = _build_characters(game_id, lines, profile, by_speaker)
    char_by_id = {c["id"]: c for c in characters}
    scenes_obj = _build_scenes(game_id, route_id, docs, lines, scene_names=scene_names)

    raw_counts = Counter()
    for line in lines:
        raw_counts[str(line["source_path"])] += 1
    file_infos: List[Dict[str, Any]] = []
    for fi, path in enumerate(files):
        rel = names[fi]
        file_lines = [x for x in lines if x["source_path"] == rel]
        nonempty = sum(1 for raw in texts[fi].splitlines() if raw.strip())
        file_infos.append(
            {
                "path": rel,
                "encoding": encodings[fi]["encoding"],
                "language": encodings[fi]["language"],
                "nonempty_lines": nonempty,
                "lines": len(file_lines),
                "review_lines": sum(1 for x in file_lines if x["needs_review"]),
            }
        )
    rules = dict(engine.rule_hits)
    emitted_per_rule = Counter(str(x["source_rule"]) for x in lines)
    speaker_counts: List[Dict[str, Any]] = []
    for cid, counts in sorted(by_speaker.items(), key=lambda kv: (-kv[1]["lines"], kv[0])):
        char = char_by_id.get(cid)
        if not char:
            continue
        speaker_counts.append(
            {
                "character_id": cid,
                "name": char["canonical_name"],
                "color": char["color"],
                "is_special": bool(char["is_special"]),
                "line_count": int(counts["lines"]),
                "char_count": int(counts["chars"]),
            }
        )
    total_lines = max(1, len(lines))
    unknown_lines = sum(1 for x in lines if x["speaker_id"] == "UNKNOWN")
    garbled = sum(
        1 for x in lines if "\ufffd" in str(x["text"]) or any(t in str(x["text"]) for t in ("锟斤拷", "Ã", "â€"))
    )
    avg_conf = sum(float(x["confidence"]) for x in lines) / total_lines
    speaker_coverage = sum(1 for x in lines if x["speaker_id"] not in ("UNKNOWN",)) / total_lines
    consecutive_dupes = 0
    for a, b in zip(lines, lines[1:]):
        if a["speaker_id"] == b["speaker_id"] and a["text"] == b["text"]:
            consecutive_dupes += 1

    warnings: List[str] = list(encoding_warnings)
    warnings.extend(detection.warnings)
    warnings.extend(engine.warnings)
    if profile.layout != detection.layout:
        warnings.append(f"指定 Profile 的布局 {profile.layout} 与自动识别 {detection.layout} 不一致，请确认配置。")
    if rebind.get("old_missing", 0):
        warnings.append(f"{rebind['old_missing']} 个旧行锚点未找到对应新行，已保留为待确认。")
    if consecutive_dupes:
        warnings.append(f"发现 {consecutive_dupes} 组同说话人连续重复文本；默认不丢弃，均保留在文本包中。")

    manifest: Dict[str, Any] = {
        "format": "mujian.textpack",
        "format_version": 3,
        "schema": "mujian.textpack.v1",
        "generator": f"mujian {__version__}",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "game": {
            "id": game_id,
            "display_name": name,
            "slug": out_slug,
            "dir_path": str(root),
            "developer": developer or str((profile.data.get("game") or {}).get("developer") or ""),
            # game.aliases 在规则包中是 {角色规范名: [别名...]}；作品级别名不是规则包字段。
            "aliases": [],
            "protagonist_id": protagonist_id,
            "protagonist_name": protagonist_name,
        },
        "profile": {"id": profile.id, "name": profile.name, "layout": profile.layout},
        "counts": {
            "files": len(files),
            "lines": len(lines),
            "characters": len(characters),
            "scenes": len(scenes_obj["scenes"]),
            "physical_nonempty_lines": engine.stats["physical_nonempty_lines"],
            "blank_lines": engine.stats["blank_lines"],
            "review_lines": engine.stats["needs_review"],
        },
        "encodings": encodings,
        "files": file_infos,
        "layout": detection.to_dict(),
        "rebind": rebind,
        "quality": {
            "average_confidence": round(avg_conf, 4),
            "speaker_coverage": round(speaker_coverage, 4),
            "unknown_ratio": round(unknown_lines / total_lines, 4),
            "garbled_suspect_lines": garbled,
            "accounted_nonempty_lines": engine.stats["physical_nonempty_lines"],
            "accounted_nonempty_ratio": 1.0,
            "explicit_dropped_nonempty": engine.stats["dropped_nonempty"],
            "unmatched_nonempty": engine.stats["unmatched_nonempty"],
            "duplicate_candidates_preserved": consecutive_dupes,
            "rule_hits": rules,
            "emitted_per_rule": dict(emitted_per_rule),
            "speaker_counts": speaker_counts,
        },
        "warnings": warnings,
    }

    # 文本包：先写 JSONL，再写配套 JSON/报告/使用的 Profile。
    _write_jsonl(out_dir / "textpack.jsonl", lines)
    _write_json(out_dir / "characters.json", {
        "game_id": game_id,
        "protagonist_id": protagonist_id,
        "characters": characters,
    })
    _write_json(out_dir / "scenes.json", scenes_obj)
    write_uid_map(out_dir / "line_uid_map.jsonl", uid_records)
    if profile.source_path.suffix.lower() == ".json":
        (out_dir / "rulepack.json").write_text(
            json.dumps(profile.data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
    (out_dir / "config.yaml").write_text(profile.dump_yaml(), encoding="utf-8", newline="\n")
    _write_json(out_dir / "manifest.json", manifest)
    (out_dir / "rebind_report.json").write_text(json.dumps(rebind, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_report(out_dir, manifest, lines)
    return {
        "out_dir": str(out_dir),
        "slug": out_slug,
        "game_id": game_id,
        "display_name": name,
        "profile": profile.id,
        "counts": manifest["counts"],
        "review_lines": engine.stats["needs_review"],
        "rebind": rebind["stages"],
        "old_missing": rebind["old_missing"],
        "warnings": warnings,
    }


def resolve_package_dir(path: Path | str) -> Path:
    p = Path(path).expanduser().resolve()
    if (p / "manifest.json").exists():
        return p
    children = [c for c in p.iterdir() if c.is_dir() and (c / "manifest.json").exists()] if p.is_dir() else []
    if len(children) == 1:
        return children[0]
    raise CleanError(f"{p} 不是文本包目录（未找到 manifest.json）")


def load_package(package_dir: Path | str) -> Tuple[Path, Dict[str, Any], List[Dict[str, Any]]]:
    p = resolve_package_dir(package_dir)
    manifest = json.loads((p / "manifest.json").read_text(encoding="utf-8"))
    lines = [
        json.loads(x) for x in (p / "textpack.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()
    ]
    return p, manifest, lines


def regenerate_report(package_dir: Path | str) -> Dict[str, Any]:
    p, manifest, lines = load_package(package_dir)
    path = write_report(p, manifest, lines)
    return {"report": str(path), "lines": len(lines), "review_lines": sum(1 for x in lines if x.get("needs_review"))}


def review_queue(package_dir: Path | str) -> Dict[str, Any]:
    p, manifest, lines = load_package(package_dir)
    queue = [
        {
            "line_uid": x.get("line_uid"),
            "source_path": x.get("source_path"),
            "source_line_start": x.get("source_line_start"),
            "order_in_file": x.get("order_in_file"),
            "raw_speaker": x.get("raw_speaker"),
            "text": x.get("text"),
            "confidence": x.get("confidence"),
            "review_reasons": x.get("review_reasons", []),
            "source_rule": x.get("source_rule"),
        }
        for x in lines if x.get("needs_review")
    ]
    return {
        "package": str(p),
        "game": manifest.get("game", {}).get("display_name"),
        "total_lines": len(lines),
        "queue": queue,
    }


def rebind_package(package_dir: Path | str) -> Dict[str, Any]:
    """Revalidate an existing package's UID map against its textpack (no source text needed)."""
    p, manifest, lines = load_package(package_dir)
    previous = read_uid_map(p / "line_uid_map.jsonl")
    lines, records, report = rebind_lines(lines, previous, game_id=manifest["game"]["id"])
    _write_jsonl(p / "textpack.jsonl", lines)
    write_uid_map(p / "line_uid_map.jsonl", records)
    manifest["rebind"] = report
    _write_json(p / "manifest.json", manifest)
    write_report(p, manifest, lines)
    return {"package": str(p), "report": report}
