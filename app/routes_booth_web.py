"""展位轮播串音核对的 HTML 页面路由（表单 PRG）。"""
from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from . import booth_services as B
from .db import get_db

bp = Blueprint("booth_web", __name__)


def _redirect_back(default: str):
    return redirect(request.referrer or url_for(default))


@bp.get("/booths")
def booths_page():
    conn = get_db()
    booths = B.list_booths(conn)
    carousels = B.list_carousels(conn)
    versions = B.deliverable_versions(conn)
    complaints = B.list_complaints(conn)

    # 按展位分组轮播
    by_booth: dict[int, list[dict]] = {b["id"]: [] for b in booths}
    for c in carousels:
        by_booth.setdefault(c["booth_id"], []).append(c)
    booth_blocks = [
        {"booth": b, "carousels": by_booth.get(b["id"], [])} for b in booths
    ]
    return render_template(
        "booths.html",
        booth_blocks=booth_blocks,
        all_carousels=carousels,
        versions=versions,
        complaints=complaints,
        active="booths",
    )


@bp.post("/booths")
def create_booth():
    try:
        bid = B.create_booth(get_db(), request.form.get("name", ""), request.form.get("note", ""))
        flash(f"已登记展位 #{bid}", "ok")
    except B.BoothValidationError as e:
        flash(str(e), "error")
    return _redirect_back("booth_web.booths_page")


@bp.post("/booths/<int:bid>/delete")
def delete_booth(bid: int):
    try:
        B.delete_booth(get_db(), bid)
        flash(f"已删除展位 #{bid}", "ok")
    except B.BoothValidationError as e:
        flash(str(e), "error")
    return _redirect_back("booth_web.booths_page")


@bp.post("/carousels")
def register_carousel():
    try:
        cid = B.register_carousel(
            get_db(),
            int(request.form.get("booth_id", "0")),
            int(request.form.get("version_id", "0")),
            request.form.get("start_at", ""),
            request.form.get("period", ""),
            request.form.get("stop_at") or None,
            request.form.get("note", ""),
        )
        flash(f"已登记轮播 #{cid}（已冻结登记时刻的引用与消音快照）", "ok")
    except (B.BoothValidationError, ValueError) as e:
        flash(str(e), "error")
    return redirect(url_for("booth_web.booths_page") + "#register-carousel")


@bp.post("/carousels/<int:cid>/stop")
def set_stop(cid: int):
    try:
        if request.form.get("clear"):
            B.clear_carousel_stop(get_db(), cid)
            flash(f"已清除轮播 #{cid} 的停播时刻，恢复计入", "ok")
        else:
            B.set_carousel_stop(get_db(), cid, request.form.get("stop_at", ""))
            flash(f"已补记轮播 #{cid} 的停播时刻，停播后不再计入", "ok")
    except B.BoothValidationError as e:
        flash(str(e), "error")
    return _redirect_back("booth_web.booths_page")


@bp.post("/carousels/<int:cid>/delete")
def delete_carousel(cid: int):
    try:
        B.delete_carousel(get_db(), cid)
        flash(f"已删除轮播登记 #{cid}（含其投诉留档）", "ok")
    except B.BoothValidationError as e:
        flash(str(e), "error")
    return _redirect_back("booth_web.booths_page")


@bp.post("/crosstalk/query")
def query_crosstalk():
    try:
        result = B.query_complaint(
            get_db(),
            int(request.form.get("carousel_a_id", "0")),
            int(request.form.get("carousel_b_id", "0")),
            request.form.get("window_start", ""),
            request.form.get("window_end", ""),
            request.form.get("note", ""),
        )
        if result["found"]:
            e = result["earliest"]
            flash(
                f"发现串音：最早重叠 {e['overlap_start']:g}s–{e['overlap_end']:g}s"
                f"（时长 {e['duration']:g}s），窗口内共 {result['overlap_count']} 段。",
                "warn",
            )
        else:
            flash("未发现串音时段（仅首尾相接或没有有声重叠）。", "ok")
    except (B.BoothValidationError, ValueError) as e:
        flash(str(e), "error")
    return redirect(url_for("booth_web.booths_page") + "#complaint")
