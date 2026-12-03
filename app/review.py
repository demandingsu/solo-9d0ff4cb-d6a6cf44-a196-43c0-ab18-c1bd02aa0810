"""复核结果组装：同一份已入库记录，计算 at_handover 与 latest 两个视角。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from .domain import compute_view
from .repo import handover_to_dict, list_sample_points_with_reports
from .timeutil import iso_z, parse_ts


STORAGE_NOTE = (
    "at_handover 与 latest 两个视角均由同一份 sample_points/reports 已入库记录实时计算，"
    "不存在第二份结论数据；新增补登或改判记录后，再次查询即得到新结果。"
)


def build_review(conn: sqlite3.Connection, handover_row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    handover = handover_to_dict(handover_row) if isinstance(handover_row, sqlite3.Row) else dict(handover_row)
    samples = list_sample_points_with_reports(conn, handover["id"])

    delivered_at = parse_ts(handover["delivered_at"])
    at_handover = compute_view(
        handover["sheet_start"],
        handover["sheet_end"],
        samples,
        as_of=delivered_at,
        view="at_handover",
        as_of_label=handover["delivered_at"],
    )
    latest = compute_view(
        handover["sheet_start"],
        handover["sheet_end"],
        samples,
        as_of=None,
        view="latest",
        as_of_label=None,
    )

    return {
        "handover": handover,
        "at_handover": at_handover,
        "latest": latest,
        "computed_at": iso_z(datetime.now(timezone.utc)),
        "storage_note": STORAGE_NOTE,
    }
