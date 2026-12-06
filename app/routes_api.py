"""JSON API：供自动化实测脚本与外部核对工具调用。"""
from __future__ import annotations

from functools import wraps

from flask import Blueprint, jsonify, request

from . import audit as A
from . import services as S
from .db import get_db

bp = Blueprint("api", __name__, url_prefix="/api")


def api_view(fn):
    """统一把 ValidationError / KeyError 转成 JSON 错误响应。"""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except S.ValidationError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        except KeyError as e:
            return jsonify({"ok": False, "error": f"资源不存在: {e}"}), 404
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400

    return wrapper


def body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@bp.get("/health")
def health():
    return jsonify({"ok": True, "service": "oral-history-audit"})


@bp.get("/state")
@api_view
def state():
    conn = get_db()
    sources = []
    for s in conn.execute("SELECT * FROM sources ORDER BY id").fetchall():
        forb = conn.execute(
            "SELECT * FROM forbidden_segments WHERE source_id = ? ORDER BY id", (s["id"],)
        ).fetchall()
        sources.append({"source": dict(s), "forbidden": [dict(f) for f in forb]})

    versions = []
    for v in conn.execute("SELECT * FROM versions ORDER BY id").fetchall():
        audit = A.build_audit(conn, v["id"])
        versions.append(
            {
                "id": v["id"],
                "name": v["name"],
                "parent_id": v["parent_id"],
                "created_at": v["created_at"],
                "deliverable": audit["deliverable"],
                "gap_count": audit["gap_count"],
                "video_gap_count": audit["video_gap_count"],
                "audio_gap_count": audit["audio_gap_count"],
                "missing_video_seconds": audit["missing_video_seconds"],
                "missing_audio_seconds": audit["missing_audio_seconds"],
            }
        )
    return jsonify({"ok": True, "sources": sources, "versions": versions})


@bp.get("/versions/<int:vid>/audit")
@api_view
def version_audit(vid: int):
    audit = A.build_audit(get_db(), vid)
    return jsonify({"ok": True, "audit": audit})


@bp.post("/sources")
@api_view
def create_source():
    data = body()
    sid = S.create_source(
        get_db(), data.get("name", ""), data.get("duration"), data.get("note", "")
    )
    return jsonify({"ok": True, "source_id": sid}), 201


@bp.post("/sources/<int:sid>/forbidden")
@api_view
def add_forbidden(sid: int):
    data = body()
    fid = S.add_forbidden(
        get_db(),
        sid,
        data.get("kind", ""),
        data.get("src_start", ""),
        data.get("src_end", ""),
        data.get("note", ""),
    )
    return jsonify({"ok": True, "forbidden_id": fid}), 201


@bp.delete("/forbidden/<int:fid>")
@api_view
def delete_forbidden(fid: int):
    S.delete_forbidden(get_db(), fid)
    return jsonify({"ok": True})


@bp.delete("/sources/<int:sid>")
@api_view
def delete_source(sid: int):
    S.delete_source(get_db(), sid)
    return jsonify({"ok": True})


@bp.post("/versions")
@api_view
def create_version():
    data = body()
    clone_from = data.get("clone_from")
    vid, report = S.create_version(
        get_db(), data.get("name"), int(clone_from) if clone_from else None
    )
    return jsonify({"ok": True, "version_id": vid, "carry_report": report}), 201


@bp.delete("/versions/<int:vid>")
@api_view
def delete_version(vid: int):
    S.delete_version(get_db(), vid)
    return jsonify({"ok": True})


@bp.post("/versions/<int:vid>/inherit")
@api_view
def inherit(vid: int):
    data = body()
    from_id = data.get("from_version") or data.get("from")
    if not from_id:
        raise S.ValidationError("缺少 from_version")
    report = S.inherit_from_version(get_db(), vid, int(from_id))
    return jsonify({"ok": True, "carry_report": report})


@bp.post("/versions/<int:vid>/references")
@api_view
def add_reference(vid: int):
    data = body()
    rid = S.add_reference(
        get_db(),
        vid,
        int(data.get("source_id", 0)),
        data.get("src_start", ""),
        data.get("src_end", ""),
        data.get("film_start", ""),
        data.get("note", ""),
    )
    return jsonify({"ok": True, "reference_id": rid}), 201


@bp.delete("/references/<int:rid>")
@api_view
def delete_reference(rid: int):
    S.delete_reference(get_db(), rid)
    return jsonify({"ok": True})


@bp.post("/references/<int:rid>/repairs")
@api_view
def add_repair(rid: int):
    data = body()
    pid = S.add_repair(
        get_db(),
        rid,
        data.get("kind", ""),
        data.get("film_start", ""),
        data.get("film_end", ""),
        data.get("note", ""),
    )
    return jsonify({"ok": True, "repair_id": pid}), 201


@bp.post("/references/<int:rid>/auto-register")
@api_view
def auto_register(rid: int):
    created = S.auto_register_repairs(get_db(), rid)
    return jsonify({"ok": True, "created": created, "count": len(created)})


@bp.delete("/repairs/<int:pid>")
@api_view
def delete_repair(pid: int):
    S.delete_repair(get_db(), pid)
    return jsonify({"ok": True})
