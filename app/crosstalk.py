"""展位轮播串音核对核心。

领域约定（与需求逐条对应）：

1. 一个展位登记一次**轮播**：选择一个**已提交（可交片，即无任何漏修缺口）**
   的成片版本，填写**开播时刻** ``start_at`` 与**周期** ``period``，时间统一
   为秒、可带毫秒。周期不得短于成片时长；每轮播放成片 ``[0, film_duration]``，
   片尾 ``[film_duration, period)`` 空档算静音。
2. 登记时把版本当时的**引用与消音**冻结成不可变快照（见 :func:`build_snapshot`）。
   之后版本再改剪（删除引用、删消音、复制新剪）都不改变快照，投诉永远按原记录查。
3. 每条引用只扣**自己的**消音（``mute`` 修补）；打码不影响声音。引用成片区间
   减去其自身消音区间后得到若干有声片。
4. 可补记**停播时刻**；停播之后的播放不再计入。
5. 投诉给出起止时间窗口，找该窗口内**最早一段两边同时有声的重叠**，并给出实际
   重叠时段、双方当时所在的成片时段、以及原素材出处。仅首尾相接（零长度）或
   完全没有重叠时，结论为“未发现串音时段”。投诉可能在开播数小时后，也可对
   同一对轮播反复查询——算法按周期取模，不逐轮展开，与绝对时刻大小无关。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from . import audit as A
from .timeutil import fmt_time

# ---------------------------------------------------------------------------
# 快照：登记轮播时冻结版本的引用与消音
# ---------------------------------------------------------------------------

def build_snapshot(conn: sqlite3.Connection, version_id: int) -> dict[str, Any]:
    """从当前版本表数据构建不可变快照（之后改剪不影响快照内容）。"""
    version = conn.execute(
        "SELECT id, name FROM versions WHERE id = ?", (version_id,)
    ).fetchone()
    if version is None:
        raise KeyError(f"版本 #{version_id} 不存在")

    refs: list[dict[str, Any]] = []
    ref_rows = conn.execute(
        """
        SELECT r.id AS ref_id, r.source_id, s.name AS source_name,
               r.src_start, r.src_end, r.film_start, r.note
        FROM citations r
        JOIN sources s ON s.id = r.source_id
        WHERE r.version_id = ?
        ORDER BY r.id
        """,
        (version_id,),
    ).fetchall()
    for r in ref_rows:
        mutes = conn.execute(
            """
            SELECT film_start, film_end, note
            FROM repairs
            WHERE reference_id = ? AND kind = ?
            ORDER BY film_start
            """,
            (r["ref_id"], A.MUTE),
        ).fetchall()
        film_lo = float(r["film_start"])
        film_hi = film_lo + (float(r["src_end"]) - float(r["src_start"]))
        refs.append(
            {
                "ref_id": int(r["ref_id"]),
                "source_id": int(r["source_id"]),
                "source_name": r["source_name"],
                "src_start": A.round3(r["src_start"]),
                "src_end": A.round3(r["src_end"]),
                "film_start": A.round3(r["film_start"]),
                "film_end": A.round3(film_hi),
                "note": r["note"] or "",
                # 每条引用只扣自己的消音
                "mutes": [
                    {
                        "film_start": A.round3(m["film_start"]),
                        "film_end": A.round3(m["film_end"]),
                        "note": m["note"] or "",
                    }
                    for m in mutes
                ],
            }
        )

    film_starts = [x["film_start"] for x in refs]
    film_ends = [x["film_end"] for x in refs]
    film_duration = A.round3(max(film_ends) - min(film_starts)) if refs else 0.0
    film_origin = A.round3(min(film_starts)) if refs else 0.0
    return {
        "version_id": int(version["id"]),
        "version_name": version["name"],
        # 成片时间轴原点（最早引用的成片起点；常规成片从 0 开始）
        "film_origin": film_origin,
        "film_duration": film_duration,
        "refs": refs,
    }


def serialize_snapshot(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, ensure_ascii=False)


def load_snapshot(raw: str) -> dict[str, Any]:
    return json.loads(raw)


# ---------------------------------------------------------------------------
# 单条轮播：把一条引用的有声片映射到任意播放周期的绝对时间
# ---------------------------------------------------------------------------

def _audible_film_pieces(ref: dict[str, Any]) -> list[tuple[float, float]]:
    """引用成片区间减去该引用自身的消音区间，返回成片时间轴上的有声片。"""
    cuts = [(m["film_start"], m["film_end"]) for m in ref.get("mutes", [])]
    pieces = A.subtract_intervals(ref["film_start"], ref["film_end"], cuts)
    return [(A.round3(lo), A.round3(hi)) for lo, hi in pieces]


def clip_abs_interval(
    carousel: dict[str, Any], film_lo: float, film_hi: float, cycle_index: int
) -> tuple[float, float]:
    """把成片时间轴上的 ``[film_lo, film_hi)`` 映射到第 ``cycle_index`` 轮的绝对时间。"""
    start = float(carousel["start_at"]) + cycle_index * float(carousel["period"])
    origin = float(carousel["snapshot"]["film_origin"])
    return A.round3(start + (film_lo - origin)), A.round3(start + (film_hi - origin))


def _cycle_for_time(carousel: dict[str, Any], t: float) -> int:
    """绝对时刻 ``t`` 落在第几轮（向下取整；开播前为负）。"""
    rel = float(t) - float(carousel["start_at"])
    # floor 除法，负时刻也正确
    return int(rel // float(carousel["period"]))


def _effective_stop(carousel: dict[str, Any]) -> float | None:
    if carousel.get("stop_at") is None:
        return None
    return float(carousel["stop_at"])


def audible_clips_in_window(
    carousel: dict[str, Any], window_lo: float, window_hi: float
) -> list[dict[str, Any]]:
    """枚举一轮播在投诉窗口内（含与窗口相交）的全部有声片。

    返回的每个片段带绝对时间、成片时段与原素材出处，按绝对起点排序。
    片尾空档（``film_duration`` 到 ``period``）天然不产生片段，即算静音。
    """
    window_lo, window_hi = float(window_lo), float(window_hi)
    period = float(carousel["period"])
    start_at = float(carousel["start_at"])
    snapshot = carousel["snapshot"]

    # 轮播整体有效区间：开播 -> 停播（未停播则无限）
    if window_hi <= start_at + A.EPS:
        return []
    eff_lo = max(window_lo, start_at)
    stop = _effective_stop(carousel)
    if stop is not None:
        if eff_lo >= stop - A.EPS:
            return []
        eff_hi = min(window_hi, stop)
    else:
        eff_hi = window_hi
    if eff_hi - eff_lo <= A.EPS:
        return []

    # 只枚举有效区间（已按开播/停播裁剪）覆盖到的轮次；开播前的负轮次不存在，钳到第 0 轮
    first_cycle = max(0, _cycle_for_time(carousel, eff_lo))
    last_cycle = max(0, _cycle_for_time(carousel, eff_hi - A.EPS))

    clips: list[dict[str, Any]] = []
    for cycle_index in range(first_cycle, last_cycle + 1):
        cycle_start = start_at + cycle_index * period
        for ref in snapshot["refs"]:
            for film_lo, film_hi in _audible_film_pieces(ref):
                abs_lo, abs_hi = clip_abs_interval(carousel, film_lo, film_hi, cycle_index)
                if abs_hi <= eff_lo + A.EPS or abs_lo >= eff_hi - A.EPS:
                    continue
                clips.append(
                    {
                        "carousel_id": int(carousel["id"]),
                        "cycle_index": cycle_index,
                        "abs_start": abs_lo,
                        "abs_end": abs_hi,
                        "film_start": film_lo,
                        "film_end": film_hi,
                        # 本轮开播的绝对时刻；轮内偏移 = abs - cycle_start
                        "cycle_start": A.round3(cycle_start),
                        "ref_id": ref["ref_id"],
                        "source_id": ref["source_id"],
                        "source_name": ref["source_name"],
                        "src_start": ref["src_start"],
                        "src_end": ref["src_end"],
                        "ref_note": ref.get("note", ""),
                    }
                )
    clips.sort(key=lambda c: (c["abs_start"], c["abs_end"], c["ref_id"]))
    return clips


# ---------------------------------------------------------------------------
# 双轮播串音：窗口内两边有声片段求交
# ---------------------------------------------------------------------------

def _clip_to_window(clips: list[dict[str, Any]], lo: float, hi: float) -> list[dict[str, Any]]:
    """把与窗口相交的有声片裁剪到窗口 ``[lo, hi)`` 内（保持其余出处信息不变）。"""
    out: list[dict[str, Any]] = []
    for c in clips:
        if c["abs_end"] <= lo + A.EPS or c["abs_start"] >= hi - A.EPS:
            continue
        clipped = dict(c)
        clipped["abs_start"] = A.round3(max(c["abs_start"], lo))
        clipped["abs_end"] = A.round3(min(c["abs_end"], hi))
        out.append(clipped)
    out.sort(key=lambda c: (c["abs_start"], c["abs_end"], c["ref_id"]))
    return out


def find_crosstalk(
    carousel_a: dict[str, Any],
    carousel_b: dict[str, Any],
    window_lo: float,
    window_hi: float,
) -> dict[str, Any]:
    """找投诉窗口内两条轮播最早的有声重叠。

    结论 ``found`` 为 False 的两种情形：完全没有重叠，或仅首尾相接
    （交集长度为 0，按题意不算串音）。
    """
    window_lo = A.round3(window_lo)
    window_hi = A.round3(window_hi)
    clips_a = _clip_to_window(
        audible_clips_in_window(carousel_a, window_lo, window_hi), window_lo, window_hi
    )
    clips_b = _clip_to_window(
        audible_clips_in_window(carousel_b, window_lo, window_hi), window_lo, window_hi
    )
    overlaps: list[dict[str, Any]] = []
    i = j = 0
    na, nb = len(clips_a), len(clips_b)
    while i < na and j < nb:
        ca = clips_a[i]
        cb = clips_b[j]
        lo = max(ca["abs_start"], cb["abs_start"])
        hi = min(ca["abs_end"], cb["abs_end"])
        if hi - lo > A.EPS:  # 零长度（首尾相接）不算串音
            overlaps.append(
                {
                    "overlap_start": A.round3(lo),
                    "overlap_end": A.round3(hi),
                    "duration": A.round3(hi - lo),
                    "side_a": _side_detail(carousel_a, ca, lo, hi),
                    "side_b": _side_detail(carousel_b, cb, lo, hi),
                }
            )
        # 先结束的片段前进；同刻结束则两个都前进
        if ca["abs_end"] < cb["abs_end"] - A.EPS:
            i += 1
        elif cb["abs_end"] < ca["abs_end"] - A.EPS:
            j += 1
        else:
            i += 1
            j += 1

    overlaps.sort(key=lambda o: (o["overlap_start"], o["overlap_end"]))
    found = bool(overlaps)
    result = {
        "found": found,
        "window_start": window_lo,
        "window_end": window_hi,
        "overlap_count": len(overlaps),
        "earliest": overlaps[0] if found else None,
        "overlaps": overlaps,
        "message": (
            f"投诉窗口内发现 {len(overlaps)} 段两边同时有声的重叠，最早一段见下。"
            if found
            else "未发现串音时段：两边在投诉窗口内没有有声重叠（仅首尾相接或完全错开）。"
        ),
    }
    return result


def _side_detail(carousel: dict[str, Any], clip: dict[str, Any], lo: float, hi: float) -> dict[str, Any]:
    """重叠时刻在某一方轮播上的成片时段与原素材出处（按实际重叠 [lo,hi) 裁剪）。"""
    # 绝对重叠边界 -> 该轮内偏移（自本轮开播起）
    offset_lo = A.round3(lo - clip["cycle_start"])
    offset_hi = A.round3(hi - clip["cycle_start"])
    # 轮内偏移 -> 该引用的成片时间轴：引用成片起点 + (轮内偏移 - 引用在轮内的起点)
    in_cycle_ref_lo = A.round3(clip["abs_start"] - clip["cycle_start"])
    overlap_film_lo = A.round3(clip["film_start"] + (offset_lo - in_cycle_ref_lo))
    overlap_film_hi = A.round3(clip["film_start"] + (offset_hi - in_cycle_ref_lo))
    # 成片位置 -> 原片位置（引用内原速映射，斜率 1）
    src_seg_lo = A.round3(
        clip["src_start"] + (overlap_film_lo - clip["film_start"])
    )
    src_seg_hi = A.round3(
        clip["src_start"] + (overlap_film_hi - clip["film_start"])
    )
    return {
        "carousel_id": int(carousel["id"]),
        "booth_id": int(carousel["booth_id"]),
        "booth_name": carousel["booth_name"],
        "cycle_index": clip["cycle_index"],
        "cycle_start": clip["cycle_start"],
        # 该轮内的相对时间（自本轮开播起）
        "cycle_offset_start": offset_lo,
        "cycle_offset_end": offset_hi,
        # 实际重叠对应的双方成片时段
        "film_start": overlap_film_lo,
        "film_end": overlap_film_hi,
        "film_start_fmt": fmt_time(overlap_film_lo),
        "film_end_fmt": fmt_time(overlap_film_hi),
        # 引用整体的成片时段（供对照）
        "ref_film_start": clip["film_start"],
        "ref_film_end": clip["film_end"],
        # 原素材出处
        "source_id": clip["source_id"],
        "source_name": clip["source_name"],
        "src_start": clip["src_start"],
        "src_end": clip["src_end"],
        "src_seg_start": src_seg_lo,
        "src_seg_end": src_seg_hi,
        "ref_id": clip["ref_id"],
        "ref_note": clip["ref_note"],
    }
