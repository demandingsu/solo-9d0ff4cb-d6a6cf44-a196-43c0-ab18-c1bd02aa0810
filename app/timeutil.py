"""时间解析与归一化。

业务约定：
- 所有时间在库内统一存为 UTC 的 ``...Z`` 固定宽度字符串，保证字典序即时间序；
- 带时区偏移的输入（如 ``2026-12-01T18:00:00+08:00``）先换算到 UTC；
- 不带时区的朴素时间一律按 UTC 解释（接口文档中明确说明，避免隐式时区假设）。
"""

from __future__ import annotations

from datetime import datetime, timezone


def parse_ts(value: str | datetime) -> datetime:
    """把 ISO-8601 字符串或 datetime 归一化为 aware UTC datetime。"""
    if isinstance(value, datetime):
        dt = value
    else:
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_z(value: str | datetime) -> str:
    """归一化为 ``YYYY-MM-DDTHH:MM:SS.ffffffZ`` 字符串。"""
    dt = parse_ts(value)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
