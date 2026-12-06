#!/usr/bin/env python3
"""HTML 页面冒烟检查（纯标准库）：对运行中的服务抓取关键页面并校验渲染内容。

用法：python scripts/smoke_html.py [BASE_URL]
"""
from __future__ import annotations

import sys
import urllib.request

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

checks = 0
failed = 0


def fetch(path: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(BASE_URL.rstrip("/") + path, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        return 0, f"FETCH_ERROR: {exc}"


def expect(path: str, markers: list[str]) -> None:
    global checks, failed
    status, html = fetch(path)
    for marker in markers:
        checks += 1
        ok = status == 200 and marker in html
        print(f"  [{'PASS' if ok else 'FAIL'}] GET {path} <- {marker!r} (status={status})")
        if not ok:
            failed += 1


def main() -> int:
    print(f"== HTML 冒烟检查 target={BASE_URL} ==")
    expect("/static/style.css", [":root", "badge-danger"])
    expect("/", [
        "口述史撤回 · 漏修核对台",
        "逐版核对结果",
        "【演示】v1 初剪",
        "05:20.000",   # 重复引用 r3 缺口起点
        "26:20.000",   # r2 声音缺口终点
        "处漏修 · 不可交片",
        "新建剪辑版本",
    ])
    expect("/sources", [
        "原素材与撤回禁用段",
        "画段·禁用画面",
        "声段·禁用声音",
        "30:00.000 – 31:00.000",
    ])
    expect("/versions/1", [
        "#1 【演示】v1 初剪",
        "逐版漏修清单",
        "登记修补",
        "按当前漏段一键补登",
        "同段素材重复引用 ×2",
        "05:20.000", "06:20.000",
        "25:50.000", "26:20.000",
        "本版尚不可交片",
        "录入引用（原速）",
    ])
    expect("/versions/2", [
        "#2 【演示】v2 精剪（待处理预告）",
        "修补继承记录",
        "已保留修补（2）",
        "已复制 3 条引用、2 条修补",
    ])
    print(f"\n== HTML 冒烟结果：{checks - failed}/{checks} 通过 ==")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
