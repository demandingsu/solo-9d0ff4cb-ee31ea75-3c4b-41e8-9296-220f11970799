"""核对台核心场景测试。

运行：/workspace/.venv/bin/python -m pytest -v
覆盖：
  - 时间解析/格式化
  - 原速映射与“无缺口才交片”
  - 打码只抵画段、消音只抵声段、区间求差（部分覆盖/并集）
  - 重复引用（同一原片段在不同成片位置出现两次，各自独立核算）
  - 改剪继承坐标规则 + 剪掉（删除引用级联修补）再加回须重新登记
  - 输入校验与 HTML 表单流程、页面渲染
"""
from __future__ import annotations

import pytest

from app.timeutil import fmt_time, parse_time


# ---------------------------------------------------------------------------
# 便捷 API 封装
# ---------------------------------------------------------------------------

def create_source(client, name="测试访谈素材", duration=None, note=""):
    payload = {"name": name, "note": note}
    if duration is not None:
        payload["duration"] = duration
    r = client.post("/api/sources", json=payload)
    assert r.status_code == 201, r.data
    return r.get_json()["source_id"]


def add_forbidden(client, sid, kind, start, end, note=""):
    r = client.post(
        f"/api/sources/{sid}/forbidden",
        json={"kind": kind, "src_start": start, "src_end": end, "note": note},
    )
    assert r.status_code == 201, r.data
    return r.get_json()["forbidden_id"]


def create_version(client, name="v1", clone_from=None):
    payload = {"name": name}
    if clone_from is not None:
        payload["clone_from"] = clone_from
    r = client.post("/api/versions", json=payload)
    assert r.status_code == 201, r.data
    data = r.get_json()
    return data["version_id"], data.get("carry_report")


def add_ref(client, vid, sid, src_start, src_end, film_start, note=""):
    r = client.post(
        f"/api/versions/{vid}/references",
        json={
            "source_id": sid,
            "src_start": src_start,
            "src_end": src_end,
            "film_start": film_start,
            "note": note,
        },
    )
    assert r.status_code == 201, r.data
    return r.get_json()["reference_id"]


def add_repair(client, rid, kind, start, end, note=""):
    r = client.post(
        f"/api/references/{rid}/repairs",
        json={"kind": kind, "film_start": start, "film_end": end, "note": note},
    )
    assert r.status_code == 201, r.data
    return r.get_json()["repair_id"]


def audit(client, vid):
    r = client.get(f"/api/versions/{vid}/audit")
    assert r.status_code == 200, r.data
    return r.get_json()["audit"]


def gap_pairs(a):
    return {(g["kind"], g["film_start"], g["film_end"], g["reference_id"]) for g in a["gaps"]}


# ---------------------------------------------------------------------------
# 1. 时间工具
# ---------------------------------------------------------------------------

def test_time_parse_and_format():
    assert parse_time("90") == 90.0
    assert parse_time("1:30") == 90.0
    assert parse_time("1:30.5") == 90.5
    assert parse_time("01:02:03") == 3723.0
    assert parse_time("12:34.500") == 754.5
    assert fmt_time(1020.0) == "17:00.000"
    assert fmt_time(754.5) == "12:34.500"
    assert fmt_time(3723.25) == "1:02:03.250"
    with pytest.raises(ValueError):
        parse_time("abc")
    with pytest.raises(ValueError):
        parse_time("1:2:3:4")


# ---------------------------------------------------------------------------
# 2. 基础闭环：录入禁用 + 引用 -> 双缺口 -> 分别登记 -> 可交片
# ---------------------------------------------------------------------------

def test_full_loop_deliverable_only_when_both_kinds_covered(client):
    sid = create_source(client, "访谈主素材", duration=1800)
    add_forbidden(client, sid, "video", 120, 180, "撤回：身份画面")
    add_forbidden(client, sid, "audio", 120, 180, "撤回：关键陈述")

    vid, _ = create_version(client, "v1 初剪")
    rid = add_ref(client, vid, sid, 100, 200, 1000, "正片引用")

    a = audit(client, vid)
    assert a["deliverable"] is False
    assert a["gap_count"] == 2
    # 原速映射：原片 [120,180] 相对入点 100 的偏移 [20,80] -> 成片 [1020,1080]
    assert gap_pairs(a) == {
        ("video", 1020.0, 1080.0, rid),
        ("audio", 1020.0, 1080.0, rid),
    }
    g = a["gaps"][0]
    assert g["source_name"] == "访谈主素材"
    assert g["src_lo"] == 120.0 and g["src_hi"] == 180.0
    assert g["ref_film_start"] == 1000.0

    # 只打码：画面缺口消失，声音缺口仍在（打码不抵声段）
    add_repair(client, rid, "mask", 1020, 1080, "脸部马赛克")
    a = audit(client, vid)
    assert a["video_gap_count"] == 0
    assert a["audio_gap_count"] == 1
    assert a["gaps"][0]["kind"] == "audio"
    assert a["deliverable"] is False

    # 再消音：全部覆盖 -> 可交片
    add_repair(client, rid, "mute", 1020, 1080, "关键句静音")
    a = audit(client, vid)
    assert a["gap_count"] == 0
    assert a["deliverable"] is True


# ---------------------------------------------------------------------------
# 3. 区间求差：部分覆盖、多段修补并集、类型隔离
# ---------------------------------------------------------------------------

def test_partial_coverage_and_union(client):
    sid = create_source(client)
    add_forbidden(client, sid, "video", 10, 30)
    add_forbidden(client, sid, "audio", 10, 30)
    vid, _ = create_version(client)
    rid = add_ref(client, vid, sid, 0, 60, 0)  # 成片区间 [0,60]，映射 1:1

    # 打码只盖前半 [10,20]
    add_repair(client, rid, "mask", 10, 20)
    a = audit(client, vid)
    video_gaps = [g for g in a["gaps"] if g["kind"] == "video"]
    assert [(g["film_start"], g["film_end"]) for g in video_gaps] == [(20.0, 30.0)]
    audio_gaps = [g for g in a["gaps"] if g["kind"] == "audio"]
    assert [(g["film_start"], g["film_end"]) for g in audio_gaps] == [(10.0, 30.0)]

    # 再补两块打码形成并集覆盖剩余 [20,30]（其中 [25,30] 与后续 [20,25] 相接）
    add_repair(client, rid, "mask", 25, 30)
    add_repair(client, rid, "mask", 20, 25)
    a = audit(client, vid)
    assert [g for g in a["gaps"] if g["kind"] == "video"] == []
    # 消音仍未登记
    assert a["audio_gap_count"] == 1

    add_repair(client, rid, "mute", 10, 30)
    assert audit(client, vid)["deliverable"] is True


def test_repairs_scoped_per_reference_not_cross_cover(client):
    """两条引用映射到相邻成片位置时，A 的修补不能抵扣 B 的缺口。"""
    sid = create_source(client)
    add_forbidden(client, sid, "video", 0, 10)
    vid, _ = create_version(client)
    r1 = add_ref(client, vid, sid, 0, 10, 0)    # 成片 [0,10]
    r2 = add_ref(client, vid, sid, 0, 10, 100)   # 成片 [100,110]
    add_repair(client, r1, "mask", 0, 10)
    a = audit(client, vid)
    pairs = gap_pairs(a)
    assert ("video", 100.0, 110.0, r2) in pairs
    assert not any(g["reference_id"] == r1 for g in a["gaps"])


# ---------------------------------------------------------------------------
# 4. 重复引用：同一原片段在两个成片位置使用
# ---------------------------------------------------------------------------

def test_duplicate_references_each_occurrence_needs_own_repair(client):
    sid = create_source(client, "重复使用的访谈素材")
    add_forbidden(client, sid, "video", 50, 80, "撤回画面")
    add_forbidden(client, sid, "audio", 50, 80, "撤回声音")
    vid, _ = create_version(client, "v-重复引用")

    r1 = add_ref(client, vid, sid, 0, 100, 200, "正片位置")   # 缺口映射 [250,280]
    r2 = add_ref(client, vid, sid, 0, 100, 900, "预告位置")   # 缺口映射 [950,980]

    a = audit(client, vid)
    assert a["gap_count"] == 4
    assert gap_pairs(a) == {
        ("video", 250.0, 280.0, r1),
        ("audio", 250.0, 280.0, r1),
        ("video", 950.0, 980.0, r2),
        ("audio", 950.0, 980.0, r2),
    }
    # 同出处重复引用被识别
    assert a["reuse_counts"][str(r1)] == 2
    assert a["reuse_counts"][str(r2)] == 2
    assert a["duplicate_ref_ids"] == []  # 成片位置不同，不算完全重复录入

    # 只修第一处：第二处（预告）仍然漏修
    add_repair(client, r1, "mask", 250, 280, "正片打码")
    add_repair(client, r1, "mute", 250, 280, "正片消音")
    a = audit(client, vid)
    assert a["gap_count"] == 2
    assert all(g["reference_id"] == r2 for g in a["gaps"])
    assert {(g["kind"], g["film_start"], g["film_end"]) for g in a["gaps"]} == {
        ("video", 950.0, 980.0),
        ("audio", 950.0, 980.0),
    }
    assert a["deliverable"] is False

    # 第二处单独登记后才整体可交片
    add_repair(client, r2, "mask", 950, 980, "预告打码")
    add_repair(client, r2, "mute", 950, 980, "预告消音")
    a = audit(client, vid)
    assert a["deliverable"] is True
    assert a["gap_count"] == 0


def test_exact_duplicate_rows_allowed_and_flagged(client):
    sid = create_source(client)
    add_forbidden(client, sid, "video", 0, 5)
    vid, _ = create_version(client)
    r1 = add_ref(client, vid, sid, 0, 10, 0)
    r2 = add_ref(client, vid, sid, 0, 10, 0)  # 完全相同的重复录入
    a = audit(client, vid)
    assert set(a["duplicate_ref_ids"]) == {r1, r2}
    # 两条实例各自产生缺口
    assert a["video_gap_count"] == 2


# ---------------------------------------------------------------------------
# 5. 改剪：按坐标继承 + 剪掉再加回
# ---------------------------------------------------------------------------

def test_inherit_only_carries_unchanged_coordinate_repairs(client):
    sid = create_source(client, "改剪素材")
    add_forbidden(client, sid, "video", 10, 30)
    add_forbidden(client, sid, "audio", 10, 30)

    # 母版 v1：K 段在成片 0；C 段在成片 100；两段都已修好 -> 可交片
    v1, _ = create_version(client, "v1 母版")
    k1 = add_ref(client, v1, sid, 0, 60, 0, "保留段")
    c1 = add_ref(client, v1, sid, 0, 60, 100, "将被剪掉再移位加回的段")
    add_repair(client, k1, "mask", 10, 30)
    add_repair(client, k1, "mute", 10, 30)
    add_repair(client, c1, "mask", 110, 130)
    add_repair(client, c1, "mute", 110, 130)
    assert audit(client, v1)["deliverable"] is True

    # 新剪 v2 手工逐次录入：K 坐标未变；C 剪掉后在新位置 260 重新加回
    v2, _ = create_version(client, "v2 改剪")
    k2 = add_ref(client, v2, sid, 0, 60, 0, "保留段")
    c2 = add_ref(client, v2, sid, 0, 60, 260, "剪掉后移位再加回")

    r = client.post(f"/api/versions/{v2}/inherit", json={"from_version": v1})
    assert r.status_code == 200, r.data
    report = r.get_json()["carry_report"]
    assert len(report["carried"]) == 2          # K 的打码+消音原样继承
    assert {c["reference_id"] for c in report["carried"]} == {k2}
    assert len(report["skipped"]) == 2          # C 的两条修补因成片位置 100->260 不匹配
    assert all("重新登记" in s["reason"] for s in report["skipped"])
    assert {s["film_start"] for s in report["skipped"]} == {110.0}

    # v2 核对：K 干净；C 在新位置 [270,290] 双缺口
    a = audit(client, v2)
    assert a["deliverable"] is False
    assert {g["reference_id"] for g in a["gaps"]} == {c2}
    assert gap_pairs(a) == {
        ("video", 270.0, 290.0, c2),
        ("audio", 270.0, 290.0, c2),
    }

    # 对剪掉再加回的部分重新登记
    add_repair(client, c2, "mask", 270, 290, "新位置重新打码")
    add_repair(client, c2, "mute", 270, 290, "新位置重新消音")
    assert audit(client, v2)["deliverable"] is True

    # 重复执行继承：已继承的不重复插入，未匹配的仍报告跳过
    r = client.post(f"/api/versions/{v2}/inherit", json={"from_version": v1})
    report2 = r.get_json()["carry_report"]
    assert len(report2["carried"]) == 0
    assert len(report2["already"]) == 2
    assert len(report2["skipped"]) == 2


def test_fork_delete_and_readd_must_reregister(client):
    """复制母版后剪掉引用（级联删除修补），同坐标再加回也是全新引用，须重登。"""
    sid = create_source(client)
    add_forbidden(client, sid, "video", 10, 30)
    add_forbidden(client, sid, "audio", 10, 30)
    v1, _ = create_version(client, "v1")
    r1 = add_ref(client, v1, sid, 0, 60, 100)
    add_repair(client, r1, "mask", 110, 130)
    add_repair(client, r1, "mute", 110, 130)
    assert audit(client, v1)["deliverable"] is True

    # 据此版新建改剪版本（复制引用+修补）
    v2, report = create_version(client, "v2 副本", clone_from=v1)
    assert len(report["carried"]) == 2
    a2 = audit(client, v2)
    assert a2["deliverable"] is True
    copied_ref = a2["refs"][0]["id"]
    assert len(a2["refs"][0]["repairs"]) == 2

    # 剪掉该引用 -> 修补级联删除
    r = client.delete(f"/api/references/{copied_ref}")
    assert r.status_code == 200, r.data
    a2 = audit(client, v2)
    assert a2["refs"] == []

    # 同坐标把该段加回（新引用 id）——“剪掉再加回”
    r_new = add_ref(client, v2, sid, 0, 60, 100)
    a2 = audit(client, v2)
    assert a2["deliverable"] is False
    assert gap_pairs(a2) == {
        ("video", 110.0, 130.0, r_new),
        ("audio", 110.0, 130.0, r_new),
    }

    # 一键补登后恢复可交片；再次一键补登幂等
    r = client.post(f"/api/references/{r_new}/auto-register")
    assert r.status_code == 200
    assert r.get_json()["count"] == 2
    assert audit(client, v2)["deliverable"] is True
    r = client.post(f"/api/references/{r_new}/auto-register")
    assert r.get_json()["count"] == 0


def test_inherit_rejects_same_version(client):
    vid, _ = create_version(client)
    r = client.post(f"/api/versions/{vid}/inherit", json={"from_version": vid})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# 6. 校验
# ---------------------------------------------------------------------------

def test_validation_errors(client):
    r = client.post("/api/sources", json={"name": "  "})
    assert r.status_code == 400

    sid = create_source(client)
    r = client.post(f"/api/sources/{sid}/forbidden",
                    json={"kind": "video", "src_start": 100, "src_end": 50})
    assert r.status_code == 400

    r = client.post(f"/api/sources/{sid}/forbidden",
                    json={"kind": "subtitle", "src_start": 0, "src_end": 10})
    assert r.status_code == 400

    vid, _ = create_version(client)
    r = client.post(f"/api/versions/{vid}/references",
                    json={"source_id": sid, "src_start": 20, "src_end": 10, "film_start": 0})
    assert r.status_code == 400

    rid = add_ref(client, vid, sid, 0, 10, 100)
    # 修补区间超出引用成片区间 [100,110]
    r = client.post(f"/api/references/{rid}/repairs",
                    json={"kind": "mask", "film_start": 0, "film_end": 5})
    assert r.status_code == 400
    # 非法修补类型
    r = client.post(f"/api/references/{rid}/repairs",
                    json={"kind": "blur", "film_start": 100, "film_end": 105})
    assert r.status_code == 400

    # 已被引用的素材不允许删除
    r = client.delete(f"/api/sources/{sid}")
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# 7. HTML 页面与表单流程
# ---------------------------------------------------------------------------

def test_html_pages_render_and_form_flow(client):
    sid = create_source(client, "页面渲染素材")
    add_forbidden(client, sid, "video", 120, 180, "撤回画面")
    add_forbidden(client, sid, "audio", 120, 180, "撤回声音")
    vid, _ = create_version(client, "网页流程版")

    # 表单方式录入引用（非 JSON）
    r = client.post(
        f"/versions/{vid}/references",
        data={"source_id": str(sid), "src_start": "100", "src_end": "200",
              "film_start": "1000", "note": "表单录入"},
        follow_redirects=False,
    )
    assert r.status_code == 302
    assert f"/versions/{vid}" in r.headers["Location"]
    rid = audit(client, vid)["refs"][0]["id"]

    # 表单方式登记打码
    r = client.post(
        f"/references/{rid}/repairs",
        data={"kind": "mask", "film_start": "1020", "film_end": "1080", "note": "表单打码"},
    )
    assert r.status_code == 302

    # 总览页渲染：逐版清单、缺口时间、不可交片徽章
    html = client.get("/").data.decode("utf-8")
    assert "逐版核对结果" in html
    assert "17:00.000" in html and "18:00.000" in html
    assert "处漏修 · 不可交片" in html

    # 素材页
    html = client.get("/sources").data.decode("utf-8")
    assert "原素材与撤回禁用段" in html
    assert "画段·禁用画面" in html

    # 版本页：补登消音后出现可交片横幅
    client.post(
        f"/references/{rid}/repairs",
        data={"kind": "mute", "film_start": "1020", "film_end": "1080", "note": "表单消音"},
    )
    html = client.get(f"/versions/{vid}").data.decode("utf-8")
    assert "无缺口，本版可交片" in html
    assert "登记修补" in html
    assert "按当前漏段一键补登" in html
    assert "表单打码" in html and "表单消音" in html

    # 健康检查
    assert client.get("/api/health").get_json()["ok"] is True
