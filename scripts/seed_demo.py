#!/usr/bin/env python3
"""写入一份演示核对数据（可重复执行：按名称去重）。

用法：
    AUDIT_DB=/data/audit.db python scripts/seed_demo.py     # 容器内
    .venv/bin/python scripts/seed_demo.py                   # 本地（默认 data/audit.db）
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services as S  # noqa: E402
from app.db import connect, init_db  # noqa: E402


def main() -> None:
    conn = connect()
    init_db(conn)

    existing = conn.execute(
        "SELECT id FROM sources WHERE name = ?",
        ("【演示】2026-11-02 口述史主素材（机位A）",),
    ).fetchone()
    if existing:
        print(f"演示数据已存在（source #{existing['id']}），跳过。")
        return

    sid = S.create_source(
        conn,
        "【演示】2026-11-02 口述史主素材（机位A）",
        duration="42:00",
        note="种子数据，可随时在页面删除",
    )
    # 受访者撤回：一段同时撤画面与声音；另有一处只撤声音
    S.add_forbidden(conn, sid, "video", "30:00", "31:00", "撤回：出现第三方姓名牌与正脸")
    S.add_forbidden(conn, sid, "audio", "30:00", "31:00", "撤回：第三方姓名陈述")
    S.add_forbidden(conn, sid, "audio", "40:00", "40:30", "撤回：结尾评价中涉及个人隐私")

    v1, _ = S.create_version(conn, "【演示】v1 初剪")
    # R1：正片使用 29:40–31:40，成片起点 10:00；
    # 撤回段原片 30:00–31:00 相对入点偏移 20s–80s -> 成片 10:20–11:20，已打码+消音
    r1 = S.add_reference(conn, v1, sid, "29:40", "31:40", "10:00", "正片主体段落")
    S.add_repair(conn, r1, "mask", "10:20", "11:20", "姓名牌/面部打码（已做）")
    S.add_repair(conn, r1, "mute", "10:20", "11:20", "撤回陈述消音（已做）")

    # R2：结尾段 39:10–41:00，成片起点 25:00；40:00–40:30 映射到 25:50–26:20，尚未消音
    r2 = S.add_reference(conn, v1, sid, "39:10", "41:00", "25:00", "正片结尾段落")
    # 故意不登记 r2 的消音 -> 页面应列出声音漏修 [25:50,26:20]

    # R3：与 R1 同出处的重复引用（29:40–31:40），用于 30s 预告，成片起点 05:00；
    # 撤回段映射到 05:20–06:20，未修 -> 画面+声音各一处缺口
    r3 = S.add_reference(conn, v1, sid, "29:40", "31:40", "05:00", "30 秒预告复用段")

    # v2：从 v1 复制的改剪版（修补随坐标继承），演示继承记录
    v2, report = S.create_version(conn, "【演示】v2 精剪（待处理预告）", clone_from=v1)
    print(f"种子完成：source={sid} versions={v1},{v2}；v2 继承修补 {len(report['carried'])} 条")
    print("打开 http://127.0.0.1:8000/ 查看逐版漏修清单。")
    conn.close()


if __name__ == "__main__":
    main()
