"""仓储层：交接单、样点、上报记录的读写。"""

from __future__ import annotations

import sqlite3
from typing import Any, Optional

from .errors import ApiError
from .schemas import HandoverCreate, InspectionCreate
from .timeutil import iso_z


HANDOVER_SELECT = """
SELECT h.id, h.code, h.edition, h.sheet_start, h.sheet_end,
       h.delivered_at, h.note, h.created_at,
       (SELECT COUNT(*) FROM sample_points sp WHERE sp.handover_id = h.id) AS sample_count,
       (SELECT COUNT(*) FROM reports r
          JOIN sample_points sp ON sp.id = r.sample_id
         WHERE sp.handover_id = h.id) AS report_count
  FROM handovers h
"""


def handover_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def create_handover(conn: sqlite3.Connection, data: HandoverCreate) -> dict[str, Any]:
    delivered_at = iso_z(data.delivered_at)
    try:
        cur = conn.execute(
            "INSERT INTO handovers(code, edition, sheet_start, sheet_end, delivered_at, note) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (data.code, data.edition, data.sheet_start, data.sheet_end, delivered_at, data.note),
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        raise ApiError(409, f"交接单号 {data.code!r} 已存在，交接单号必须唯一") from exc
    return get_handover(conn, cur.lastrowid)  # type: ignore[return-value]


def get_handover(conn: sqlite3.Connection, handover_id: int) -> Optional[dict[str, Any]]:
    row = conn.execute(HANDOVER_SELECT + " WHERE h.id = ?", (handover_id,)).fetchone()
    return handover_to_dict(row) if row is not None else None


def get_handover_by_code(conn: sqlite3.Connection, code: str) -> Optional[dict[str, Any]]:
    row = conn.execute(HANDOVER_SELECT + " WHERE h.code = ?", (code.strip(),)).fetchone()
    return handover_to_dict(row) if row is not None else None


def list_handovers(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(HANDOVER_SELECT + " ORDER BY h.id").fetchall()
    return [handover_to_dict(row) for row in rows]


def get_sample_point_with_reports(
    conn: sqlite3.Connection, sample_id: int
) -> Optional[dict[str, Any]]:
    row = conn.execute("SELECT * FROM sample_points WHERE id = ?", (sample_id,)).fetchone()
    if row is None:
        return None
    point = dict(row)
    point["reports"] = [
        dict(r)
        for r in conn.execute(
            "SELECT id, sample_id, reported_at, qualified, note, created_at "
            "FROM reports WHERE sample_id = ? ORDER BY reported_at, id",
            (sample_id,),
        ).fetchall()
    ]
    return point


def list_sample_points_with_reports(
    conn: sqlite3.Connection, handover_id: int
) -> list[dict[str, Any]]:
    points = [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM sample_points WHERE handover_id = ? ORDER BY sheet_no",
            (handover_id,),
        ).fetchall()
    ]
    for point in points:
        point["reports"] = [
            dict(r)
            for r in conn.execute(
                "SELECT id, sample_id, reported_at, qualified, note, created_at "
                "FROM reports WHERE sample_id = ? ORDER BY reported_at, id",
                (point["id"],),
            ).fetchall()
        ]
    return points


def register_inspection(
    conn: sqlite3.Connection, handover: dict[str, Any], data: InspectionCreate
) -> tuple[dict[str, Any], dict[str, Any]]:
    """登记一次抽检上报；样点不存在则按 (交接单, 张号) 自动建档。

    每次调用都新增一条不可变上报事件：补登旧时间记录、用更新的上报时间改判，
    都只是插入新行；同一样点相同上报时间由业务检查 + UNIQUE 约束双重拒绝。
    """
    if not (handover["sheet_start"] <= data.sheet_no <= handover["sheet_end"]):
        raise ApiError(
            422,
            f"样点张号 {data.sheet_no} 不在交接号段 "
            f"[{handover['sheet_start']}–{handover['sheet_end']}] 内；"
            f"本接口只管同一版连续编号的该交接号段",
        )

    reported_at = iso_z(data.reported_at)

    point_row = conn.execute(
        "SELECT * FROM sample_points WHERE handover_id = ? AND sheet_no = ?",
        (handover["id"], data.sheet_no),
    ).fetchone()

    if point_row is None:
        try:
            cur = conn.execute(
                "INSERT INTO sample_points(handover_id, sheet_no) VALUES (?, ?)",
                (handover["id"], data.sheet_no),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:  # 并发下另一请求已建样点
            conn.rollback()
            point_row = conn.execute(
                "SELECT * FROM sample_points WHERE handover_id = ? AND sheet_no = ?",
                (handover["id"], data.sheet_no),
            ).fetchone()
            if point_row is None:
                raise ApiError(409, f"样点张号 {data.sheet_no} 建档冲突") from exc
        sample_id = point_row["id"] if point_row is not None else cur.lastrowid
    else:
        sample_id = point_row["id"]

    duplicate = conn.execute(
        "SELECT id FROM reports WHERE sample_id = ? AND reported_at = ?",
        (sample_id, reported_at),
    ).fetchone()
    if duplicate is not None:
        raise ApiError(
            409,
            f"样点张号 {data.sheet_no} 在上报时间 {reported_at} 已存在登记记录；"
            "同一样点的上报时间必须唯一。如需改判，请使用一个新的上报时间再次登记。",
        )

    try:
        cur = conn.execute(
            "INSERT INTO reports(sample_id, reported_at, qualified, note) "
            "VALUES (?, ?, ?, ?)",
            (sample_id, reported_at, 1 if data.qualified else 0, data.note),
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        raise ApiError(
            409,
            f"样点张号 {data.sheet_no} 的上报时间 {reported_at} 与已有记录冲突"
            "（同一样点上报时间须唯一）",
        ) from exc

    report_row = conn.execute("SELECT * FROM reports WHERE id = ?", (cur.lastrowid,)).fetchone()
    point = get_sample_point_with_reports(conn, sample_id)
    assert point is not None and report_row is not None
    return point, dict(report_row)
