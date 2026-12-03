"""仓储层：交接单、样点、上报记录、换料单与当前来源的读写。"""

from __future__ import annotations

import sqlite3
from typing import Any, Optional

from .errors import ApiError
from .schemas import HandoverCreate, InspectionCreate, SwapCreate
from .timeutil import iso_z


HANDOVER_SELECT = """
SELECT h.id, h.code, h.edition, h.kind, h.sheet_start, h.sheet_end,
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
            "INSERT INTO handovers(code, edition, kind, sheet_start, sheet_end, delivered_at, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                data.code,
                data.edition,
                data.kind,
                data.sheet_start,
                data.sheet_end,
                delivered_at,
                data.note,
            ),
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


# --------------------------------------------------------------------------- #
# 换料：来源查询、整段校验、入账
# --------------------------------------------------------------------------- #

BRIEF_SELECT = """
SELECT h.id, h.code, h.edition, h.kind, h.sheet_start, h.sheet_end
  FROM handovers h
"""


def brief(row: sqlite3.Row) -> dict[str, Any]:
    """交接单摘要（换料响应统一用摘要，不重复样点/上报计数）。"""
    return {key: row[key] for key in ("id", "code", "edition", "kind", "sheet_start", "sheet_end")}


def get_brief(conn: sqlite3.Connection, handover_id: int) -> Optional[dict[str, Any]]:
    row = conn.execute(BRIEF_SELECT + " WHERE h.id = ?", (handover_id,)).fetchone()
    return brief(row) if row is not None else None


def current_sources(
    conn: sqlite3.Connection, handover: dict[str, Any]
) -> list[tuple[int, int]]:
    """返回该常规单号段内每个张号的当前来源单 id（张号升序）。

    未在 ``sheet_sources`` 落行的张号来源为常规单本身；故结果为
    ``[sheet_start..sheet_end]`` 上按张的 (sheet_no, source_id) 列表。
    """
    explicit = {
        row["sheet_no"]: row["source_id"]
        for row in conn.execute(
            "SELECT sheet_no, source_id FROM sheet_sources "
            "WHERE handover_id = ? AND sheet_no BETWEEN ? AND ?",
            (handover["id"], handover["sheet_start"], handover["sheet_end"]),
        ).fetchall()
    }
    return [
        (sheet_no, explicit.get(sheet_no, handover["id"]))
        for sheet_no in range(handover["sheet_start"], handover["sheet_end"] + 1)
    ]


def source_runs(conn: sqlite3.Connection, handover: dict[str, Any]) -> list[dict[str, Any]]:
    """把逐张来源合并为极大连续同源号段（连续张号 + 同一来源单）。"""
    runs: list[dict[str, Any]] = []
    head: Optional[int] = None
    head_source: Optional[int] = None
    sources: dict[int, dict[str, Any]] = {}

    for sheet_no, source_id in current_sources(conn, handover):
        if source_id not in sources:
            row = conn.execute(BRIEF_SELECT + " WHERE h.id = ?", (source_id,)).fetchone()
            if row is None:  # 理论上不会发生（外键约束），保守回退为常规单
                row = conn.execute(BRIEF_SELECT + " WHERE h.id = ?", (handover["id"],)).fetchone()
            sources[source_id] = brief(row)
        if head_source == source_id and head is not None and sheet_no == head + 1:
            runs[-1]["end"] = sheet_no
        else:
            runs.append({"start": sheet_no, "end": sheet_no, "source": sources[source_id]})
        head, head_source = sheet_no, source_id

    for run in runs:
        run["length"] = run["end"] - run["start"] + 1
    return runs


def _reprint_validation_error(
    regular: dict[str, Any],
    reprint: dict[str, Any],
    segment_start: int,
    segment_end: int,
) -> Optional[str]:
    """换入件类型/版别/同号校验；返回 422 级错误说明，None 表示通过。"""
    if reprint["kind"] != "reprint":
        return f"单号 {reprint['code']!r} 不是补印单（kind={reprint['kind']!r}），不能作为换入件"
    if reprint["edition"] != regular["edition"]:
        return (
            f"补印单 {reprint['code']!r} 的版别 {reprint['edition']!r} 与常规单版别 "
            f"{regular['edition']!r} 不一致；换料要求同版"
        )
    if not (reprint["sheet_start"] <= segment_start <= segment_end <= reprint["sheet_end"]):
        return (
            f"补印单 {reprint['code']!r} 的号段 [{reprint['sheet_start']}–{reprint['sheet_end']}] "
            f"未覆盖待换号段 [{segment_start}–{segment_end}]；补印件须同版同号"
        )
    return None


def _reprint_release_error(
    conn: sqlite3.Connection, reprint: dict[str, Any], segment_start: int, segment_end: int
) -> Optional[str]:
    """补印件按最新抽检是否对换入号段每张都有放行依据；返回 409 级错误说明，None 表示通过。"""
    from .domain import Segment, complement, compute_view

    samples = list_sample_points_with_reports(conn, reprint["id"])
    latest = compute_view(
        reprint["sheet_start"],
        reprint["sheet_end"],
        samples,
        as_of=None,
        view="latest",
        as_of_label=None,
    )
    covered = [(seg["start"], seg["end"]) for seg in latest["covered_segments"]]
    uncoverable = complement(
        segment_start,
        segment_end,
        [Segment(start, end) for start, end in covered],
    )
    if uncoverable:
        text = "、".join(f"[{seg.start}–{seg.end}]" for seg in uncoverable)
        return (
            f"补印单 {reprint['code']!r} 按最新抽检在该待换号段内仍有缺放行依据号段 {text}；"
            "只有补印件都有放行依据，才能整段换入"
        )
    return None


def _reprint_reused_error(conn: sqlite3.Connection, reprint_id: int) -> Optional[str]:
    """补印件从未换入任何单才可用；查到曾被换入即拒绝。"""
    row = conn.execute(
        "SELECT sw.code, si.sheet_no FROM swap_items si "
        "JOIN swaps sw ON sw.id = si.swap_id "
        "WHERE si.source_after_id = ? ORDER BY sw.id, si.sheet_no LIMIT 1",
        (reprint_id,),
    ).fetchone()
    if row is None:
        return None
    return (
        f"补印单已被换料单 {row['code']!r} 换入过（如张号 {row['sheet_no']}）；"
        "补印件从未换入任何单才可再次作为换入件"
    )


def _expected_source_error(
    conn: sqlite3.Connection,
    regular: dict[str, Any],
    expected_source: dict[str, Any],
    segment_start: int,
    segment_end: int,
) -> Optional[str]:
    """整段所有张号当前在手的来源都必须等于预期来源。"""
    explicit = {
        row["sheet_no"]: row["source_id"]
        for row in conn.execute(
            "SELECT sheet_no, source_id FROM sheet_sources "
            "WHERE handover_id = ? AND sheet_no BETWEEN ? AND ?",
            (regular["id"], segment_start, segment_end),
        ).fetchall()
    }
    bad: list[tuple[int, int]] = []
    for sheet_no in range(segment_start, segment_end + 1):
        source_id = explicit.get(sheet_no, regular["id"])
        if source_id != expected_source["id"]:
            bad.append((sheet_no, source_id))
    if not bad:
        return None

    cache: dict[int, str] = {regular["id"]: regular["code"], expected_source["id"]: expected_source["code"]}
    details: list[str] = []
    for sheet_no, source_id in bad[:5]:
        if source_id not in cache:
            row = conn.execute("SELECT code FROM handovers WHERE id = ?", (source_id,)).fetchone()
            cache[source_id] = row["code"] if row is not None else f"id={source_id}"
        details.append(f"张号 {sheet_no} 当前来源 {cache[source_id]!r}")
    suffix = "" if len(bad) <= 5 else f"（共 {len(bad)} 张不符）"
    return (
        f"待换号段 [{segment_start}–{segment_end}] 并非整段来自预期来源 "
        f"{expected_source['code']!r}：{'；'.join(details)}{suffix}。整段换料要求每一张都来自预期来源"
    )


def create_swap(
    conn: sqlite3.Connection,
    data: SwapCreate,
    regular: dict[str, Any],
    expected_source: dict[str, Any],
    reprint: dict[str, Any],
) -> dict[str, Any]:
    """整段换料：校验与写入在同一个 ``BEGIN IMMEDIATE`` 事务内完成。

    “退单”（任一校验不通过而被退回）只回滚，不改来源、不写换料记录，
    因此也不占用补印件；补印件是否被占用只看 ``swap_items`` 中是否作为换入方出现过。
    """
    if regular["kind"] != "regular":
        raise ApiError(
            422,
            f"常规单参数 {regular['code']!r} 是补印单；换料只能在常规单上操作",
        )
    if not (regular["sheet_start"] <= data.segment_start <= data.segment_end <= regular["sheet_end"]):
        raise ApiError(
            422,
            f"待换号段 [{data.segment_start}–{data.segment_end}] 不在常规单号段 "
            f"[{regular['sheet_start']}–{regular['sheet_end']}] 内",
        )

    # 写锁：读取校验与写入都在锁内，避免并发补登/并发换料在“判断”和“入账”之间穿插。
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        raise ApiError(409, "换料正在被其他请求处理，请稍后重试") from exc

    try:
        problem = _expected_source_error(
            conn, regular, expected_source, data.segment_start, data.segment_end
        )
        if problem is not None:
            raise ApiError(409, problem)
        problem = _reprint_validation_error(
            regular, reprint, data.segment_start, data.segment_end
        )
        if problem is not None:
            raise ApiError(422, problem)
        problem = _reprint_release_error(conn, reprint, data.segment_start, data.segment_end)
        if problem is not None:
            raise ApiError(409, problem)
        problem = _reprint_reused_error(conn, reprint["id"])
        if problem is not None:
            raise ApiError(409, problem)

        try:
            cur = conn.execute(
                "INSERT INTO swaps(code, handover_id, reprint_id, segment_start, segment_end, expected_source_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    data.code,
                    regular["id"],
                    reprint["id"],
                    data.segment_start,
                    data.segment_end,
                    expected_source["id"],
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ApiError(409, f"换料单号 {data.code!r} 已存在，换料单号必须唯一") from exc

        for sheet_no in range(data.segment_start, data.segment_end + 1):
            # 换出/换入逐个张号固化为两列；后续再换料不会改写这里的历史值。
            conn.execute(
                "INSERT INTO swap_items(swap_id, sheet_no, source_before_id, source_after_id) "
                "VALUES (?, ?, ?, ?)",
                (cur.lastrowid, sheet_no, expected_source["id"], reprint["id"]),
            )
            conn.execute(
                "INSERT INTO sheet_sources(handover_id, sheet_no, source_id) VALUES (?, ?, ?) "
                "ON CONFLICT(handover_id, sheet_no) DO UPDATE SET source_id = excluded.source_id",
                (regular["id"], sheet_no, reprint["id"]),
            )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

    return get_swap(conn, cur.lastrowid)  # type: ignore[return-value]


def _swap_payload(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """把 swaps 行组装成响应：换出/换入均取自 swap_items 的固化值。"""
    handover = get_brief(conn, row["handover_id"])
    reprint = get_brief(conn, row["reprint_id"])
    expected = get_brief(conn, row["expected_source_id"])
    assert handover is not None and reprint is not None and expected is not None

    items = []
    for item in conn.execute(
        "SELECT sheet_no, source_before_id, source_after_id FROM swap_items "
        "WHERE swap_id = ? ORDER BY sheet_no",
        (row["id"],),
    ).fetchall():
        before = get_brief(conn, item["source_before_id"])
        after = get_brief(conn, item["source_after_id"])
        assert before is not None and after is not None
        items.append(
            {
                "sheet_no": item["sheet_no"],
                "source_before": before,
                "source_after": after,
            }
        )
    segment = {
        "start": row["segment_start"],
        "end": row["segment_end"],
        "length": row["segment_end"] - row["segment_start"] + 1,
    }
    return {
        "id": row["id"],
        "code": row["code"],
        "handover": handover,
        "segment": segment,
        "expected_source": expected,
        "reprint": reprint,
        "created_at": row["created_at"],
        "items": items,
    }


def get_swap(conn: sqlite3.Connection, swap_id: int) -> Optional[dict[str, Any]]:
    row = conn.execute("SELECT * FROM swaps WHERE id = ?", (swap_id,)).fetchone()
    return _swap_payload(conn, row) if row is not None else None


def get_swap_by_code(conn: sqlite3.Connection, code: str) -> Optional[dict[str, Any]]:
    row = conn.execute("SELECT * FROM swaps WHERE code = ?", (code.strip(),)).fetchone()
    return _swap_payload(conn, row) if row is not None else None


def list_swaps_for_handover(
    conn: sqlite3.Connection, handover_id: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM swaps WHERE handover_id = ? ORDER BY id", (handover_id,)
    ).fetchall()
    return [_swap_payload(conn, row) for row in rows]
