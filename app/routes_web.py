"""HTML 核对页路由（表单提交，PRG 模式）。"""
from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from . import audit as A
from . import services as S
from .db import get_db

bp = Blueprint("web", __name__)


def _redirect_back(default: str):
    return redirect(request.referrer or url_for(default))


@bp.get("/")
def dashboard():
    conn = get_db()
    versions = conn.execute("SELECT * FROM versions ORDER BY id DESC").fetchall()
    audits = [A.build_audit(conn, v["id"]) for v in versions]
    sources = conn.execute("SELECT * FROM sources ORDER BY id").fetchall()

    total_gaps = sum(a["gap_count"] for a in audits)
    deliverable = sum(1 for a in audits if a["deliverable"])
    total_video = sum(a["video_gap_count"] for a in audits)
    total_audio = sum(a["audio_gap_count"] for a in audits)
    return render_template(
        "dashboard.html",
        audits=audits,
        sources=sources,
        active="dashboard",
        stats={
            "versions": len(audits),
            "deliverable": deliverable,
            "gaps": total_gaps,
            "video": total_video,
            "audio": total_audio,
            "sources": len(sources),
        },
    )


@bp.get("/sources")
def sources_page():
    conn = get_db()
    sources = conn.execute("SELECT * FROM sources ORDER BY id").fetchall()
    data = []
    for s in sources:
        forb = conn.execute(
            "SELECT * FROM forbidden_segments WHERE source_id = ? ORDER BY kind, id",
            (s["id"],),
        ).fetchall()
        ref_count = conn.execute(
            "SELECT COUNT(*) AS c FROM citations WHERE source_id = ?", (s["id"],)
        ).fetchone()["c"]
        data.append({"source": s, "forbidden": forb, "ref_count": ref_count})
    return render_template("sources.html", source_blocks=data, active="sources")


@bp.post("/sources")
def create_source():
    conn = get_db()
    try:
        sid = S.create_source(
            conn,
            request.form.get("name", ""),
            request.form.get("duration"),
            request.form.get("note", ""),
        )
        flash(f"已登记原素材 #{sid}", "ok")
    except S.ValidationError as e:
        flash(str(e), "error")
    return _redirect_back("web.sources_page")


@bp.post("/sources/<int:sid>/forbidden")
def add_forbidden(sid: int):
    conn = get_db()
    try:
        fid = S.add_forbidden(
            conn,
            sid,
            request.form.get("kind", ""),
            request.form.get("src_start", ""),
            request.form.get("src_end", ""),
            request.form.get("note", ""),
        )
        kind_label = "画段" if request.form.get("kind") == A.VIDEO else "声段"
        flash(f"已登记原片禁用{kind_label} #{fid}", "ok")
    except S.ValidationError as e:
        flash(str(e), "error")
    return _redirect_back("web.sources_page")


@bp.post("/forbidden/<int:fid>/delete")
def delete_forbidden(fid: int):
    conn = get_db()
    try:
        S.delete_forbidden(conn, fid)
        flash(f"已删除禁用段 #{fid}", "ok")
    except S.ValidationError as e:
        flash(str(e), "error")
    return _redirect_back("web.sources_page")


@bp.post("/sources/<int:sid>/delete")
def delete_source(sid: int):
    conn = get_db()
    try:
        S.delete_source(conn, sid)
        flash(f"已删除原素材 #{sid}", "ok")
    except S.ValidationError as e:
        flash(str(e), "error")
    return _redirect_back("web.sources_page")


@bp.post("/versions")
def create_version():
    conn = get_db()
    name = request.form.get("name", "")
    clone_from_raw = request.form.get("clone_from", "").strip()
    clone_from = int(clone_from_raw) if clone_from_raw else None
    try:
        vid, report = S.create_version(conn, name, clone_from)
        if report is not None:
            flash(
                f"已从母版复制改剪版本 #{vid}：{report['message']}",
                "ok",
            )
        else:
            flash(f"已创建空白剪辑版本 #{vid}", "ok")
        return redirect(url_for("web.version_detail", vid=vid))
    except (S.ValidationError, ValueError) as e:
        flash(str(e), "error")
        return redirect(url_for("web.dashboard"))


@bp.get("/versions/<int:vid>")
def version_detail(vid: int):
    conn = get_db()
    try:
        audit = A.build_audit(conn, vid)
    except KeyError:
        flash("版本不存在", "error")
        return redirect(url_for("web.dashboard"))
    other_versions = conn.execute(
        "SELECT id, name FROM versions WHERE id != ? ORDER BY id DESC", (vid,)
    ).fetchall()
    sources = conn.execute("SELECT * FROM sources ORDER BY id").fetchall()
    return render_template(
        "version.html",
        audit=audit,
        other_versions=other_versions,
        sources=sources,
        active="dashboard",
    )


@bp.post("/versions/<int:vid>/delete")
def delete_version(vid: int):
    conn = get_db()
    try:
        S.delete_version(conn, vid)
        flash(f"版本 #{vid} 已删除（其引用与修补一并删除）", "ok")
    except S.ValidationError as e:
        flash(str(e), "error")
        return redirect(url_for("web.version_detail", vid=vid))
    return redirect(url_for("web.dashboard"))


@bp.post("/versions/<int:vid>/inherit")
def inherit_repairs(vid: int):
    conn = get_db()
    from_raw = request.form.get("from_version", "").strip()
    try:
        if not from_raw:
            raise S.ValidationError("请选择要继承的来源版本")
        report = S.inherit_from_version(conn, vid, int(from_raw))
        flash(report["message"], "ok" if not report["skipped"] else "warn")
    except (S.ValidationError, ValueError) as e:
        flash(str(e), "error")
    return redirect(url_for("web.version_detail", vid=vid) + "#carry-report")


@bp.post("/versions/<int:vid>/references")
def add_reference(vid: int):
    conn = get_db()
    try:
        rid = S.add_reference(
            conn,
            vid,
            int(request.form.get("source_id", "0")),
            request.form.get("src_start", ""),
            request.form.get("src_end", ""),
            request.form.get("film_start", ""),
            request.form.get("note", ""),
        )
        flash(f"已录入声画引用 #{rid}（原速映射）", "ok")
    except (S.ValidationError, ValueError) as e:
        flash(str(e), "error")
    return redirect(url_for("web.version_detail", vid=vid) + "#add-reference")


@bp.post("/references/<int:rid>/delete")
def delete_reference(rid: int):
    conn = get_db()
    try:
        ref = conn.execute("SELECT version_id FROM citations WHERE id = ?", (rid,)).fetchone()
        S.delete_reference(conn, rid)
        flash(f"引用 #{rid} 及其修补登记已删除（剪掉）", "ok")
        vid = ref["version_id"] if ref else None
    except S.ValidationError as e:
        flash(str(e), "error")
        return _redirect_back("web.dashboard")
    return redirect(url_for("web.version_detail", vid=vid) if vid else url_for("web.dashboard"))


@bp.post("/references/<int:rid>/repairs")
def add_repair(rid: int):
    conn = get_db()
    try:
        pid = S.add_repair(
            conn,
            rid,
            request.form.get("kind", ""),
            request.form.get("film_start", ""),
            request.form.get("film_end", ""),
            request.form.get("note", ""),
        )
        label = A.REPAIR_LABEL.get(request.form.get("kind"), "修补")
        flash(f"已为引用 #{rid} 登记{label} #{pid}", "ok")
    except (S.ValidationError, ValueError) as e:
        flash(str(e), "error")
    ref = conn.execute("SELECT version_id FROM citations WHERE id = ?", (rid,)).fetchone()
    vid = ref["version_id"] if ref else None
    return redirect(
        url_for("web.version_detail", vid=vid) + f"#ref-{rid}"
        if vid
        else _redirect_back("web.dashboard")
    )


@bp.post("/references/<int:rid>/auto")
def auto_register(rid: int):
    conn = get_db()
    try:
        created = S.auto_register_repairs(conn, rid)
        if created:
            flash(f"已按当前漏段一键补登 {len(created)} 条修补", "ok")
        else:
            flash("该引用当前没有未覆盖缺口，无需补登", "ok")
    except S.ValidationError as e:
        flash(str(e), "error")
    ref = conn.execute("SELECT version_id FROM citations WHERE id = ?", (rid,)).fetchone()
    vid = ref["version_id"] if ref else None
    return redirect(
        url_for("web.version_detail", vid=vid) + f"#ref-{rid}"
        if vid
        else _redirect_back("web.dashboard")
    )


@bp.post("/repairs/<int:pid>/delete")
def delete_repair(pid: int):
    conn = get_db()
    try:
        row = conn.execute(
            """
            SELECT r.version_id AS vid FROM repairs p
            JOIN citations r ON r.id = p.reference_id WHERE p.id = ?
            """,
            (pid,),
        ).fetchone()
        S.delete_repair(conn, pid)
        flash(f"已删除修补登记 #{pid}，对应缺口将重新计入", "ok")
        vid = row["vid"] if row else None
    except S.ValidationError as e:
        flash(str(e), "error")
        return _redirect_back("web.dashboard")
    return redirect(url_for("web.version_detail", vid=vid) if vid else url_for("web.dashboard"))
