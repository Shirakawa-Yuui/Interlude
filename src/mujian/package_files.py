"""标准包 JSONL 文件的透明存储辅助。

阅读器库内的 ``textpack.jsonl`` 与 ``line_uid_map.jsonl`` 体积大、重复度高，
适合以 gzip 存放；导出的 ``.sct`` 与外部标准包仍然是明文 JSONL。这里的
``path`` 都是“逻辑路径”（如 ``pkg / "textpack.jsonl"``）：如果同目录下存在
``textpack.jsonl.gz`` 则自动读写压缩版本。
"""

from __future__ import annotations

from contextlib import contextmanager
import gzip
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, Iterable, Iterator, List, Optional, Tuple

JSONL_NAMES = ("textpack.jsonl", "line_uid_map.jsonl")

_SCENE_ID_RE = re.compile(rb'"scene_id"\s*:\s*"((?:[^"\\]|\\.)*)"')
_NEEDS_REVIEW_RE = re.compile(rb'"needs_review"\s*:\s*(?:true|1)\b')


def _path(value: Path | str) -> Path:
    return Path(value)


def compressed_path(path: Path | str) -> Path:
    p = _path(path)
    return p.with_name(p.name + ".gz")


def resolve_jsonl_path(path: Path | str) -> Optional[Path]:
    """返回实际存在的文件：明文优先，其次 .gz。"""
    p = _path(path)
    if p.is_file():
        return p
    gz = compressed_path(p)
    if gz.is_file():
        return gz
    return None


def jsonl_exists(path: Path | str) -> bool:
    return resolve_jsonl_path(path) is not None


@contextmanager
def open_jsonl_text(path: Path | str) -> Iterator[Any]:
    """以文本流打逻辑 JSONL 路径（自动识别 gzip）。"""
    actual = resolve_jsonl_path(path)
    if actual is None:
        raise FileNotFoundError(str(path))
    if actual.suffix.lower() == ".gz":
        with gzip.open(actual, "rt", encoding="utf-8") as fh:
            yield fh
    else:
        with actual.open("r", encoding="utf-8") as fh:
            yield fh


def iter_jsonl_records(path: Path | str) -> Iterator[Any]:
    with open_jsonl_text(path) as fh:
        for raw in fh:
            if raw.strip():
                yield json.loads(raw)


def read_jsonl(path: Path | str) -> List[Any]:
    with open_jsonl_text(path) as fh:
        return [json.loads(raw) for raw in fh if raw.strip()]


def write_jsonl(path: Path | str, records: Iterable[Any], *, compress: Optional[bool] = None) -> None:
    """原子写入逻辑 JSONL 路径。

    ``compress=None`` 时沿用已有格式：只有 .gz 存在则继续压缩，否则写明文
    （用于外部标准包 / 流水线输出）。
    """
    p = _path(path)
    gz = compressed_path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    if compress is None:
        compress = gz.is_file() and not p.is_file()
    target = gz if compress else p
    tmp = target.with_name(target.name + f".tmp-{os.getpid()}")
    try:
        if compress:
            with tmp.open("wb") as raw_out:
                with gzip.GzipFile(fileobj=raw_out, mode="wb", compresslevel=6, mtime=0) as out:
                    for rec in records:
                        out.write((json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
        else:
            with tmp.open("w", encoding="utf-8", newline="\n") as out:
                for rec in records:
                    out.write(json.dumps(rec, ensure_ascii=False) + "\n")
        tmp.replace(target)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    other = p if compress else gz
    try:
        other.unlink()
    except FileNotFoundError:
        pass


def filter_jsonl_by_scene(path: Path | str, scene_id: str, *, compresslevel: int = 1) -> Tuple[int, int, int]:
    """流式删除某个章节的文本包行，保留其余行的原始 JSON 字节。

    删除章节不需要解码/重编码 4 万多行 JSON；这里直接按原始字节过滤并按原
    存储格式（明文或 .gz）原子写回。返回 ``(保留行数, 删除行数, 保留的待审行数)``。
    """
    p = _path(path)
    actual = resolve_jsonl_path(p)
    if actual is None:
        raise FileNotFoundError(str(path))
    compressed = actual.suffix.lower() == ".gz"
    target = actual
    tmp = target.with_name(target.name + f".tmp-{os.getpid()}")
    wanted = str(scene_id).encode("utf-8")
    kept = removed = kept_review = 0

    def process(src: Any, dst: Any) -> None:
        nonlocal kept, removed, kept_review
        for raw in src:
            if not raw.strip():
                continue
            match = _SCENE_ID_RE.search(raw)
            is_target = False
            if match:
                token = match.group(1)
                if token == wanted:
                    is_target = True
                elif b"\\" in token:
                    try:
                        is_target = json.loads(b'"' + token + b'"') == scene_id
                    except (ValueError, UnicodeDecodeError):
                        is_target = False
            if is_target:
                removed += 1
                continue
            kept += 1
            if _NEEDS_REVIEW_RE.search(raw):
                kept_review += 1
            dst.write(raw if raw.endswith(b"\n") else raw + b"\n")

    try:
        if compressed:
            with gzip.open(actual, "rb") as src, tmp.open("wb") as raw_out:
                with gzip.GzipFile(fileobj=raw_out, mode="wb", compresslevel=compresslevel, mtime=0) as dst:
                    process(src, dst)
        else:
            with actual.open("rb") as src, tmp.open("wb") as dst:
                process(src, dst)
        tmp.replace(target)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    other = compressed_path(p) if not compressed else p
    try:
        other.unlink()
    except FileNotFoundError:
        pass
    return kept, removed, kept_review


def compress_jsonl(path: Path | str, *, compresslevel: int = 6) -> bool:
    """把明文逻辑 JSONL 原地压缩为 .gz；已压缩或不存在时返回 False。"""
    p = _path(path)
    gz = compressed_path(p)
    if not p.is_file():
        return False
    tmp = gz.with_name(gz.name + f".tmp-{os.getpid()}")
    try:
        with p.open("rb") as src:
            with tmp.open("wb") as raw_out:
                with gzip.GzipFile(fileobj=raw_out, mode="wb", compresslevel=compresslevel, mtime=0) as out:
                    shutil.copyfileobj(src, out, length=1024 * 1024)
        tmp.replace(gz)
        p.unlink()
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return True


def decompress_jsonl(path: Path | str) -> bool:
    """把压缩的 JSONL 还原成标准明文（用于导出 .sct 与外部工具）。"""
    p = _path(path)
    gz = compressed_path(p)
    if not gz.is_file():
        return False
    tmp = p.with_name(p.name + f".tmp-{os.getpid()}")
    try:
        with gzip.open(gz, "rb") as src:
            with tmp.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
        tmp.replace(p)
        gz.unlink()
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return True
