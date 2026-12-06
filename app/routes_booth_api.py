"""展位轮播串音核对 JSON API。"""
from __future__ import annotations

from functools import wraps

from flask import Blueprint, jsonify, request

from . import booth_services as B

bp = Blueprint("booth_api", __name__, url_prefix="/api")


def api_view(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except B.BoothValidationError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        except KeyError as e:
            return jsonify({"ok": False, "error": f"资源不存在: {e}"}), 404
        except ValueError as e:
            return jsonify({"ok": False, "error": str(e)}), 400

    return wrapper


def body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@bp.get("/booths/state")
@api_view
def booth_state():
    from .db import get_db

    db = get_db()
    booths = [dict(b) for b in B.list_booths(db)]
    carousels = []
    for c in B.list_carousels(db):
        carousels.append(
            {
                "id": c["id"],
                "booth_id": c["booth_id"],
                "booth_name": c["booth_name"],
                "version_id": c["version_id"],
                "start_at": c["start_at"],
                "period": c["period"],
                "stop_at": c["stop_at"],
                "note": c["note"],
                "created_at": c["created_at"],
                "snapshot": c["snapshot"],
            }
        )
    return jsonify({"ok": True, "booths": booths, "carousels": carousels})


@bp.get("/booths/versions")
@api_view
def booth_versions():
    from .db import get_db

    return jsonify({"ok": True, "versions": B.deliverable_versions(get_db())})


@bp.post("/booths")
@api_view
def create_booth():
    from .db import get_db

    data = body()
    bid = B.create_booth(get_db(), data.get("name", ""), data.get("note", ""))
    return jsonify({"ok": True, "booth_id": bid}), 201


@bp.delete("/booths/<int:bid>")
@api_view
def delete_booth(bid: int):
    from .db import get_db

    B.delete_booth(get_db(), bid)
    return jsonify({"ok": True})


@bp.post("/carousels")
@api_view
def register_carousel():
    from .db import get_db

    data = body()
    try:
        booth_id = int(data.get("booth_id", 0))
        version_id = int(data.get("version_id", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "booth_id / version_id 必须是整数"}), 400
    cid = B.register_carousel(
        get_db(),
        booth_id,
        version_id,
        data.get("start_at", ""),
        data.get("period", ""),
        data.get("stop_at"),
        data.get("note", ""),
    )
    return jsonify({"ok": True, "carousel_id": cid}), 201


@bp.post("/carousels/<int:cid>/stop")
@api_view
def set_stop(cid: int):
    from .db import get_db

    data = body()
    if data.get("clear"):
        B.clear_carousel_stop(get_db(), cid)
    else:
        B.set_carousel_stop(get_db(), cid, data.get("stop_at", ""))
    return jsonify({"ok": True})


@bp.delete("/carousels/<int:cid>")
@api_view
def delete_carousel(cid: int):
    from .db import get_db

    B.delete_carousel(get_db(), cid)
    return jsonify({"ok": True})


@bp.post("/crosstalk/query")
@api_view
def query_crosstalk():
    from .db import get_db

    data = body()
    try:
        a_id = int(data.get("carousel_a_id", 0))
        b_id = int(data.get("carousel_b_id", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "carousel_a_id / carousel_b_id 必须是整数"}), 400
    result = B.query_complaint(
        get_db(),
        a_id,
        b_id,
        data.get("window_start", ""),
        data.get("window_end", ""),
        data.get("note", ""),
    )
    return jsonify({"ok": True, "result": result}), 201


@bp.get("/crosstalk/complaints")
@api_view
def list_complaints():
    from .db import get_db

    return jsonify({"ok": True, "complaints": B.list_complaints(get_db())})
