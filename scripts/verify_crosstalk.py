#!/usr/bin/env python3
"""展位轮播串音核对的端到端实测（纯标准库，对运行中的服务打真实 HTTP）。

用法：python scripts/verify_crosstalk.py [BASE_URL]
默认 BASE_URL=http://127.0.0.1:8000

覆盖三个规定实测点：
  1. 跨轮有声重叠：不同开播时刻/周期下，找投诉窗口内最早一段两边同时有声的重叠，
     校验实际重叠时段、双方成片时段与原素材出处。
  2. 每条引用只扣自己的消音：同一轮播里一条引用消音、另一条不消，后者仍有声并产生重叠。
  3. 改剪后查旧场：登记轮播后再删掉消音/剪掉引用，旧轮播快照不变，旧投诉结论保持；
     用改剪后的现场版本新登记一条轮播才能查到新串音。
另含：未提交版本拒绝登记、周期短于成片拒绝、片尾空档/首尾相接无串音、停播不计入、
开播数小时后查询、毫秒精度。退出码 0 表示全部断言通过。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
TAG = time.strftime("%m%d%H%M%S")

passed = 0
failed = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"  [PASS] {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name} {detail}")


def call(method: str, path: str, payload: dict | None = None):
    url = BASE_URL.rstrip("/") + path
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, (json.loads(body) if body else {})
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except json.JSONDecodeError:
            parsed = {"raw": body}
        return exc.code, parsed


def must_ok(method: str, path: str, payload: dict | None = None) -> dict:
    status, data = call(method, path, payload)
    if status not in (200, 201):
        raise AssertionError(f"{method} {path} 期望成功，实际 {status}: {data}")
    return data


def make_source(name, duration=3600):
    return must_ok("POST", "/api/sources", {"name": name, "duration": duration})["source_id"]


def make_version(name, refs):
    vid = must_ok("POST", "/api/versions", {"name": name})["version_id"]
    ids = []
    for sid, a, b, f, note in refs:
        ids.append(must_ok("POST", f"/api/versions/{vid}/references", {
            "source_id": sid, "src_start": a, "src_end": b, "film_start": f, "note": note,
        })["reference_id"])
    return vid, ids


def make_booth(name):
    return must_ok("POST", "/api/booths", {"name": name})["booth_id"]


def register(booth_id, version_id, start, period, stop=None, note=""):
    payload = {"booth_id": booth_id, "version_id": version_id,
               "start_at": start, "period": period, "note": note}
    if stop is not None:
        payload["stop_at"] = stop
    return must_ok("POST", "/api/carousels", payload)["carousel_id"]


def query(a, b, ws, we, note=""):
    return must_ok("POST", "/api/crosstalk/query", {
        "carousel_a_id": a, "carousel_b_id": b,
        "window_start": ws, "window_end": we, "note": note,
    })["result"]


def snapshot_of(cid):
    for c in must_ok("GET", "/api/booths/state")["carousels"]:
        if c["id"] == cid:
            return c["snapshot"]
    raise AssertionError(f"轮播 #{cid} 不在 state 中")


def main() -> int:
    print(f"== 展位串音端到端实测  target={BASE_URL}  tag={TAG}")
    status, health = call("GET", "/api/health")
    check("健康检查 /api/health", status == 200 and health.get("ok") is True, f"{status} {health}")

    # ---------------------------------------------------------------
    # 0. 登记校验：未提交版本拒绝、周期短于成片拒绝
    # ---------------------------------------------------------------
    print("\n[准备] 登记校验")
    sid_gap = make_source(f"串音-缺口素材-{TAG}")
    must_ok("POST", f"/api/sources/{sid_gap}/forbidden",
            {"kind": "audio", "src_start": 5, "src_end": 10})
    v_gap, _ = make_version(f"未提交版-{TAG}", [(sid_gap, 0, 20, 0, "")])
    b_gap = make_booth(f"占位展位-{TAG}")
    st, data = call("POST", "/api/carousels", {
        "booth_id": b_gap, "version_id": v_gap, "start_at": 0, "period": 60})
    check("有漏修（未提交）版本不能登记轮播", st == 400 and "漏修" in data.get("error", ""), str(data))

    sid = make_source(f"串音-主素材-{TAG}")
    v_short, _ = make_version(f"成片40秒-{TAG}", [(sid, 0, 20, 0, ""), (sid, 0, 10, 30, "")])
    b_short = make_booth(f"短周期展位-{TAG}")
    st, data = call("POST", "/api/carousels", {
        "booth_id": b_short, "version_id": v_short, "start_at": 0, "period": 30})
    check("周期短于成片时长被拒绝", st == 400 and "周期" in data.get("error", ""), str(data))

    # ---------------------------------------------------------------
    # 1. 跨轮有声重叠（最早一段 + 实际重叠 + 双方成片时段 + 原素材出处）
    # ---------------------------------------------------------------
    print("\n[场景 1] 跨轮有声重叠")
    va, (r1, r2) = make_version(f"A展位成片-{TAG}", [
        (sid, 0, 20, 0, "A首段"), (sid, 0, 10, 30, "A次段")])
    vb, (r3,) = make_version(f"B展位成片-{TAG}", [(sid, 0, 40, 100, "B整片")])
    ba = make_booth(f"东侧展位-{TAG}")
    bb = make_booth(f"西侧展位-{TAG}")
    ca = register(ba, va, 0, 100, note="A 馆")
    cb = register(bb, vb, 10, 100, note="B 馆")

    res = query(ca, cb, 0, 200, note="跨轮投诉")
    check("窗口内发现 4 段有声重叠", res["found"] and res["overlap_count"] == 4,
          f"count={res['overlap_count']}")
    e = res["earliest"]
    check("最早重叠为 [10,20)、时长 10s",
          (e["overlap_start"], e["overlap_end"], e["duration"]) == (10.0, 20.0, 10.0),
          str((e["overlap_start"], e["overlap_end"])))
    check("A 侧成片时段 [10,20]、出处原片 [10,20]、引用 #%d" % r1,
          (e["side_a"]["film_start"], e["side_a"]["film_end"]) == (10.0, 20.0)
          and (e["side_a"]["src_seg_start"], e["side_a"]["src_seg_end"]) == (10.0, 20.0)
          and e["side_a"]["ref_id"] == r1 and e["side_a"]["source_name"] == f"串音-主素材-{TAG}")
    check("B 侧成片时段 [100,110]、出处原片 [0,10]、引用 #%d" % r3,
          (e["side_b"]["film_start"], e["side_b"]["film_end"]) == (100.0, 110.0)
          and (e["side_b"]["src_seg_start"], e["side_b"]["src_seg_end"]) == (0.0, 10.0)
          and e["side_b"]["ref_id"] == r3)
    check("引用整片区间随结果保留（B 整片 [100,140]）",
          (e["side_b"]["ref_film_start"], e["side_b"]["ref_film_end"]) == (100.0, 140.0))

    # 开播 4 小时后投诉 + 毫秒窗口
    res_h = query(ca, cb, "04:00:00", "04:00:40")
    check("开播 4 小时后仍可查（周期按模，不逐轮展开）",
          res_h["found"] and res_h["earliest"]["overlap_start"] >= 14400.0,
          str(res_h["earliest"]))
    res_ms = query(ca, cb, 10.25, 15.75)
    check("毫秒精度：重叠 [10.25,15.75]",
          (res_ms["earliest"]["overlap_start"], res_ms["earliest"]["overlap_end"])
          == (10.25, 15.75), str(res_ms["earliest"]))

    # 片尾空档 + 首尾相接 -> 无串音
    v_tail, _ = make_version(f"短成片-{TAG}", [(sid, 0, 10, 0, "")])
    c_tail = register(make_booth(f"片尾空档展位-{TAG}"), v_tail, 50, 100)  # [50,60) 落在 A 片尾空档
    res_tail = query(ca, c_tail, 0, 200)
    check("片尾空档算静音：无重叠", not res_tail["found"] and res_tail["overlap_count"] == 0)
    c_touch = register(make_booth(f"首尾相接展位-{TAG}"), v_tail, 20, 100)  # [20,30) 紧贴 A 的 [0,20)
    res_touch = query(ca, c_touch, 0, 200)
    check("仅首尾相接不算串音", not res_touch["found"] and "未发现串音" in res_touch["message"])

    # 停播后不计入，清除停播恢复
    must_ok("POST", f"/api/carousels/{cb}/stop", {"stop_at": 11})
    res_stop = query(ca, cb, 1000, 2000)
    check("补记停播后晚段窗口无串音", not res_stop["found"])
    must_ok("POST", f"/api/carousels/{cb}/stop", {"clear": True})
    res_resume = query(ca, cb, 1000, 2000)
    check("清除停播后恢复计入、再次查到串音", res_resume["found"])

    # ---------------------------------------------------------------
    # 2. 每条引用只扣自己的消音，其他引用仍有声
    # ---------------------------------------------------------------
    print("\n[场景 2] 消音按引用各自抵扣")
    vc, (q1, q2) = make_version(f"C展位成片-{TAG}", [
        (sid, 0, 20, 0, "将被部分消音"), (sid, 0, 10, 30, "不消音")])
    # 只给 q1 登记消音 [10,20]；q2 不动
    must_ok("POST", f"/api/references/{q1}/repairs",
            {"kind": "mute", "film_start": 10, "film_end": 20, "note": "只消第一条"})
    bc = make_booth(f"C展位-{TAG}")
    cc = register(bc, vc, 0, 100)
    snap = snapshot_of(cc)
    ref_q1 = next(r for r in snap["refs"] if r["ref_id"] == q1)
    ref_q2 = next(r for r in snap["refs"] if r["ref_id"] == q2)
    check("快照里 q1 带 1 段消音、q2 无消音（每条引用只扣自己的）",
          len(ref_q1["mutes"]) == 1 and ref_q2["mutes"] == [])
    res_c = query(cc, cb, 0, 200)  # cb 已恢复播放
    check("q2 仍全程有声并产生重叠",
          res_c["found"] and any(o["side_a"]["ref_id"] == q2 for o in res_c["overlaps"]))
    check("q1 只剩 [0,10) 有声，其重叠片不含成片 [10,20] 部分",
          all(not (o["side_a"]["ref_id"] == q1 and o["side_a"]["film_end"] > 10.0 + 1e-6)
              for o in res_c["overlaps"]))

    # 整条引用消音 -> 该引用完全不产生重叠
    vd, (s1,) = make_version(f"D展位成片-{TAG}", [(sid, 0, 20, 0, "整条静音")])
    must_ok("POST", f"/api/references/{s1}/repairs",
            {"kind": "mute", "film_start": 0, "film_end": 20, "note": "整条消音"})
    cd = register(make_booth(f"D展位-{TAG}"), vd, 0, 100)
    res_d = query(cd, cb, 0, 500)
    check("整条引用消音后无任何有声重叠", not res_d["found"])

    # ---------------------------------------------------------------
    # 3. 改剪后查旧场：快照不可变
    # ---------------------------------------------------------------
    print("\n[场景 3] 改剪后查旧场（快照不可变）")
    ve, (t1,) = make_version(f"E展位成片-{TAG}", [(sid, 0, 20, 0, "登记时整条静音")])
    mute_id = must_ok("POST", f"/api/references/{t1}/repairs",
                      {"kind": "mute", "film_start": 0, "film_end": 20})["repair_id"]
    ce = register(make_booth(f"E展位-{TAG}"), ve, 0, 100)
    res_before = query(ce, cb, 0, 500)
    check("登记时整条静音 -> 无串音", not res_before["found"])

    # 登记之后才改剪：删消音、再剪掉引用
    must_ok("DELETE", f"/api/repairs/{mute_id}")
    must_ok("DELETE", f"/api/references/{t1}")
    res_after = query(ce, cb, 0, 500)
    check("改剪（删消音+剪引用）后查旧场仍无串音，快照不变", not res_after["found"])
    snap_e = snapshot_of(ce)
    check("旧快照仍保留 1 条引用与 1 段消音",
          len(snap_e["refs"]) == 1 and len(snap_e["refs"][0]["mutes"]) == 1)
    st, data = call("DELETE", f"/api/versions/{ve}")
    check("被轮播快照引用的版本禁止删除", st == 400, str(data))

    # 用改剪后的现场版本（无消音、全程有声）新登记轮播 -> 能查到新串音
    vf, (u1,) = make_version(f"F改剪版-{TAG}", [(sid, 0, 20, 0, "改剪后全程有声")])
    vg, (w1,) = make_version(f"G对照版-{TAG}", [(sid, 0, 20, 0, "同时开播对照")])
    cf = register(make_booth(f"F展位-{TAG}"), vf, 0, 100)
    cg = register(make_booth(f"G展位-{TAG}"), vg, 0, 100)
    res_new = query(cf, cg, 0, 500)
    check("改剪后新登记的轮播可查到串音，最早 [0,20)",
          res_new["found"]
          and (res_new["earliest"]["overlap_start"], res_new["earliest"]["overlap_end"])
          == (0.0, 20.0))

    # 反复查同一对轮播：留档累积、结论一致
    n_before = len(must_ok("GET", "/api/crosstalk/complaints")["complaints"])
    query(ca, cb, 0, 200, note="复查同一对")
    n_after = len(must_ok("GET", "/api/crosstalk/complaints")["complaints"])
    check("可反复查同一对轮播且每次留档", n_after == n_before + 1)

    print(f"\n== 实测结果：{passed} 通过 / {failed} 失败 ==")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"[FATAL] 实测脚本异常：{type(exc).__name__}: {exc}")
        print("请先启动服务，例如：docker compose up --build  或  "
              ".venv/bin/gunicorn -b 127.0.0.1:8000 app:create_app()")
        sys.exit(2)
