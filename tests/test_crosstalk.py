"""展位轮播串音核对测试。

覆盖需求点：
  - 仅可交片（已提交）版本能登记；周期不得短于成片；片尾空档算静音
  - 每条引用只扣自己的消音；其他引用仍有声
  - 跨轮有声重叠：找窗口内最早一段，给出实际重叠/双方成片时段/原素材出处
  - 仅首尾相接或无重叠 -> 未发现串音时段
  - 停播后不计入；清除停播恢复
  - 快照不可变：登记后改剪（删消音/删引用/复制版），查旧场仍按原记录
  - 投诉可在开播数小时后、可反复查同一对轮播
  - 输入校验、版本删除保护、HTML 页面渲染
"""
from __future__ import annotations

import pytest

from app.timeutil import parse_time


# ---------------------------------------------------------------------------
# 便捷封装
# ---------------------------------------------------------------------------

def make_source(client, name="串音素材", duration=3600):
    r = client.post("/api/sources", json={"name": name, "duration": duration})
    assert r.status_code == 201, r.data
    return r.get_json()["source_id"]


def make_version(client, name="v", refs=None):
    """refs: [(sid, src_start, src_end, film_start, note)]；无禁用段 => 天然可交片。"""
    r = client.post("/api/versions", json={"name": name})
    assert r.status_code == 201, r.data
    vid = r.get_json()["version_id"]
    ids = []
    for sid, a, b, f, note in refs or []:
        r = client.post(
            f"/api/versions/{vid}/references",
            json={"source_id": sid, "src_start": a, "src_end": b,
                  "film_start": f, "note": note},
        )
        assert r.status_code == 201, r.data
        ids.append(r.get_json()["reference_id"])
    return vid, ids


def make_booth(client, name):
    r = client.post("/api/booths", json={"name": name})
    assert r.status_code == 201, r.data
    return r.get_json()["booth_id"]


def register(client, booth_id, version_id, start, period, stop=None, note=""):
    payload = {"booth_id": booth_id, "version_id": version_id,
               "start_at": start, "period": period, "note": note}
    if stop is not None:
        payload["stop_at"] = stop
    r = client.post("/api/carousels", json=payload)
    assert r.status_code == 201, r.data
    return r.get_json()["carousel_id"]


def query(client, a, b, ws, we, note=""):
    r = client.post("/api/crosstalk/query", json={
        "carousel_a_id": a, "carousel_b_id": b,
        "window_start": ws, "window_end": we, "note": note,
    })
    assert r.status_code == 201, r.data
    return r.get_json()["result"]


def add_mute(client, rid, lo, hi):
    r = client.post(f"/api/references/{rid}/repairs",
                    json={"kind": "mute", "film_start": lo, "film_end": hi})
    assert r.status_code == 201, r.data
    return r.get_json()["repair_id"]


# ---------------------------------------------------------------------------
# 1. 登记校验
# ---------------------------------------------------------------------------

def test_only_deliverable_version_can_register(client):
    sid = make_source(client)
    # 造一个有缺口（不可交片）的版本：加禁用声段但不消音
    r = client.post(f"/api/sources/{sid}/forbidden",
                    json={"kind": "audio", "src_start": 5, "src_end": 10})
    assert r.status_code == 201
    vid, _ = make_version(client, "未提交版", [(sid, 0, 20, 0, "")])
    bid = make_booth(client, "展位X")
    r = client.post("/api/carousels", json={
        "booth_id": bid, "version_id": vid, "start_at": 0, "period": 60})
    assert r.status_code == 400
    assert "漏修" in r.get_json()["error"]


def test_period_must_cover_film_duration(client):
    sid = make_source(client)
    vid, _ = make_version(client, "成片40秒", [(sid, 0, 20, 0, ""), (sid, 0, 10, 30, "")])
    bid = make_booth(client, "展位Y")
    # 成片 [0,40)，周期 30 太短
    r = client.post("/api/carousels", json={
        "booth_id": bid, "version_id": vid, "start_at": 0, "period": 30})
    assert r.status_code == 400
    assert "周期" in r.get_json()["error"]
    # 周期 40 恰好可以
    cid = register(client, bid, vid, 0, 40)
    state = client.get("/api/booths/state").get_json()
    snap = next(c["snapshot"] for c in state["carousels"] if c["id"] == cid)
    assert snap["film_duration"] == 40.0
    assert snap["film_origin"] == 0.0


def test_registration_validation_errors(client):
    sid = make_source(client)
    vid, _ = make_version(client, "v", [(sid, 0, 10, 0, "")])
    # 重名展位
    make_booth(client, "同名展位")
    r = client.post("/api/booths", json={"name": "同名展位"})
    assert r.status_code == 400
    b2 = make_booth(client, "另一展位")
    # 停播早于开播
    r = client.post("/api/carousels", json={
        "booth_id": b2, "version_id": vid, "start_at": 100, "period": 60, "stop_at": 50})
    assert r.status_code == 400
    # 同一展位的两条轮播不能配对
    c1 = register(client, b2, vid, 0, 60)
    c2 = register(client, b2, vid, 10, 60)
    r = client.post("/api/crosstalk/query", json={
        "carousel_a_id": c1, "carousel_b_id": c2,
        "window_start": 0, "window_end": 100})
    assert r.status_code == 400
    # 同一条轮播不能与自己配对
    r = client.post("/api/crosstalk/query", json={
        "carousel_a_id": c1, "carousel_b_id": c1,
        "window_start": 0, "window_end": 100})
    assert r.status_code == 400
    # 投诉终点 <= 起点
    bid_b = make_booth(client, "展位B")
    c3 = register(client, bid_b, vid, 0, 60)
    r = client.post("/api/crosstalk/query", json={
        "carousel_a_id": c1, "carousel_b_id": c3,
        "window_start": 100, "window_end": 100})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# 2. 跨轮有声重叠：最早一段 + 成片时段 + 原素材出处
# ---------------------------------------------------------------------------

def test_earliest_cross_carousel_overlap_with_provenance(client):
    sid = make_source(client, "主素材")
    # A 的成片：R1 成片[0,20]（原片[0,20]），R2 成片[30,40]（原片[0,10]）
    va, (r1, r2) = make_version(client, "A版", [
        (sid, 0, 20, 0, "A首段"), (sid, 0, 10, 30, "A次段")])
    # B 的成片：单引用成片[100,140]（非零原点），原片[0,40]
    vb, (r3,) = make_version(client, "B版", [(sid, 0, 40, 100, "B整片")])

    ba = make_booth(client, "东侧展位")
    bb = make_booth(client, "西侧展位")
    ca = register(client, ba, va, start=0, period=100)
    cb = register(client, bb, vb, start=10, period=100)

    # 窗口 [0,200) 共 4 段重叠：
    #  B 第0轮 [10,50) × A 第0轮 R1→[10,20)、R2→[30,40)（最早 [10,20)）
    #  B 第0轮 [110,140) × A 第1轮 R1→[110,120)、R2→[130,140)
    res = query(client, ca, cb, 0, 200)
    assert res["found"] is True
    assert res["overlap_count"] == 4
    e = res["earliest"]
    assert (e["overlap_start"], e["overlap_end"], e["duration"]) == (10.0, 20.0, 10.0)

    sa, sb = e["side_a"], e["side_b"]
    # 实际重叠对应的双方成片时段（不是引用整片，而是落在重叠里的部分）
    assert (sa["film_start"], sa["film_end"]) == (10.0, 20.0)
    assert sa["cycle_index"] == 0 and sa["ref_id"] == r1
    assert (sb["film_start"], sb["film_end"]) == (100.0, 110.0)
    assert sb["cycle_index"] == 0 and sb["ref_id"] == r3
    # 引用整片区间同时保留供对照
    assert (sa["ref_film_start"], sa["ref_film_end"]) == (0.0, 20.0)
    assert (sb["ref_film_start"], sb["ref_film_end"]) == (100.0, 140.0)
    # 原素材出处：A 侧重叠片为成片 [10,20] -> 原片 [10,20]
    assert sa["source_name"] == "主素材"
    assert (sa["src_seg_start"], sa["src_seg_end"]) == (10.0, 20.0)
    assert (sa["src_start"], sa["src_end"]) == (0.0, 20.0)
    # B 侧重叠片为成片 [100,110] -> 原片 [0,10]
    assert (sb["src_seg_start"], sb["src_seg_end"]) == (0.0, 10.0)
    # 轮内相对偏移
    assert (sa["cycle_offset_start"], sa["cycle_offset_end"]) == (10.0, 20.0)
    assert (sb["cycle_offset_start"], sb["cycle_offset_end"]) == (0.0, 10.0)


# ---------------------------------------------------------------------------
# 3. 每条引用只扣自己的消音；其他引用仍有声
# ---------------------------------------------------------------------------

def test_mute_scoped_per_reference_shifts_earliest_overlap(client):
    sid = make_source(client)
    va, (r1, r2) = make_version(client, "A版", [
        (sid, 0, 20, 0, ""), (sid, 0, 10, 30, "")])
    vb, _ = make_version(client, "B版", [(sid, 0, 40, 100, "")])
    # 只给 R1 登记消音 [10,20]；R2 不受影响
    add_mute(client, r1, 10, 20)
    # 给 R2 也登记一个“打码”，验证打码不影响声音
    client.post(f"/api/references/{r2}/repairs",
                json={"kind": "mask", "film_start": 30, "film_end": 40})

    ba, bb = make_booth(client, "A馆"), make_booth(client, "B馆")
    ca = register(client, ba, va, 0, 100)
    cb = register(client, bb, vb, 10, 100)

    snap = client.get("/api/booths/state").get_json()
    snap_a = next(c["snapshot"] for c in snap["carousels"] if c["id"] == ca)
    ref1 = next(r for r in snap_a["refs"] if r["ref_id"] == r1)
    ref2 = next(r for r in snap_a["refs"] if r["ref_id"] == r2)
    assert len(ref1["mutes"]) == 1 and ref1["mutes"][0]["film_start"] == 10.0
    assert ref2["mutes"] == []  # 每条引用只扣自己的消音

    res = query(client, ca, cb, 0, 200)
    # R1 只剩 [0,10) 有声：与 B 第0轮 [10,50) 仅首尾相接，不算串音。
    # R2 仍全程有声：与 B 第0轮交 [30,40)、与 B 第1轮 [110,150) 交 [130,140)，共 2 段，最早 [30,40)。
    assert res["found"] is True
    assert res["overlap_count"] == 2
    e = res["earliest"]
    assert (e["overlap_start"], e["overlap_end"]) == (30.0, 40.0)
    assert e["side_a"]["ref_id"] == r2
    # 实际重叠对应的成片段（B 侧只取其引用整片 [100,140] 中的 [120,130]）
    assert (e["side_a"]["film_start"], e["side_a"]["film_end"]) == (30.0, 40.0)
    assert (e["side_b"]["film_start"], e["side_b"]["film_end"]) == (120.0, 130.0)
    assert (e["side_b"]["ref_film_start"], e["side_b"]["ref_film_end"]) == (100.0, 140.0)
    # 更长窗口里后续轮次继续出现重叠（周期不逐轮展开，按模计算）
    res_long = query(client, ca, cb, 0, 300)
    assert res_long["overlap_count"] == 3
    assert res_long["overlaps"][-1]["overlap_start"] == 230.0


def test_fully_muted_reference_produces_no_overlap(client):
    sid = make_source(client)
    va, (r1,) = make_version(client, "A版", [(sid, 0, 20, 0, "")])
    vb, _ = make_version(client, "B版", [(sid, 0, 20, 0, "")])
    add_mute(client, r1, 0, 20)  # 整条引用消音
    ca = register(client, make_booth(client, "A"), va, 0, 100)
    cb = register(client, make_booth(client, "B"), vb, 0, 100)
    res = query(client, ca, cb, 0, 500)
    assert res["found"] is False
    assert res["overlap_count"] == 0


# ---------------------------------------------------------------------------
# 4. 片尾空档算静音；首尾相接不算串音
# ---------------------------------------------------------------------------

def test_tail_gap_is_silence_and_touching_not_counted(client):
    sid = make_source(client)
    # A：成片 [0,20)，周期 100 -> [20,100) 片尾空档静音
    va, _ = make_version(client, "A版", [(sid, 0, 20, 0, "")])
    # B：成片 [0,10)，开播 50 -> 第0轮有声 [50,60)，正落在 A 的片尾空档里
    vb, _ = make_version(client, "B版", [(sid, 0, 10, 0, "")])
    ca = register(client, make_booth(client, "A"), va, 0, 100)
    cb = register(client, make_booth(client, "B"), vb, 50, 100)
    res = query(client, ca, cb, 0, 200)
    assert res["found"] is False

    # 首尾相接：B 开播 20，B 片段 [20,30) 紧贴 A 的 [0,20)
    cb2 = register(client, make_booth(client, "B2"), vb, 20, 100)
    res = query(client, ca, cb2, 0, 200)
    assert res["found"] is False
    assert "未发现串音" in res["message"]


# ---------------------------------------------------------------------------
# 5. 停播后不计入；补记/清除
# ---------------------------------------------------------------------------

def test_stop_excludes_later_playback(client):
    sid = make_source(client)
    va, _ = make_version(client, "A版", [(sid, 0, 20, 0, "")])
    vb, _ = make_version(client, "B版", [(sid, 0, 20, 0, "")])
    # 都在 0 开播、周期 100；第0轮 [0,20) 本来重叠
    ca = register(client, make_booth(client, "A"), va, 0, 100)
    cb = register(client, make_booth(client, "B"), vb, 0, 100)
    assert query(client, ca, cb, 0, 1000)["found"] is True

    # B 在开播瞬间即停（stop=0 边界不行，用 1s）：窗口 [100,1000) 内 B 无播放
    r = client.post(f"/api/carousels/{cb}/stop", json={"stop_at": 1})
    assert r.status_code == 200
    res = query(client, ca, cb, 100, 1000)
    assert res["found"] is False

    # 清除停播后恢复计入
    r = client.post(f"/api/carousels/{cb}/stop", json={"clear": True})
    assert r.status_code == 200
    res = query(client, ca, cb, 100, 1000)
    assert res["found"] is True
    # 停播时刻校验
    r = client.post(f"/api/carousels/{cb}/stop", json={"stop_at": 0})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# 6. 快照不可变：登记后改剪，查旧场仍按原记录
# ---------------------------------------------------------------------------

def test_snapshot_immutable_after_reedit(client):
    sid = make_source(client)
    va, (r1,) = make_version(client, "A版", [(sid, 0, 20, 0, "")])
    vb, _ = make_version(client, "B版", [(sid, 0, 20, 0, "")])
    mute_id = add_mute(client, r1, 0, 20)  # 登记时 A 整条静音 -> 无重叠
    ca = register(client, make_booth(client, "A"), va, 0, 100)
    cb = register(client, make_booth(client, "B"), vb, 0, 100)
    assert query(client, ca, cb, 0, 500)["found"] is False

    # 登记之后才改剪：删掉 A 版本引用上的消音（现场版本变得全程有声）
    assert client.delete(f"/api/repairs/{mute_id}").status_code == 200
    # 旧轮播记录的快照不变 -> 投诉结论仍是“无串音”
    res = query(client, ca, cb, 0, 500)
    assert res["found"] is False
    snap = client.get("/api/booths/state").get_json()
    snap_a = next(c["snapshot"] for c in snap["carousels"] if c["id"] == ca)
    assert len(snap_a["refs"][0]["mutes"]) == 1

    # 再剪掉该引用（现场版本已无引用），快照仍保留
    assert client.delete(f"/api/references/{r1}").status_code == 200
    res = query(client, ca, cb, 0, 500)
    assert res["found"] is False
    # 被轮播引用的版本不允许删除
    r = client.delete(f"/api/versions/{va}")
    assert r.status_code == 400

    # 用改剪后的现场版本重新登记一条新轮播：全程有声 -> 能查到串音
    va2, (r_new,) = make_version(client, "A改剪版", [(sid, 0, 20, 0, "")])
    ca2 = register(client, make_booth(client, "A2"), va2, 0, 100)
    res = query(client, ca2, cb, 0, 500)
    assert res["found"] is True
    assert (res["earliest"]["overlap_start"], res["earliest"]["overlap_end"]) == (0.0, 20.0)


# ---------------------------------------------------------------------------
# 7. 开播数小时后查询 + 反复查同一对 + 留档
# ---------------------------------------------------------------------------

def test_hours_later_window_and_repeated_queries(client):
    sid = make_source(client)
    va, _ = make_version(client, "A版", [(sid, 0, 30, 0, "")])
    vb, _ = make_version(client, "B版", [(sid, 0, 30, 0, "")])
    ca = register(client, make_booth(client, "A"), va, 0, 60)
    cb = register(client, make_booth(client, "B"), vb, 0, 60)

    # 开播 4 小时后（14400s）的投诉窗口：周期 60，14400 恰为整轮边界
    res = query(client, ca, cb, "04:00:00", "04:00:30", note="晚到投诉")
    assert res["found"] is True
    e = res["earliest"]
    assert (e["overlap_start"], e["overlap_end"]) == (14400.0, 14430.0)
    assert e["side_a"]["cycle_index"] == 240 and e["side_b"]["cycle_index"] == 240

    # 毫秒精度 + 相对偏移的窗口
    res2 = query(client, ca, cb, 14400.25, 14405.75)
    assert res2["found"] is True
    assert (res2["earliest"]["overlap_start"], res2["earliest"]["overlap_end"]) == (14400.25, 14405.75)

    # 反复查同一对：结论一致，留档两条
    res3 = query(client, ca, cb, "04:00:00", "04:00:30")
    assert res3["earliest"]["overlap_start"] == 14400.0
    complaints = client.get("/api/crosstalk/complaints").get_json()["complaints"]
    assert len(complaints) == 3
    assert complaints[0]["result"]["found"] is True  # 默认按新到旧排序


def test_millisecond_precision_and_time_input_forms(client):
    assert parse_time("1:30.5") == 90.5
    sid = make_source(client)
    va, _ = make_version(client, "A", [(sid, 0, 10, 0, "")])
    vb, _ = make_version(client, "B", [(sid, 0, 10, 0, "")])
    ca = register(client, make_booth(client, "A"), va, "00:00.500", "00:15.000")
    cb = register(client, make_booth(client, "B"), vb, 0, 15)
    # A 首轮有声 [0.5,10.5)，B 首轮 [0,10) -> 重叠 [0.5,10)
    res = query(client, ca, cb, 0, 30)
    e = res["earliest"]
    assert (e["overlap_start"], e["overlap_end"]) == (0.5, 10.0)
    assert e["duration"] == 9.5


# ---------------------------------------------------------------------------
# 8. HTML 页面与表单流程
# ---------------------------------------------------------------------------

def test_booth_html_page_and_form_flow(client):
    sid = make_source(client, "页面素材")
    vid, (rid,) = make_version(client, "页面版", [(sid, 0, 20, 0, "")])

    # 表单新增展位
    r = client.post("/booths", data={"name": "网页展位A", "note": "x"}, follow_redirects=False)
    assert r.status_code == 302
    r = client.post("/booths", data={"name": "网页展位B"})
    assert r.status_code == 302
    state = client.get("/api/booths/state").get_json()
    ba, bb = state["booths"]

    # 表单登记轮播
    r = client.post("/carousels", data={
        "booth_id": ba["id"], "version_id": vid,
        "start_at": "0", "period": "60", "note": ""})
    assert r.status_code == 302
    r = client.post("/carousels", data={
        "booth_id": bb["id"], "version_id": vid,
        "start_at": "0", "period": "60"})
    assert r.status_code == 302
    state = client.get("/api/booths/state").get_json()
    ca, cb = state["carousels"]

    # 表单投诉查询
    r = client.post("/crosstalk/query", data={
        "carousel_a_id": ca["id"], "carousel_b_id": cb["id"],
        "window_start": "0", "window_end": "120"})
    assert r.status_code == 302

    html = client.get("/booths").data.decode("utf-8")
    assert "展位轮播串音核对" in html
    assert "网页展位A" in html and "网页展位B" in html
    assert "登记并冻结快照" in html
    assert "查最早有声重叠" in html
    assert "发现 2 段串音" in html  # 窗口 [0,120) 覆盖第 0、1 两轮，各重叠一次
    assert "快照已冻结" in html
    assert "原素材出处" in html
    # 导航入口
    assert "展位串音核对" in html

    # 未发现串音的留档横幅：B 停播后，晚段窗口内不再有声
    assert client.post(
        f"/carousels/{cb['id']}/stop", data={"stop_at": "1"}
    ).status_code == 302
    client.post("/crosstalk/query", data={
        "carousel_a_id": ca["id"], "carousel_b_id": cb["id"],
        "window_start": "1000", "window_end": "2000"})
    html = client.get("/booths").data.decode("utf-8")
    assert "未发现串音时段" in html
