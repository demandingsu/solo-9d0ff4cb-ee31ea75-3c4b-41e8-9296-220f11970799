"""核对核心：原速映射、缺口求差、版本间修补继承。

核心约定（与需求一一对应）：

1. 每条声画引用 ``R`` 记录原片区间 ``[src_start, src_end]`` 与成片起点
   ``film_start``，原速播放，因此成片区间为
   ``[film_start, film_start + (src_end - src_start)]``，映射斜率恒为 1：
   ``t_film = film_start + (t_src - src_start)``。
2. 原片禁用段分两类：``video``（画段，撤回画面）只能由 ``mask``（打码）抵；
   ``audio``（声段，撤回声音）只能由 ``mute``（消音）抵。类型不匹配的修补
   一律不参与抵扣——打码不抵声段，消音不抵画段。
3. 修补按引用登记，只在该引用映射出的成片区间内抵扣；同一原素材被重复引用
   （多次出现）时，每个引用实例各自产生缺口、各自需要修补。
4. 新版本继承旧修补时，只认“成片位置 + 原片出处”完全一致的引用元组
   ``(source_id, src_start, src_end, film_start)``；剪掉后移位/重新录入/
   删除后新增的引用匹配不上，其修补不继承，必须重新登记。
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime
from typing import Any

from .timeutil import fmt_time

EPS = 1e-6

VIDEO = "video"
AUDIO = "audio"
MASK = "mask"
MUTE = "mute"

# 禁用段类型 -> 能抵扣它的修补类型
REQUIRED_REPAIR_KIND = {VIDEO: MASK, AUDIO: MUTE}

KIND_LABEL = {VIDEO: "画面禁用", AUDIO: "声音禁用"}
GAP_LABEL = {VIDEO: "画面漏打码", AUDIO: "声音漏消音"}
REPAIR_LABEL = {MASK: "打码", MUTE: "消音"}
REPAIR_FOR_KIND = {MASK: VIDEO, MUTE: AUDIO}


# ---------------------------------------------------------------------------
# 区间运算
# ---------------------------------------------------------------------------

def subtract_intervals(lo: float, hi: float, cuts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """从区间 ``[lo, hi]`` 中减去若干修补区间的并集，返回剩余片。"""
    pieces: list[tuple[float, float]] = [(float(lo), float(hi))]
    normalized: list[tuple[float, float]] = []
    for c_lo, c_hi in cuts:
        c_lo, c_hi = float(c_lo), float(c_hi)
        if c_hi - c_lo > EPS:
            normalized.append((c_lo, c_hi))
    for c_lo, c_hi in sorted(normalized, key=lambda x: x[0]):
        next_pieces: list[tuple[float, float]] = []
        for x, y in pieces:
            if c_hi <= x + EPS or c_lo >= y - EPS:
                # 不相交
                next_pieces.append((x, y))
                continue
            if c_lo > x + EPS:
                next_pieces.append((x, min(c_lo, y)))
            if c_hi < y - EPS:
                next_pieces.append((max(c_hi, x), y))
        pieces = [(x, y) for x, y in next_pieces if y - x > EPS]
    return pieces


def intervals_overlap(a_lo: float, a_hi: float, b_lo: float, b_hi: float) -> bool:
    return a_hi > b_lo + EPS and b_hi > a_lo + EPS


def round3(x: float) -> float:
    return round(float(x) + 0.0, 3)


def reference_tuple(r: sqlite3.Row | dict) -> tuple[int, float, float, float]:
    return (
        int(r["source_id"]),
        round3(r["src_start"]),
        round3(r["src_end"]),
        round3(r["film_start"]),
    )


# ---------------------------------------------------------------------------
# 单引用核算
# ---------------------------------------------------------------------------

def compute_ref_items(
    ref: dict[str, Any],
    forbidden_rows: list[sqlite3.Row] | list[dict[str, Any]],
    repair_rows: list[sqlite3.Row] | list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """计算一条引用下每个相交禁用段的映射区间与未覆盖片。"""
    items: list[dict[str, Any]] = []
    for f in forbidden_rows:
        if int(f["source_id"]) != int(ref["source_id"]):
            continue
        lo = max(float(ref["src_start"]), float(f["src_start"]))
        hi = min(float(ref["src_end"]), float(f["src_end"]))
        if hi - lo <= EPS:
            continue
        # 原速映射（斜率 1）
        film_lo = float(ref["film_start"]) + (lo - float(ref["src_start"]))
        film_hi = float(ref["film_start"]) + (hi - float(ref["src_start"]))
        need = REQUIRED_REPAIR_KIND[f["kind"]]

        matching_repairs = [p for p in repair_rows if p["kind"] == need]
        cuts = [(float(p["film_start"]), float(p["film_end"])) for p in matching_repairs]
        uncovered = subtract_intervals(film_lo, film_hi, cuts)

        covering_ids = [
            int(p["id"])
            for p in matching_repairs
            if intervals_overlap(film_lo, film_hi, float(p["film_start"]), float(p["film_end"]))
        ]
        items.append(
            {
                "forbidden_id": int(f["id"]),
                "kind": f["kind"],
                "kind_label": KIND_LABEL[f["kind"]],
                "forbidden_note": f["note"] or "",
                "src_lo": round3(lo),
                "src_hi": round3(hi),
                "film_lo": round3(film_lo),
                "film_hi": round3(film_hi),
                "need_repair": need,
                "need_repair_label": REPAIR_LABEL[need],
                "covered": not uncovered,
                "covering_repair_ids": covering_ids,
                "uncovered": [
                    {"film_start": round3(a), "film_end": round3(b), "duration": round3(b - a)}
                    for a, b in uncovered
                ],
            }
        )
    items.sort(key=lambda it: (it["film_lo"], 0 if it["kind"] == VIDEO else 1))
    return items


# ---------------------------------------------------------------------------
# 整版核算
# ---------------------------------------------------------------------------

def build_audit(conn: sqlite3.Connection, version_id: int) -> dict[str, Any]:
    version_row = conn.execute(
        "SELECT * FROM versions WHERE id = ?", (version_id,)
    ).fetchone()
    if version_row is None:
        raise KeyError(f"版本 #{version_id} 不存在")

    version = dict(version_row)
    raw_report = version.pop("carry_report", None)
    carry_report = None
    if raw_report:
        try:
            carry_report = json.loads(raw_report)
        except (json.JSONDecodeError, TypeError):
            carry_report = {"raw": raw_report}

    ref_rows = conn.execute(
        """
        SELECT r.*, s.name AS source_name, s.duration AS source_duration
        FROM citations r
        JOIN sources s ON s.id = r.source_id
        WHERE r.version_id = ?
        ORDER BY r.id
        """,
        (version_id,),
    ).fetchall()

    forbidden_rows = conn.execute(
        "SELECT * FROM forbidden_segments ORDER BY id"
    ).fetchall()

    # 标记同一版本内的重复引用：
    #  - exact 元组完全相同（含成片位置）：疑似重复录入
    #  - provenance 相同（同素材同原片区间，但成片位置不同）：同段重复使用
    tuple_groups: dict[tuple, list[int]] = defaultdict(list)
    provenance_groups: dict[tuple, list[int]] = defaultdict(list)
    for r in ref_rows:
        tuple_groups[reference_tuple(r)].append(int(r["id"]))
        provenance_key = (int(r["source_id"]), round3(r["src_start"]), round3(r["src_end"]))
        provenance_groups[provenance_key].append(int(r["id"]))
    duplicate_ids: set[int] = set()
    reuse_count: dict[int, int] = {}
    for ids in tuple_groups.values():
        if len(ids) > 1:
            duplicate_ids.update(ids)
    for ids in provenance_groups.values():
        if len(ids) > 1:
            for rid in ids:
                reuse_count[rid] = len(ids)

    refs_out: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    matched_forbidden_ids: set[int] = set()

    for row in ref_rows:
        ref = dict(row)
        src_len = float(ref["src_end"]) - float(ref["src_start"])
        ref["duration"] = round3(src_len)
        ref["film_end"] = round3(float(ref["film_start"]) + src_len)
        ref["duplicate"] = int(ref["id"]) in duplicate_ids
        ref["reuse_count"] = reuse_count.get(int(ref["id"]), 1)

        repair_rows = conn.execute(
            "SELECT * FROM repairs WHERE reference_id = ? ORDER BY id", (ref["id"],)
        ).fetchall()
        ref["repairs"] = [dict(p) for p in repair_rows]
        ref["repairs_by_kind"] = {
            MASK: [p for p in ref["repairs"] if p["kind"] == MASK],
            MUTE: [p for p in ref["repairs"] if p["kind"] == MUTE],
        }

        items = compute_ref_items(ref, forbidden_rows, repair_rows)
        ref["required_items"] = items
        for item in items:
            matched_forbidden_ids.add(item["forbidden_id"])
            for piece in item["uncovered"]:
                gaps.append(
                    {
                        "kind": item["kind"],
                        "kind_label": item["kind_label"],
                        "gap_label": GAP_LABEL[item["kind"]],
                        "film_start": piece["film_start"],
                        "film_end": piece["film_end"],
                        "duration": piece["duration"],
                        "reference_id": int(ref["id"]),
                        "reference_label": f"引用 #{ref['id']}",
                        "source_id": int(ref["source_id"]),
                        "source_name": ref["source_name"],
                        "src_lo": item["src_lo"],
                        "src_hi": item["src_hi"],
                        "forbidden_id": item["forbidden_id"],
                        "forbidden_note": item["forbidden_note"],
                        "ref_src_start": round3(ref["src_start"]),
                        "ref_src_end": round3(ref["src_end"]),
                        "ref_film_start": round3(ref["film_start"]),
                    }
                )
        refs_out.append(ref)

    gaps.sort(key=lambda g: (g["film_start"], 0 if g["kind"] == VIDEO else 1, g["reference_id"]))

    # 提示：禁用段存在于被引用素材上，但与本版任何引用区间都不相交
    warnings: list[dict[str, Any]] = []
    for f in forbidden_rows:
        if int(f["id"]) in matched_forbidden_ids:
            continue
        used_here = any(int(r["source_id"]) == int(f["source_id"]) for r in ref_rows)
        if used_here:
            source = conn.execute(
                "SELECT name FROM sources WHERE id = ?", (f["source_id"],)
            ).fetchone()
            warnings.append(
                {
                    "type": "forbidden_outside_ref",
                    "message": (
                        f"《{source['name'] if source else '?'}》的"
                        f"{'画段' if f['kind'] == VIDEO else '声段'} "
                        f"{fmt_time(f['src_start'])}–{fmt_time(f['src_end'])} "
                        f"与本版任何引用区间都不相交，不会出现在成片中。"
                    ),
                }
            )

    video_gaps = [g for g in gaps if g["kind"] == VIDEO]
    audio_gaps = [g for g in gaps if g["kind"] == AUDIO]
    audit = {
        "version": version,
        "carry_report": carry_report,
        "refs": refs_out,
        "gaps": gaps,
        "warnings": warnings,
        "duplicate_ref_ids": sorted(duplicate_ids),
        "reuse_counts": {str(rid): n for rid, n in sorted(reuse_count.items())},
        "gap_count": len(gaps),
        "video_gap_count": len(video_gaps),
        "audio_gap_count": len(audio_gaps),
        "missing_video_seconds": round3(sum(g["duration"] for g in video_gaps)),
        "missing_audio_seconds": round3(sum(g["duration"] for g in audio_gaps)),
        "deliverable": len(gaps) == 0,
    }
    return audit


# ---------------------------------------------------------------------------
# 版本复制 / 修补继承
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def fork_version(conn: sqlite3.Connection, src_version_id: int, name: str | None) -> tuple[int, dict[str, Any]]:
    """从母版复制一个改剪版本：引用全部复制；修补因坐标完全一致而全部继承。"""
    src = conn.execute("SELECT * FROM versions WHERE id = ?", (src_version_id,)).fetchone()
    if src is None:
        raise ValueError(f"母版版本 #{src_version_id} 不存在")
    if not name or not name.strip():
        name = f"{src['name']} 改剪副本"

    cur = conn.execute(
        "INSERT INTO versions (name, parent_id, note) VALUES (?, ?, ?)",
        (name.strip(), src_version_id, "由母版复制生成；删除引用即视为剪掉，重新录入的引用需重新登记修补"),
    )
    dst_id = int(cur.lastrowid)

    id_map: dict[int, int] = {}
    src_refs = conn.execute(
        "SELECT * FROM citations WHERE version_id = ? ORDER BY id", (src_version_id,)
    ).fetchall()
    for r in src_refs:
        cur = conn.execute(
            """
            INSERT INTO citations
                (version_id, source_id, src_start, src_end, film_start, note, lineage_ref_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (dst_id, r["source_id"], r["src_start"], r["src_end"], r["film_start"],
             r["note"], r["id"]),
        )
        id_map[int(r["id"])] = int(cur.lastrowid)

    carried: list[dict[str, Any]] = []
    src_repairs = conn.execute(
        """
        SELECT p.* FROM repairs p
        JOIN citations r ON r.id = p.reference_id
        WHERE r.version_id = ? ORDER BY p.id
        """,
        (src_version_id,),
    ).fetchall()
    for p in src_repairs:
        new_ref_id = id_map[int(p["reference_id"])]
        cur = conn.execute(
            """
            INSERT INTO repairs (reference_id, kind, film_start, film_end, note, origin_repair_id)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (new_ref_id, p["kind"], p["film_start"], p["film_end"], p["note"], p["id"]),
        )
        carried.append(
            {
                "repair_id": int(cur.lastrowid),
                "origin_repair_id": int(p["id"]),
                "reference_id": new_ref_id,
                "kind": p["kind"],
                "kind_label": REPAIR_LABEL[p["kind"]],
                "film_start": round3(p["film_start"]),
                "film_end": round3(p["film_end"]),
            }
        )

    report = {
        "mode": "fork",
        "at": _now(),
        "from_version_id": src_version_id,
        "from_version_name": src["name"],
        "to_version_id": dst_id,
        "carried": carried,
        "skipped": [],
        "message": f"已复制 {len(id_map)} 条引用、{len(carried)} 条修补；复制后删除引用再重新加回的部分不会自动带修补。",
    }
    conn.execute(
        "UPDATE versions SET carry_report = ? WHERE id = ?",
        (json.dumps(report, ensure_ascii=False), dst_id),
    )
    conn.commit()
    return dst_id, report


def inherit_repairs(conn: sqlite3.Connection, src_version_id: int, dst_version_id: int) -> dict[str, Any]:
    """把源版本的修补按坐标匹配继承到目标版本。

    匹配条件：目标版本中存在引用元组
    ``(source_id, src_start, src_end, film_start)`` 与修补所属源引用完全相同。
    匹配不上的修补进入 ``skipped``，需在目标版本重新登记。
    """
    if int(src_version_id) == int(dst_version_id):
        raise ValueError("不能从同一版本继承修补")
    src_v = conn.execute("SELECT * FROM versions WHERE id = ?", (src_version_id,)).fetchone()
    dst_v = conn.execute("SELECT * FROM versions WHERE id = ?", (dst_version_id,)).fetchone()
    if src_v is None:
        raise ValueError(f"来源版本 #{src_version_id} 不存在")
    if dst_v is None:
        raise ValueError(f"目标版本 #{dst_version_id} 不存在")

    dst_refs = conn.execute(
        "SELECT * FROM citations WHERE version_id = ? ORDER BY id", (dst_version_id,)
    ).fetchall()
    index: dict[tuple, list[sqlite3.Row]] = defaultdict(list)
    for r in dst_refs:
        index[reference_tuple(r)].append(r)

    old_repairs = conn.execute(
        """
        SELECT p.id AS repair_id, p.kind AS kind,
               p.film_start AS repair_film_start, p.film_end AS repair_film_end,
               p.note AS repair_note, p.origin_repair_id AS origin_repair_id,
               r.source_id AS source_id, r.src_start AS ref_src_start,
               r.src_end AS ref_src_end, r.film_start AS ref_film_start,
               r.id AS source_ref_id, s.name AS source_name
        FROM repairs p
        JOIN citations r ON r.id = p.reference_id
        JOIN sources s ON s.id = r.source_id
        WHERE r.version_id = ?
        ORDER BY p.id
        """,
        (src_version_id,),
    ).fetchall()

    carried: list[dict[str, Any]] = []
    already: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for p in old_repairs:
        key = (
            int(p["source_id"]),
            round3(p["ref_src_start"]),
            round3(p["ref_src_end"]),
            round3(p["ref_film_start"]),
        )
        candidates = index.get(key)
        base = {
            "origin_repair_id": int(p["repair_id"]),
            "kind": p["kind"],
            "kind_label": REPAIR_LABEL[p["kind"]],
            "film_start": round3(p["repair_film_start"]),
            "film_end": round3(p["repair_film_end"]),
            "source_name": p["source_name"],
            "source_range": [round3(p["ref_src_start"]), round3(p["ref_src_end"])],
            "source_film_start": round3(p["ref_film_start"]),
        }
        if not candidates:
            skipped.append(
                {
                    **base,
                    "reason": "目标版本中没有“原素材 + 原片起止 + 成片起点”完全一致的引用："
                             "该段可能已被剪掉、移位或剪掉后重新录入，修补须重新登记。",
                }
            )
            continue

        dst_ref = candidates[0]
        dup = conn.execute(
            """
            SELECT id FROM repairs
            WHERE reference_id = ? AND kind = ? AND film_start = ? AND film_end = ?
              AND origin_repair_id = ?
            """,
            (dst_ref["id"], p["kind"], p["repair_film_start"], p["repair_film_end"],
             p["repair_id"]),
        ).fetchone()
        if dup is not None:
            already.append({**base, "repair_id": int(dup["id"]), "reference_id": int(dst_ref["id"])})
            continue

        cur = conn.execute(
            """
            INSERT INTO repairs (reference_id, kind, film_start, film_end, note, origin_repair_id)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (int(dst_ref["id"]), p["kind"], p["repair_film_start"], p["repair_film_end"],
             p["repair_note"], int(p["repair_id"])),
        )
        carried.append(
            {
                **base,
                "repair_id": int(cur.lastrowid),
                "reference_id": int(dst_ref["id"]),
                "matched_reference_id": int(dst_ref["id"]),
                "reason": "成片位置与原片出处均未变，修补区间原样保留。",
            }
        )

    report = {
        "mode": "inherit",
        "at": _now(),
        "from_version_id": int(src_version_id),
        "from_version_name": src_v["name"],
        "to_version_id": int(dst_version_id),
        "to_version_name": dst_v["name"],
        "carried": carried,
        "already": already,
        "skipped": skipped,
        "message": (
            f"继承完成：保留 {len(carried)} 条、已存在 {len(already)} 条、"
            f"未匹配需重新登记 {len(skipped)} 条。"
        ),
    }
    conn.execute(
        "UPDATE versions SET carry_report = ? WHERE id = ?",
        (json.dumps(report, ensure_ascii=False), dst_version_id),
    )
    conn.commit()
    return report
