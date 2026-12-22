"""持久行 UID 与重新导入时的逐级锚点恢复。"""

from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


_UID_RE = re.compile(r"^L(\d+)_([0-9a-f]{6})$")


def text_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def new_line_uid(sequence: int, game_id: str, source_path: str, order: int, text: str) -> str:
    seed = f"{game_id}|{sequence}|{source_path}|{order}|{text}".encode("utf-8")
    return f"L{sequence:07d}_{hashlib.sha1(seed).hexdigest()[:6]}"


def _similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if not a or not b:
        return 0.0
    # 长行只取前 240 字符计算，足够区分重排且避免极端长行的平方级耗时。
    return SequenceMatcher(None, a[:240], b[:240], autojunk=False).ratio()


def make_map_record(line: Dict[str, Any], anchor_status: str, matched_stage: Optional[str] = None,
                    similarity: Optional[float] = None, previous_line_uid: Optional[str] = None) -> Dict[str, Any]:
    text = str(line.get("text", ""))
    rec: Dict[str, Any] = {
        "line_uid": line["line_uid"],
        "source_path": line.get("source_path", ""),
        "order_in_file": line.get("order_in_file", 0),
        "gidx": line.get("gidx", 0),
        "text_hash": text_hash(text),
        "raw_hash": text_hash(str(line.get("raw_text", ""))),
        "text_prefix": text[:80],
        "anchor_status": anchor_status,
        "matched_stage": matched_stage or anchor_status,
    }
    if similarity is not None:
        rec["similarity"] = round(float(similarity), 4)
    if previous_line_uid is not None:
        rec["previous_line_uid"] = previous_line_uid
    return rec


def read_uid_map(path: Path | str) -> Optional[List[Dict[str, Any]]]:
    p = Path(path)
    if not p.exists():
        return None
    records: List[Dict[str, Any]] = []
    for raw in p.read_text(encoding="utf-8").splitlines():
        if raw.strip():
            try:
                records.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
    return records


def write_uid_map(path: Path | str, records: Sequence[Dict[str, Any]]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _next_sequence(previous: Sequence[Dict[str, Any]]) -> int:
    highest = 0
    for rec in previous:
        m = _UID_RE.match(str(rec.get("line_uid", "")))
        if m:
            highest = max(highest, int(m.group(1)))
    return highest + 1


def rebind_lines(
    lines: List[Dict[str, Any]],
    previous: Optional[Sequence[Dict[str, Any]]],
    game_id: str,
    order_min_similarity: float = 0.55,
    nearby_window: int = 12,
    nearby_min_similarity: float = 0.68,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """Assign persistent UIDs to new lines with staged one-to-one matching.

    ``lines`` is mutated by adding ``line_uid`` and ``anchor_status``. The
    returned report keeps unmatched old anchors visible as "pending".
    """
    old_records = list(previous or [])
    old_by_uid: Dict[str, Dict[str, Any]] = {str(r.get("line_uid")): r for r in old_records if r.get("line_uid")}
    new_n = len(lines)
    new_to_old: Dict[int, Dict[str, Any]] = {}
    old_used = set()
    match_info: Dict[int, Tuple[str, float, str]] = {}

    def accept(new_i: int, rec: Dict[str, Any], stage: str, sim: float) -> None:
        new_to_old[new_i] = rec
        old_used.add(str(rec.get("line_uid")))
        match_info[new_i] = (stage, sim, str(rec.get("line_uid")))

    # 1) UID 完全匹配：仅当新行已带有旧 UID（例如重导已清洗文本包）。
    for i, line in enumerate(lines):
        uid = line.get("line_uid")
        if uid and uid in old_by_uid and uid not in old_used:
            accept(i, old_by_uid[uid], "matched_uid", 1.0)

    # 2) (source_path, order_in_file)：以文本相似度作护栏，避免首行插入后整段错位。
    old_by_path_order: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    for rec in old_records:
        old_by_path_order.setdefault((str(rec.get("source_path", "")), int(rec.get("order_in_file", -1))), []).append(rec)
    for i, line in enumerate(lines):
        if i in new_to_old:
            continue
        key = (str(line.get("source_path", "")), int(line.get("order_in_file", -1)))
        candidates = [r for r in old_by_path_order.get(key, []) if str(r.get("line_uid")) not in old_used]
        if not candidates:
            continue
        best = max(
            candidates,
            key=lambda r: (
                _similarity(str(r.get("text_prefix", "")), str(line.get("text", ""))[:80]),
                str(r.get("line_uid")) == str(line.get("line_uid")),
            ),
        )
        sim = _similarity(str(best.get("text_prefix", "")), str(line.get("text", ""))[:80])
        if sim >= order_min_similarity:
            accept(i, best, "matched_order", sim)

    # 3) 路径 + 序号附近，按文本相似度全局贪心一对一匹配。
    # 先按 (path, order) 建索引，只查看序号窗口内的旧锚点，避免 O(N²)。
    old_by_path_order_multi: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    for rec in old_records:
        old_by_path_order_multi.setdefault(
            (str(rec.get("source_path", "")), int(rec.get("order_in_file", -1))), []
        ).append(rec)
    nearby_candidates: List[Tuple[float, int, int, int, int, str, Dict[str, Any]]] = []
    for i, line in enumerate(lines):
        if i in new_to_old:
            continue
        path = str(line.get("source_path", ""))
        order = int(line.get("order_in_file", -1))
        new_text = str(line.get("text", ""))[:240]
        for other_order in range(order - nearby_window, order + nearby_window + 1):
            if other_order == order:
                continue
            for rec in old_by_path_order_multi.get((path, other_order), []):
                uid = str(rec.get("line_uid"))
                if uid in old_used:
                    continue
                sim = _similarity(str(rec.get("text_prefix", "")), new_text)
                if sim >= nearby_min_similarity:
                    nearby_candidates.append(
                        (-sim, abs(other_order - order), order, other_order, i, uid, rec)
                    )
    if nearby_candidates:
        nearby_candidates.sort(key=lambda c: (c[0], c[1], c[2], c[3], c[4], c[5]))
        for _neg_sim, _diff, _order, _old_order, i, uid, rec in nearby_candidates:
            if i in new_to_old or uid in old_used:
                continue
            accept(i, rec, "matched_nearby", -_neg_sim)

    # 4) 文本哈希（同游戏内、忽略换行/路径变更），多个相同文本时选位置最近的。
    old_by_hash: Dict[str, List[Dict[str, Any]]] = {}
    for rec in old_records:
        old_by_hash.setdefault(str(rec.get("text_hash", "")), []).append(rec)
    for i, line in enumerate(lines):
        if i in new_to_old:
            continue
        h = text_hash(str(line.get("text", "")))
        pool = [r for r in old_by_hash.get(h, []) if str(r.get("line_uid")) not in old_used]
        if not pool:
            continue
        order = int(line.get("order_in_file", -1))
        path = str(line.get("source_path", ""))
        best = min(
            pool,
            key=lambda r: (
                str(r.get("source_path", "")) != path,
                abs(int(r.get("order_in_file", -1)) - order),
                int(r.get("gidx", 0)),
            ),
        )
        accept(i, best, "matched_text", 1.0)

    # 5) 仍未匹配的新行分配新 UID；旧锚点不静默消失，列在 pending 中。
    seq = _next_sequence(old_records)
    if not old_records:
        seq = max(seq, 1)
    records: List[Dict[str, Any]] = []
    for i, line in enumerate(lines):
        if i in new_to_old:
            rec = new_to_old[i]
            uid = str(rec["line_uid"])
            stage, sim, prev_uid = match_info[i]
            line["line_uid"] = uid
            line["anchor_status"] = stage
            records.append(make_map_record(line, stage, stage, sim, prev_uid))
        else:
            uid = new_line_uid(seq, game_id, str(line.get("source_path", "")), int(line.get("order_in_file", 0)),
                               str(line.get("text", "")))
            seq += 1
            line["line_uid"] = uid
            line["anchor_status"] = "new"
            records.append(make_map_record(line, "new", "new", None, None))

    missing = [r for r in old_records if str(r.get("line_uid")) not in old_used]
    counts = Counter(stage for stage, _, _ in match_info.values())
    counts["new"] = len(lines) - len(new_to_old)
    report: Dict[str, Any] = {
        "game_id": game_id,
        "new_total": new_n,
        "old_total": len(old_records),
        "matched_total": len(new_to_old),
        "stages": {
            "matched_uid": counts.get("matched_uid", 0),
            "matched_order": counts.get("matched_order", 0),
            "matched_nearby": counts.get("matched_nearby", 0),
            "matched_text": counts.get("matched_text", 0),
            "new": counts.get("new", 0),
        },
        "old_missing": len(missing),
        "old_pending": [
            {
                "line_uid": r.get("line_uid"),
                "source_path": r.get("source_path"),
                "order_in_file": r.get("order_in_file"),
                "gidx": r.get("gidx"),
                "text_prefix": r.get("text_prefix"),
            }
            for r in missing
        ],
    }
    return lines, records, report
