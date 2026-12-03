"""SQLite 连接与表结构。

存储单位：
- ``handovers``：一张交接单 = 一个同一版连续号段（sheet_start..sheet_end，含两端）+ 实交时间；
  ``kind='regular'`` 为常规单，``kind='reprint'`` 为装订返工用的补印单（同版同号）；
- ``sample_points``：一个样点 = 交接单内一个样点张号（交接单内张号唯一）；
- ``reports``：一次上报事件 = 某样点在某上报时间的合格结论（同一样点上报时间唯一）；
- ``swaps``：一次已入账的换料单，记录常规单、待换号段、换出（预期来源）与换入（补印单）；
- ``sheet_sources``：常规单内某张号当前在手的来源单；未落行的张号默认来源为常规单本身。

缺依据/有依据号段是读取时由领域逻辑实时计算的派生单位，不另存第二份结论，
保证“当时”和“最新”两份结果基于同一份已入库记录。换料只追加 ``swaps`` 并更新
``sheet_sources``，换料历史中换出/换入的来源值保持不变。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS handovers (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    code         TEXT    NOT NULL UNIQUE,
    edition      TEXT    NOT NULL,
    kind         TEXT    NOT NULL DEFAULT 'regular' CHECK (kind IN ('regular', 'reprint')),
    sheet_start  INTEGER NOT NULL CHECK (sheet_start >= 1),
    sheet_end    INTEGER NOT NULL CHECK (sheet_end >= sheet_start),
    delivered_at TEXT    NOT NULL,
    note         TEXT,
    created_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE TABLE IF NOT EXISTS sample_points (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    handover_id INTEGER NOT NULL REFERENCES handovers(id) ON DELETE CASCADE,
    sheet_no    INTEGER NOT NULL CHECK (sheet_no >= 1),
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (handover_id, sheet_no)
);

CREATE TABLE IF NOT EXISTS reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sample_id   INTEGER NOT NULL REFERENCES sample_points(id) ON DELETE CASCADE,
    reported_at TEXT    NOT NULL,
    qualified   INTEGER NOT NULL CHECK (qualified IN (0, 1)),
    note        TEXT,
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE (sample_id, reported_at)
);

CREATE INDEX IF NOT EXISTS idx_sample_points_handover
    ON sample_points(handover_id, sheet_no);
CREATE INDEX IF NOT EXISTS idx_reports_sample_time
    ON reports(sample_id, reported_at);

CREATE TABLE IF NOT EXISTS swaps (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    code                TEXT    NOT NULL UNIQUE,
    handover_id         INTEGER NOT NULL REFERENCES handovers(id) ON DELETE CASCADE,
    reprint_id          INTEGER NOT NULL REFERENCES handovers(id),
    segment_start       INTEGER NOT NULL,
    segment_end         INTEGER NOT NULL CHECK (segment_end >= segment_start),
    expected_source_id  INTEGER NOT NULL REFERENCES handovers(id),
    created_at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK (segment_start >= 1)
);

CREATE TABLE IF NOT EXISTS swap_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    swap_id         INTEGER NOT NULL REFERENCES swaps(id) ON DELETE CASCADE,
    sheet_no        INTEGER NOT NULL,
    source_before_id INTEGER NOT NULL REFERENCES handovers(id),
    source_after_id  INTEGER NOT NULL REFERENCES handovers(id),
    CHECK (sheet_no >= 1)
);

CREATE TABLE IF NOT EXISTS sheet_sources (
    handover_id INTEGER NOT NULL REFERENCES handovers(id) ON DELETE CASCADE,
    sheet_no    INTEGER NOT NULL CHECK (sheet_no >= 1),
    source_id   INTEGER NOT NULL REFERENCES handovers(id),
    PRIMARY KEY (handover_id, sheet_no)
);

CREATE INDEX IF NOT EXISTS idx_swaps_handover ON swaps(handover_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_swap_items_sheet ON swap_items(swap_id, sheet_no);
"""


def connect(db_path: str | Path) -> sqlite3.Connection:
    """打开一个行工厂为 Row 的 SQLite 连接。"""
    path = Path(db_path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.DatabaseError:
        # 内存库或特殊文件系统下 WAL 不可用时退化为默认日志
        pass
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    # 兼容旧库：基线版本没有 ``kind`` 列，旧库升级时补列并默认为常规单。
    columns = {row[1] for row in conn.execute("PRAGMA table_info(handovers)").fetchall()}
    if "kind" not in columns:
        conn.execute(
            "ALTER TABLE handovers ADD COLUMN kind TEXT NOT NULL DEFAULT 'regular' "
            "CHECK (kind IN ('regular', 'reprint'))"
        )
    conn.commit()
