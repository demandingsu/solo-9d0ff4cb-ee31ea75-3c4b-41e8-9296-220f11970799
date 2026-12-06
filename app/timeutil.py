"""时间解析与格式化。

核对台所有时间均以秒为内部单位（浮点，保留毫秒精度）。
录入支持三种写法：
  - 纯秒数：``90``、``90.5``
  - 分:秒：``1:30``、``1:30.5``
  - 时:分:秒：``01:02:03.250``
"""
from __future__ import annotations

import re

_MS_RE = re.compile(r"^\d+(\.\d+)?$")


class TimeParseError(ValueError):
    pass


def parse_time(value, label: str = "时间") -> float:
    """把用户输入的时间解析为秒（四舍五入到毫秒）。"""
    if value is None:
        raise TimeParseError(f"{label}不能为空")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        seconds = float(value)
    else:
        text = str(value).strip()
        if not text:
            raise TimeParseError(f"{label}不能为空")
        if _MS_RE.match(text):
            seconds = float(text)
        else:
            parts = text.split(":")
            if not 1 <= len(parts) <= 3:
                raise TimeParseError(
                    f"{label}格式无法识别：{text!r}（可用秒数，或 mm:ss / hh:mm:ss）"
                )
            try:
                nums = [float(p) for p in parts]
            except ValueError as exc:
                raise TimeParseError(f"{label}格式无法识别：{text!r}") from exc
            if any(n < 0 for n in nums):
                raise TimeParseError(f"{label}不能为负数：{text!r}")
            # 秒、分位允许小数；60 进位由 float 直接累加，显示层负责归一
            seconds = 0.0
            for n in nums:
                seconds = seconds * 60.0 + n
    if seconds < 0:
        raise TimeParseError(f"{label}不能为负数")
    return round(seconds, 3)


def fmt_time(value) -> str:
    """把秒格式化为 ``mm:ss.mmm``（超过 1 小时用 ``h:mm:ss.mmm``）。"""
    try:
        t = max(0.0, float(value))
    except (TypeError, ValueError):
        return str(value)
    total_ms = int(round(t * 1000.0))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}.{millis:03d}"
    return f"{minutes:02d}:{seconds:02d}.{millis:03d}"


def fmt_duration(value) -> str:
    """时长展示：短于 1 秒保留 3 位，否则保留 2 位秒。"""
    t = float(value)
    if abs(t - round(t)) < 1e-9:
        return f"{int(round(t))}s"
    return f"{t:.2f}s"
