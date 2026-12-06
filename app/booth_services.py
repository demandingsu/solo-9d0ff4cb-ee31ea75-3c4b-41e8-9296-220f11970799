"""展位轮播的业务写操作与输入校验（HTML 表单与 JSON API 共用）。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from . import audit as A
from . import crosstalk as X
from .timeutil import parse_time


class BoothValidationError(ValueError):
    """输入不合法，路由层映射为 400 / 表单错误提示。"""


def _parse(value: Any, label: str) -> float:
    try:
        return parse_time(value, label)
    except ValueError as exc:
        raise BoothValidationError(str(exc)) from exc


# ---------------------------------------------------------------------------
# 读取装配
# ---------------------------------------------------------------------------

def list_booths(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM booths ORDER BY id").fetchall()


def _require_booth(conn: sqlite3.Connection, booth_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM booths WHERE id = ?", (booth_id,)).fetchone()
    if row is None:
        raise BoothValidationError(f"展位 #{booth_id} 不存在")
    return row


def _require_carousel_row(conn: sqlite3.Connection, carousel_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM carousels WHERE id = ?", (carousel_id,)
    ).fetchone()
    if row is None:
        raise BoothValidationError(f"轮播登记 #{carousel_id} 不存在")
    return row


def load_carousel(conn: sqlite3.Connection, carousel_id: int) -> dict[str, Any]:
    """装配一条轮播（含不可变快照与展位名），供算法与页面使用。"""
    row = _require_carousel_row(conn, carousel_id)
    booth = conn.execute(
        "SELECT id, name FROM booths WHERE id = ?", (row["booth_id"],)
    ).fetchone()
    data = dict(row)
    data["snapshot"] = X.load_snapshot(row["snapshot_json"])
    data["booth_name"] = booth["name"] if booth else f"展位 #{row['booth_id']}"
    return data


def list_carousels(conn: sqlite3.Connection, booth_id: int | None = None) -> list[dict[str, Any]]:
    if booth_id is not None:
        rows = conn.execute(
            "SELECT * FROM carousels WHERE booth_id = ? ORDER BY id", (booth_id,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM carousels ORDER BY id").fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["snapshot"] = X.load_snapshot(row["snapshot_json"])
        booth = conn.execute(
            "SELECT name FROM booths WHERE id = ?", (row["booth_id"],)
        ).fetchone()
        item["booth_name"] = booth["name"] if booth else f"展位 #{row['booth_id']}"
        out.append(item)
    return out


def deliverable_versions(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """可用于轮播登记的版本：只有无缺口（已提交/可交片）的成片才能登记。"""
    versions = conn.execute("SELECT id, name FROM versions ORDER BY id DESC").fetchall()
    out = []
    for v in versions:
        audit = A.build_audit(conn, v["id"])
        out.append(
            {
                "id": v["id"],
                "name": v["name"],
                "deliverable": audit["deliverable"],
                "gap_count": audit["gap_count"],
                "ref_count": len(audit["refs"]),
            }
        )
    return out


# ---------------------------------------------------------------------------
# 展位
# ---------------------------------------------------------------------------

def create_booth(conn: sqlite3.Connection, name: str, note: str = "") -> int:
    label = (name or "").strip()
    if not label:
        raise BoothValidationError("展位名称不能为空")
    dup = conn.execute("SELECT id FROM booths WHERE name = ?", (label,)).fetchone()
    if dup is not None:
        raise BoothValidationError(f"展位名称「{label}」已存在")
    cur = conn.execute(
        "INSERT INTO booths (name, note) VALUES (?, ?)", (label, (note or "").strip())
    )
    conn.commit()
    return int(cur.lastrowid)


def delete_booth(conn: sqlite3.Connection, booth_id: int) -> None:
    _require_booth(conn, booth_id)
    used = conn.execute(
        "SELECT COUNT(*) AS c FROM carousels WHERE booth_id = ?", (booth_id,)
    ).fetchone()["c"]
    if used:
        raise BoothValidationError(
            f"该展位已有 {used} 条轮播登记（含投诉留档），请先删除相关轮播后再删除展位"
        )
    conn.execute("DELETE FROM booths WHERE id = ?", (booth_id,))
    conn.commit()


# ---------------------------------------------------------------------------
# 轮播登记
# ---------------------------------------------------------------------------

def register_carousel(
    conn: sqlite3.Connection,
    booth_id: int,
    version_id: int,
    start_at: Any,
    period: Any,
    stop_at: Any = None,
    note: str = "",
) -> int:
    _require_booth(conn, booth_id)
    version = conn.execute(
        "SELECT id, name FROM versions WHERE id = ?", (version_id,)
    ).fetchone()
    if version is None:
        raise BoothValidationError(f"成片版本 #{version_id} 不存在")

    start = _parse(start_at, "开播时刻")
    if start < 0:
        raise BoothValidationError("开播时刻不能为负")
    per = _parse(period, "轮播周期")
    if per <= 0:
        raise BoothValidationError("轮播周期必须大于 0")

    # 只能登记“已提交”状态：版本无任何漏修缺口（可交片）
    audit = A.build_audit(conn, version_id)
    if not audit["deliverable"]:
        raise BoothValidationError(
            f"版本「{version['name']}」仍有 {audit['gap_count']} 处漏修，"
            "不是已提交（可交片）状态，不能登记轮播；请先在版本页补齐打码/消音。"
        )
    if not audit["refs"]:
        raise BoothValidationError("该版本没有任何声画引用，无法作为成片登记轮播")

    # 冻结登记时刻的引用与消音（之后改剪与本登记无关）
    snapshot = X.build_snapshot(conn, version_id)
    if per < snapshot["film_duration"] - 0.001:
        raise BoothValidationError(
            f"轮播周期 {per:g}s 不得短于成片时长 {snapshot['film_duration']:g}s"
            f"（片尾空档算静音，可把周期填得更长）"
        )

    stop = None
    if stop_at not in (None, ""):
        stop = _parse(stop_at, "停播时刻")
        if stop <= start + A.EPS:
            raise BoothValidationError("停播时刻必须晚于开播时刻")

    cur = conn.execute(
        """
        INSERT INTO carousels (booth_id, version_id, start_at, period, stop_at, note, snapshot_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            booth_id,
            version_id,
            start,
            per,
            stop,
            (note or "").strip(),
            X.serialize_snapshot(snapshot),
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def set_carousel_stop(conn: sqlite3.Connection, carousel_id: int, stop_at: Any) -> None:
    carousel = _require_carousel_row(conn, carousel_id)
    stop = _parse(stop_at, "停播时刻")
    if stop <= float(carousel["start_at"]) + A.EPS:
        raise BoothValidationError("停播时刻必须晚于开播时刻")
    conn.execute(
        "UPDATE carousels SET stop_at = ? WHERE id = ?", (stop, carousel_id)
    )
    conn.commit()


def clear_carousel_stop(conn: sqlite3.Connection, carousel_id: int) -> None:
    _require_carousel_row(conn, carousel_id)
    conn.execute("UPDATE carousels SET stop_at = NULL WHERE id = ?", (carousel_id,))
    conn.commit()


def delete_carousel(conn: sqlite3.Connection, carousel_id: int) -> None:
    _require_carousel_row(conn, carousel_id)
    conn.execute("DELETE FROM carousels WHERE id = ?", (carousel_id,))
    conn.commit()


# ---------------------------------------------------------------------------
# 投诉查询（结果留档，可反复查同一对轮播）
# ---------------------------------------------------------------------------

def query_complaint(
    conn: sqlite3.Connection,
    carousel_a_id: int,
    carousel_b_id: int,
    window_start: Any,
    window_end: Any,
    note: str = "",
) -> dict[str, Any]:
    if int(carousel_a_id) == int(carousel_b_id):
        raise BoothValidationError("串音核对需要选择两条不同的轮播（相邻展位各一条）")
    carousel_a = load_carousel(conn, int(carousel_a_id))
    carousel_b = load_carousel(conn, int(carousel_b_id))
    if carousel_a["booth_id"] == carousel_b["booth_id"]:
        raise BoothValidationError("两条轮播属于同一展位，请选择相邻两个展位各一条轮播")

    w_lo = _parse(window_start, "投诉起点")
    w_hi = _parse(window_end, "投诉终点")
    if w_hi - w_lo <= A.EPS:
        raise BoothValidationError("投诉终点必须晚于投诉起点")

    result = X.find_crosstalk(carousel_a, carousel_b, w_lo, w_hi)
    result["carousel_a_id"] = int(carousel_a_id)
    result["carousel_b_id"] = int(carousel_b_id)
    result["booth_a_name"] = carousel_a["booth_name"]
    result["booth_b_name"] = carousel_b["booth_name"]

    conn.execute(
        """
        INSERT INTO crosstalk_complaints
            (carousel_a_id, carousel_b_id, window_start, window_end, note, result_json)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            int(carousel_a_id),
            int(carousel_b_id),
            w_lo,
            w_hi,
            (note or "").strip(),
            json.dumps(result, ensure_ascii=False),
        ),
    )
    conn.commit()
    return result


def list_complaints(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT c.*,
               ba.name AS booth_a_name, bb.name AS booth_b_name
        FROM crosstalk_complaints c
        JOIN carousels ca ON ca.id = c.carousel_a_id
        JOIN carousels cb ON cb.id = c.carousel_b_id
        JOIN booths ba ON ba.id = ca.booth_id
        JOIN booths bb ON bb.id = cb.booth_id
        ORDER BY c.id DESC
        """,
    ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["result"] = json.loads(row["result_json"])
        out.append(item)
    return out
