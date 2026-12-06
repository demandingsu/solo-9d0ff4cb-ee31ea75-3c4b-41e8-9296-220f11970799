"""业务写操作与输入校验。路由层（HTML 表单 / JSON API）共用本模块。"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from . import audit as A
from .timeutil import parse_time


class ValidationError(ValueError):
    """输入不合法，路由层映射为 400 / 表单错误提示。"""


def _parse(value: Any, label: str) -> float:
    try:
        return parse_time(value, label)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def _require_source(conn: sqlite3.Connection, source_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
    if row is None:
        raise ValidationError(f"原素材 #{source_id} 不存在")
    return row


def _require_version(conn: sqlite3.Connection, version_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM versions WHERE id = ?", (version_id,)).fetchone()
    if row is None:
        raise ValidationError(f"剪辑版本 #{version_id} 不存在")
    return row


def _require_reference(conn: sqlite3.Connection, reference_id: int) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT r.*, s.duration AS source_duration
        FROM citations r JOIN sources s ON s.id = r.source_id
        WHERE r.id = ?
        """,
        (reference_id,),
    ).fetchone()
    if row is None:
        raise ValidationError(f"引用 #{reference_id} 不存在")
    return row


# ---------------------------------------------------------------------------
# 原素材与禁用段
# ---------------------------------------------------------------------------

def create_source(conn: sqlite3.Connection, name: str, duration: Any = None, note: str = "") -> int:
    name = (name or "").strip()
    if not name:
        raise ValidationError("原素材名称不能为空")
    dur = None
    if duration not in (None, ""):
        dur = _parse(duration, "素材时长")
        if dur <= 0:
            raise ValidationError("素材时长必须大于 0")
    cur = conn.execute(
        "INSERT INTO sources (name, duration, note) VALUES (?, ?, ?)",
        (name, dur, (note or "").strip()),
    )
    conn.commit()
    return int(cur.lastrowid)


def add_forbidden(
    conn: sqlite3.Connection,
    source_id: int,
    kind: str,
    src_start: Any,
    src_end: Any,
    note: str = "",
) -> int:
    source = _require_source(conn, source_id)
    if kind not in (A.VIDEO, A.AUDIO):
        raise ValidationError("禁用类型必须是 video（画段）或 audio（声段）")
    start = _parse(src_start, "禁用起点")
    end = _parse(src_end, "禁用终点")
    if end - start <= A.EPS:
        raise ValidationError("禁用区间终点必须晚于起点")
    if source["duration"] is not None and end > float(source["duration"]) + 0.001:
        raise ValidationError(
            f"禁用终点 {end:g}s 超出原素材时长 {float(source['duration']):g}s"
        )
    cur = conn.execute(
        "INSERT INTO forbidden_segments (source_id, kind, src_start, src_end, note) VALUES (?, ?, ?, ?, ?)",
        (source_id, kind, start, end, (note or "").strip()),
    )
    conn.commit()
    return int(cur.lastrowid)


def delete_forbidden(conn: sqlite3.Connection, forbidden_id: int) -> None:
    cur = conn.execute("DELETE FROM forbidden_segments WHERE id = ?", (forbidden_id,))
    conn.commit()
    if cur.rowcount == 0:
        raise ValidationError(f"禁用段 #{forbidden_id} 不存在")


def delete_source(conn: sqlite3.Connection, source_id: int) -> None:
    _require_source(conn, source_id)
    used = conn.execute(
        "SELECT COUNT(*) AS c FROM citations WHERE source_id = ?", (source_id,)
    ).fetchone()["c"]
    if used:
        raise ValidationError(
            f"该原素材已被 {used} 条引用使用，请先删除或改派相关引用后再删除素材"
        )
    conn.execute("DELETE FROM forbidden_segments WHERE source_id = ?", (source_id,))
    conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
    conn.commit()


# ---------------------------------------------------------------------------
# 版本与引用
# ---------------------------------------------------------------------------

def create_version(
    conn: sqlite3.Connection, name: str | None = None, clone_from: int | None = None
) -> tuple[int, dict[str, Any] | None]:
    if clone_from:
        vid, report = A.fork_version(conn, int(clone_from), name or None)
        return vid, report
    label = (name or "").strip() or f"剪辑版本 {datetime.now().strftime('%m-%d %H:%M')}"
    cur = conn.execute("INSERT INTO versions (name) VALUES (?)", (label,))
    conn.commit()
    return int(cur.lastrowid), None


def delete_version(conn: sqlite3.Connection, version_id: int) -> None:
    _require_version(conn, version_id)
    # 已被轮播登记快照引用的版本须保留：投诉要按原记录（含版本出处）留档查询
    used = conn.execute(
        "SELECT COUNT(*) AS c FROM carousels WHERE version_id = ?", (version_id,)
    ).fetchone()["c"]
    if used:
        raise ValidationError(
            f"该版本已被 {used} 条轮播登记冻结为快照（串音投诉留档需要），不能删除；"
            "请先删除相关轮播登记。"
        )
    conn.execute("DELETE FROM versions WHERE id = ?", (version_id,))
    conn.commit()


def add_reference(
    conn: sqlite3.Connection,
    version_id: int,
    source_id: int,
    src_start: Any,
    src_end: Any,
    film_start: Any,
    note: str = "",
) -> int:
    _require_version(conn, version_id)
    source = _require_source(conn, source_id)
    a = _parse(src_start, "原片起点")
    b = _parse(src_end, "原片终点")
    f = _parse(film_start, "成片起点")
    if b - a <= A.EPS:
        raise ValidationError("原片终点必须晚于原片起点")
    if source["duration"] is not None and b > float(source["duration"]) + 0.001:
        raise ValidationError(
            f"原片终点 {b:g}s 超出素材《{source['name']}》时长 {float(source['duration']):g}s"
        )
    cur = conn.execute(
        """
        INSERT INTO citations
            (version_id, source_id, src_start, src_end, film_start, note)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (version_id, source_id, a, b, f, (note or "").strip()),
    )
    conn.commit()
    return int(cur.lastrowid)


def delete_reference(conn: sqlite3.Connection, reference_id: int) -> None:
    _require_reference(conn, reference_id)
    # 外键 ON DELETE CASCADE 会同时删除该引用下的修补登记
    conn.execute("DELETE FROM citations WHERE id = ?", (reference_id,))
    conn.commit()


# ---------------------------------------------------------------------------
# 修补登记
# ---------------------------------------------------------------------------

def add_repair(
    conn: sqlite3.Connection,
    reference_id: int,
    kind: str,
    film_start: Any,
    film_end: Any,
    note: str = "",
) -> int:
    ref = _require_reference(conn, reference_id)
    if kind in ("mask", "mute"):
        pass
    elif kind in (A.VIDEO, A.AUDIO):
        # 兼容直接传禁用类型：video -> mask，audio -> mute
        kind = A.REQUIRED_REPAIR_KIND[kind]
    else:
        raise ValidationError("修补类型必须是 mask（打码）或 mute（消音）")

    s = _parse(film_start, "修补起点")
    e = _parse(film_end, "修补终点")
    if e - s <= A.EPS:
        raise ValidationError("修补终点必须晚于起点")

    ref_lo = float(ref["film_start"])
    ref_hi = float(ref["film_start"]) + (float(ref["src_end"]) - float(ref["src_start"]))
    if s < ref_lo - 0.001 or e > ref_hi + 0.001:
        raise ValidationError(
            f"修补区间 {s:g}–{e:g}s 超出该引用的成片区间 "
            f"{ref_lo:g}–{ref_hi:g}s（原速映射，不可跨引用登记）"
        )

    cur = conn.execute(
        "INSERT INTO repairs (reference_id, kind, film_start, film_end, note) VALUES (?, ?, ?, ?, ?)",
        (reference_id, kind, s, e, (note or "").strip()),
    )
    conn.commit()
    return int(cur.lastrowid)


def delete_repair(conn: sqlite3.Connection, repair_id: int) -> None:
    cur = conn.execute("DELETE FROM repairs WHERE id = ?", (repair_id,))
    conn.commit()
    if cur.rowcount == 0:
        raise ValidationError(f"修补 #{repair_id} 不存在")


def auto_register_repairs(conn: sqlite3.Connection, reference_id: int) -> list[dict[str, Any]]:
    """为一条引用当前所有未覆盖缺口按匹配类型补登修补（幂等：再点一次不会重复）。"""
    ref = _require_reference(conn, reference_id)
    ref_dict = dict(ref)
    forbidden_rows = conn.execute(
        "SELECT * FROM forbidden_segments WHERE source_id = ? ORDER BY id",
        (ref["source_id"],),
    ).fetchall()
    repair_rows = conn.execute(
        "SELECT * FROM repairs WHERE reference_id = ? ORDER BY id", (reference_id,)
    ).fetchall()
    items = A.compute_ref_items(ref_dict, forbidden_rows, repair_rows)

    created: list[dict[str, Any]] = []
    for item in items:
        for piece in item["uncovered"]:
            cur = conn.execute(
                """
                INSERT INTO repairs (reference_id, kind, film_start, film_end, note)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    reference_id,
                    item["need_repair"],
                    piece["film_start"],
                    piece["film_end"],
                    "按核对缺口一键补登",
                ),
            )
            created.append(
                {
                    "repair_id": int(cur.lastrowid),
                    "kind": item["need_repair"],
                    "kind_label": A.REPAIR_LABEL[item["need_repair"]],
                    "film_start": piece["film_start"],
                    "film_end": piece["film_end"],
                }
            )
    conn.commit()
    return created


def inherit_from_version(
    conn: sqlite3.Connection, dst_version_id: int, from_version_id: int
) -> dict[str, Any]:
    return A.inherit_repairs(conn, int(from_version_id), int(dst_version_id))
