"""演示数据：幂等写入一张覆盖“补登旧记录 + 新上报时间改判 + 交接后上报”的交接单。

既可在容器启动时由 ``SEED_DEMO=true`` 自动执行（见 main.lifespan），
也可手动运行：``DB_PATH=data/trace.db python -m app.seed``。
"""

from __future__ import annotations

import os
import sqlite3

from .db import connect, init_schema
from .repo import create_handover, get_handover_by_code, register_inspection
from .schemas import HandoverCreate, InspectionCreate
from .timeutil import parse_ts

DEMO_CODE = "JJ-DEMO-20261201-01"


def seed_demo(conn: sqlite3.Connection) -> bool:
    """写入演示交接单；已存在同 code 时跳过，返回是否本次新建。"""
    if get_handover_by_code(conn, DEMO_CODE) is not None:
        return False

    handover = create_handover(
        conn,
        HandoverCreate(
            code=DEMO_CODE,
            edition="EDITION-A / 教材彩印版",
            sheet_start=1001,
            sheet_end=1200,
            delivered_at=parse_ts("2026-12-01T18:00:00+08:00"),
            note="演示单：含历史补登、交接后上报、次日新时间改判等场景",
        ),
    )

    def register(sheet_no: int, reported_at: str, qualified: bool, note: str | None = None) -> None:
        register_inspection(
            conn,
            handover,
            InspectionCreate(
                sheet_no=sheet_no,
                reported_at=parse_ts(reported_at),
                qualified=qualified,
                note=note,
            ),
        )

    # 1010：交接前合格；次日用更新的上报时间改判为不合格（只影响 latest 视角）
    register(1010, "2026-12-01T09:00:00+08:00", True, "开机首件抽检合格")
    register(1010, "2026-12-02T09:30:00+08:00", False, "次日复检发现色差，按新上报时间改判不合格")

    # 1030：交接当日不合格，且无后续上报
    register(1030, "2026-12-01T10:00:00+08:00", False, "套印偏差超标")

    # 1050 / 1070：相邻且都合格 -> [1050,1070] 有依据（两个视角一致）
    register(1050, "2026-12-01T11:00:00+08:00", True)
    register(1070, "2026-12-01T12:00:00+08:00", True)

    # 1090：先补登一条更早的合格上报，再在交接当日登记不合格（当时结论取最后一次=不合格）
    register(1090, "2026-11-30T16:00:00+08:00", True, "补登：此前早已上报的抽检记录")
    register(1090, "2026-12-01T13:00:00+08:00", False, "交接当日复核不合格")

    # 1110：只有一条早于交接的补登合格记录
    register(1110, "2026-11-29T10:00:00+08:00", True, "补登：早于交接的历史上报")

    # 1130：唯一上报发生在实交之后 -> at_handover 无结论；latest 合格
    register(1130, "2026-12-02T08:00:00+08:00", True, "交接完成后才上报的抽检结论")

    # 1150：交接前合格，与 1130 在 latest 视角下组成合格相邻对 [1130,1150]
    register(1150, "2026-12-01T16:00:00+08:00", True, "交接前末次抽检合格")

    conn.commit()
    return True


# --------------------------------------------------------------------------- #
# 演示用：装订返工换料（常规单 + 补印单）
# --------------------------------------------------------------------------- #

REWORK_CODE = "JJ-DEMO-20261203-01"
REPRINT_CODE = "JJ-DEMO-20261203-01-BU"
SWAP_CODES = ("HL-DEMO-20261203-01", "HL-DEMO-20261203-02")


def seed_rework(conn: sqlite3.Connection) -> bool:
    """写入返工换料演示单：常规单 + 两张补印单 + 两次换料（幂等）。"""
    if get_handover_by_code(conn, REWORK_CODE) is not None:
        return False

    regular = create_handover(
        conn,
        HandoverCreate(
            code=REWORK_CODE,
            edition="EDITION-A / 教材彩印版",
            sheet_start=1001,
            sheet_end=1200,
            delivered_at=parse_ts("2026-12-03T09:00:00+08:00"),
            note="演示单：装订返工换料，常规单；补印件见 -BU / -BU2 两张补印单",
        ),
    )
    reprint = create_handover(
        conn,
        HandoverCreate(
            code=REPRINT_CODE,
            edition="EDITION-A / 教材彩印版",
            kind="reprint",
            sheet_start=1080,
            sheet_end=1100,
            delivered_at=parse_ts("2026-12-03T09:30:00+08:00"),
            note="演示单：同版同号补印件（1080–1100），整单抽检合格",
        ),
    )
    reprint2 = create_handover(
        conn,
        HandoverCreate(
            code=REPRINT_CODE + "2",
            edition="EDITION-A / 教材彩印版",
            kind="reprint",
            sheet_start=1080,
            sheet_end=1100,
            delivered_at=parse_ts("2026-12-03T14:00:00+08:00"),
            note="演示单：同一号段第二次补印，供二次换料",
        ),
    )

    def register(handover: dict, sheet_no: int, reported_at: str, qualified: bool, note: str) -> None:
        register_inspection(
            conn,
            handover,
            InspectionCreate(
                sheet_no=sheet_no,
                reported_at=parse_ts(reported_at),
                qualified=qualified,
                note=note,
            ),
        )

    for sheet_no in (1080, 1090, 1100):
        register(reprint, sheet_no, "2026-12-03T09:20:00+08:00", True, "补印件抽检合格")
    for sheet_no in (1080, 1090, 1100):
        register(reprint2, sheet_no, "2026-12-03T13:50:00+08:00", True, "第二张补印件抽检合格")

    from .errors import ApiError
    from .repo import create_swap
    from .schemas import SwapCreate

    def swap(code: str, expected: dict, to: dict) -> None:
        try:
            create_swap(
                conn,
                SwapCreate(
                    code=code,
                    handover_code=REWORK_CODE,
                    segment_start=to["sheet_start"],
                    segment_end=to["sheet_end"],
                    expected_source_code=expected["code"],
                    reprint_code=to["code"],
                ),
                get_handover_by_code(conn, REWORK_CODE),
                expected,
                to,
            )
        except ApiError:
            conn.rollback()

    swap(SWAP_CODES[0], regular, reprint)
    swap(SWAP_CODES[1], reprint, reprint2)
    conn.commit()
    return True


def main() -> None:
    db_path = os.environ.get("DB_PATH", "data/trace.db")
    conn = connect(db_path)
    try:
        init_schema(conn)
        created = seed_demo(conn)
        rework = seed_rework(conn)
        print(
            f"demo seed: {DEMO_CODE} ({'created' if created else 'already exists, skipped'}), "
            f"{REWORK_CODE} ({'created' if rework else 'already exists, skipped'}) ({db_path})"
        )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
