#!/usr/bin/env python3
"""对正在运行的核对台做端到端实测（纯标准库，无需 requests）。

用法：
    python scripts/verify_scenarios.py [BASE_URL]
默认 BASE_URL=http://127.0.0.1:8000

实测两个规定场景：
  A. 重复引用：同一原片禁用段在正片/预告两个成片位置出现，只修一处时另一处
     必须仍被列为漏修；两处都登记后才“可交片”。
  B. 剪掉再加回：母版修补齐全；新剪中保留段坐标不变可继承，被剪掉后移位
     重新加回的段匹配不上、必须重新登记；另外验证“复制版本→删除引用→
     同坐标加回”后修补不会自动带回。

脚本退出码 0 表示全部断言通过。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# 允许从仓库根直接运行（本脚本不依赖 app 包，仅为统一风格）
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


def audit(vid: int) -> dict:
    return must_ok("GET", f"/api/versions/{vid}/audit")["audit"]


def main() -> int:
    print(f"== 核对台端到端实测  target={BASE_URL}  tag={TAG}")

    # 0. 健康检查
    status, health = call("GET", "/api/health")
    check("健康检查 /api/health", status == 200 and health.get("ok") is True, f"{status} {health}")

    # 1. 准备原素材与撤回禁用段（画段 + 声段，同一区间）
    sid = must_ok("POST", "/api/sources", {
        "name": f"实测源-{TAG}", "duration": 600,
        "note": "verify_scenarios 自动创建",
    })["source_id"]
    fv = must_ok("POST", f"/api/sources/{sid}/forbidden",
                 {"kind": "video", "src_start": 100, "src_end": 160,
                  "note": "受访者撤回：身份画面"})["forbidden_id"]
    fa = must_ok("POST", f"/api/sources/{sid}/forbidden",
                 {"kind": "audio", "src_start": 100, "src_end": 160,
                  "note": "受访者撤回：关键陈述"})["forbidden_id"]
    print(f"  准备：source={sid} forbidden video={fv} audio={fa}")

    # ------------------------------------------------------------------
    # 场景 A：重复引用（同一素材区间在两个成片位置各出现一次）
    # ------------------------------------------------------------------
    print("\n[场景 A] 重复引用：正片位置 + 预告位置")
    va = must_ok("POST", "/api/versions", {"name": f"实测-重复引用-{TAG}"})["version_id"]
    r1 = must_ok("POST", f"/api/versions/{va}/references", {
        "source_id": sid, "src_start": 0, "src_end": 200, "film_start": 50,
        "note": "正片引用",
    })["reference_id"]
    r2 = must_ok("POST", f"/api/versions/{va}/references", {
        "source_id": sid, "src_start": 0, "src_end": 200, "film_start": 400,
        "note": "预告引用",
    })["reference_id"]

    a = audit(va)
    expected = {
        ("video", 150.0, 210.0, r1),
        ("audio", 150.0, 210.0, r1),
        ("video", 500.0, 560.0, r2),
        ("audio", 500.0, 560.0, r2),
    }
    actual = {(g["kind"], g["film_start"], g["film_end"], g["reference_id"]) for g in a["gaps"]}
    check("初次核算列出 4 个缺口（2 位置 × 画/声）", actual == expected,
          f"actual={sorted(actual)}")
    check("重复引用被识别 reuse_count=2",
          a["reuse_counts"].get(str(r1)) == 2 and a["reuse_counts"].get(str(r2)) == 2,
          str(a["reuse_counts"]))
    check("缺口带原片出处（素材名/原片区间/引用映射）",
          all(g["source_name"] == f"实测源-{TAG}" and g["src_lo"] == 100.0 and g["src_hi"] == 160.0
              and g["ref_film_start"] in (50.0, 400.0) for g in a["gaps"]))
    check("未修补时不可交片", a["deliverable"] is False)

    # 只修正片那一处
    must_ok("POST", f"/api/references/{r1}/repairs",
            {"kind": "mask", "film_start": 150, "film_end": 210, "note": "正片打码"})
    must_ok("POST", f"/api/references/{r1}/repairs",
            {"kind": "mute", "film_start": 150, "film_end": 210, "note": "正片消音"})
    a = audit(va)
    actual = {(g["kind"], g["film_start"], g["film_end"], g["reference_id"]) for g in a["gaps"]}
    check("只修正片后，预告两处缺口仍在 [500,560]",
          actual == {("video", 500.0, 560.0, r2), ("audio", 500.0, 560.0, r2)},
          f"actual={sorted(actual)}")
    check("打码/消音未跨引用抵扣", all(g["reference_id"] == r2 for g in a["gaps"]))

    # 修预告
    must_ok("POST", f"/api/references/{r2}/repairs",
            {"kind": "mask", "film_start": 500, "film_end": 560, "note": "预告打码"})
    must_ok("POST", f"/api/references/{r2}/repairs",
            {"kind": "mute", "film_start": 500, "film_end": 560, "note": "预告消音"})
    a = audit(va)
    check("两处都登记后无缺口、可交片", a["deliverable"] is True and a["gap_count"] == 0,
          f"gaps={a['gap_count']}")

    # 类型隔离补充：删掉 r2 的消音，画面仍被打码覆盖 -> 只剩声音缺口
    # 找到 r2 的 mute 修补 id
    r2_repairs = next(r for r in a["refs"] if r["id"] == r2)["repairs"]
    mute_id = next(p["id"] for p in r2_repairs if p["kind"] == "mute")
    must_ok("DELETE", f"/api/repairs/{mute_id}")
    a = audit(va)
    check("删除预告消音后仅声音缺口重现（打码不抵声段）",
          a["gap_count"] == 1 and a["gaps"][0]["kind"] == "audio"
          and a["gaps"][0]["film_start"] == 500.0 and a["gaps"][0]["film_end"] == 560.0,
          str([(g["kind"], g["film_start"], g["film_end"]) for g in a["gaps"]]))
    must_ok("POST", f"/api/references/{r2}/repairs",
            {"kind": "mute", "film_start": 500, "film_end": 560, "note": "重新消音"})
    check("重新消音后恢复可交片", audit(va)["deliverable"] is True)

    # ------------------------------------------------------------------
    # 场景 B：剪掉再加回 + 改剪继承规则（使用独立素材与 [10,30] 禁用段）
    # ------------------------------------------------------------------
    print("\n[场景 B] 剪掉再加回与坐标继承")
    sid_b = must_ok("POST", "/api/sources", {
        "name": f"实测源B-{TAG}", "duration": 600,
        "note": "verify_scenarios 场景B自动创建",
    })["source_id"]
    must_ok("POST", f"/api/sources/{sid_b}/forbidden",
            {"kind": "video", "src_start": 10, "src_end": 30, "note": "B 撤回画段"})
    must_ok("POST", f"/api/sources/{sid_b}/forbidden",
            {"kind": "audio", "src_start": 10, "src_end": 30, "note": "B 撤回声段"})

    vb = must_ok("POST", "/api/versions", {"name": f"实测-母版-{TAG}"})["version_id"]
    k1 = must_ok("POST", f"/api/versions/{vb}/references", {
        "source_id": sid_b, "src_start": 0, "src_end": 60, "film_start": 0, "note": "保留段 K",
    })["reference_id"]
    c1 = must_ok("POST", f"/api/versions/{vb}/references", {
        "source_id": sid_b, "src_start": 0, "src_end": 60, "film_start": 100,
        "note": "C 段（将被剪掉后移位加回）",
    })["reference_id"]
    # K 在成片 [0,60]，禁用 [10,30] 映射 [10,30]；C 在成片起点 100，映射 [110,130]
    for rid, kind, s, e in (
        (k1, "mask", 10, 30), (k1, "mute", 10, 30),
        (c1, "mask", 110, 130), (c1, "mute", 110, 130),
    ):
        must_ok("POST", f"/api/references/{rid}/repairs",
                {"kind": kind, "film_start": s, "film_end": e})
    check("母版 B 无缺口可交片", audit(vb)["deliverable"] is True)

    # B1：新剪手工录入：K 坐标不变；C 剪掉后在 260 重新加回（位置变了）
    vc = must_ok("POST", "/api/versions", {"name": f"实测-改剪-{TAG}"})["version_id"]
    k2 = must_ok("POST", f"/api/versions/{vc}/references", {
        "source_id": sid_b, "src_start": 0, "src_end": 60, "film_start": 0, "note": "保留段 K",
    })["reference_id"]
    c2 = must_ok("POST", f"/api/versions/{vc}/references", {
        "source_id": sid_b, "src_start": 0, "src_end": 60, "film_start": 260,
        "note": "C 段剪掉后移位再加回",
    })["reference_id"]
    rep = must_ok("POST", f"/api/versions/{vc}/inherit", {"from_version": vb})["carry_report"]
    check("继承：坐标未变的 K 的 2 条修补被保留",
          len(rep["carried"]) == 2 and {c["reference_id"] for c in rep["carried"]} == {k2},
          f"carried={[(c['reference_id'], c['kind']) for c in rep['carried']]}")
    check("继承：移位加回的 C 的 2 条修补进入 skipped",
          len(rep["skipped"]) == 2 and all("重新登记" in s["reason"] for s in rep["skipped"]),
          f"skipped={[(s['film_start'], s['reason'][:20]) for s in rep['skipped']]}")
    a = audit(vc)
    check("改剪版只在 C 的新位置 [270,290] 有双缺口",
          {(g["kind"], g["film_start"], g["film_end"], g["reference_id"]) for g in a["gaps"]}
          == {("video", 270.0, 290.0, c2), ("audio", 270.0, 290.0, c2)},
          str([(g["kind"], g["film_start"], g["film_end"], g["reference_id"]) for g in a["gaps"]]))
    auto_b1 = must_ok("POST", f"/api/references/{c2}/auto-register")
    a = audit(vc)
    check("对剪掉再加回段重新登记（一键补登 2 条）后可交片",
          auto_b1["count"] == 2 and a["deliverable"] is True and a["gap_count"] == 0,
          f"auto={auto_b1['count']} gaps={a['gap_count']}")

    # B2：复制母版 -> 删除复制出的 C 引用（剪掉，级联删修补）-> 同坐标加回，仍须重登
    fork_resp = must_ok("POST", "/api/versions",
                        {"name": f"实测-复制改剪-{TAG}", "clone_from": vb})
    vd = fork_resp["version_id"]
    check("复制母版时 4 条修补全部随坐标复制", len(fork_resp["carry_report"]["carried"]) == 4)
    ad = audit(vd)
    c_copy = next(r["id"] for r in ad["refs"] if r["film_start"] == 100.0)
    check("复制版初始可交片", ad["deliverable"] is True)
    must_ok("DELETE", f"/api/references/{c_copy}")
    ad = audit(vd)
    check("剪掉 C 引用后该版无 C 引用（内容已不在片中，故无缺口）",
          all(r["id"] != c_copy for r in ad["refs"]))
    c_readd = must_ok("POST", f"/api/versions/{vd}/references", {
        "source_id": sid_b, "src_start": 0, "src_end": 60, "film_start": 100,
        "note": "同坐标剪掉再加回（新引用实例）",
    })["reference_id"]
    ad = audit(vd)
    check("同坐标再加回后缺口重新出现且无修补（须重新登记）",
          not ad["deliverable"]
          and {(g["kind"], g["film_start"], g["film_end"], g["reference_id"]) for g in ad["gaps"]}
          == {("video", 110.0, 130.0, c_readd), ("audio", 110.0, 130.0, c_readd)},
          str([(g["kind"], g["film_start"], g["film_end"], g["reference_id"]) for g in ad["gaps"]]))
    created = must_ok("POST", f"/api/references/{c_readd}/auto-register")
    check("重新登记后复制版可交片",
          created["count"] == 2 and audit(vd)["deliverable"] is True)

    # 3. 总览状态包含全部实测版本且数量正确
    state = must_ok("GET", "/api/state")
    names = {v["name"] for v in state["versions"]}
    for n in (f"实测-重复引用-{TAG}", f"实测-母版-{TAG}", f"实测-改剪-{TAG}",
              f"实测-复制改剪-{TAG}"):
        check(f"总览包含版本 {n}", n in names)

    print(f"\n== 实测结果：{passed} 通过 / {failed} 失败 ==")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # 网络/服务未启动等
        print(f"[FATAL] 实测脚本异常：{type(exc).__name__}: {exc}")
        print("请先启动服务，例如：docker compose up --build  或  "
              ".venv/bin/gunicorn -b 127.0.0.1:8000 app:create_app()")
        sys.exit(2)
