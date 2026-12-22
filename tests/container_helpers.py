"""V0.9 测试辅助：构造 .scc 清洗包、读取 .sct 标准文本包。"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path
from typing import Any


def scc_base64(data: dict[str, Any]) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("rulepack.json", json.dumps(data, ensure_ascii=False, indent=2))
        zf.writestr("manifest.json", json.dumps({"format": "mujian.cleaning-pack", "format_version": 1}))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def extract_sct(path: Path | str, dest: Path | str) -> Path:
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path) as zf:
        zf.extractall(dest)
    return dest


def read_sct_jsonl(path: Path | str, member: str = "textpack.jsonl") -> list[dict[str, Any]]:
    with zipfile.ZipFile(path) as zf:
        return [json.loads(x) for x in zf.read(member).decode("utf-8").splitlines() if x.strip()]


def read_sct_json(path: Path | str, member: str) -> Any:
    with zipfile.ZipFile(path) as zf:
        return json.loads(zf.read(member).decode("utf-8"))
