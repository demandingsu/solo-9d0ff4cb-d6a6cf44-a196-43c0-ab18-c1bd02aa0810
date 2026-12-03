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


def main() -> None:
    db_path = os.environ.get("DB_PATH", "data/trace.db")
    conn = connect(db_path)
    try:
        init_schema(conn)
        created = seed_demo(conn)
        print(f"demo seed: {'created ' + DEMO_CODE if created else DEMO_CODE + ' already exists, skipped'} ({db_path})")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
