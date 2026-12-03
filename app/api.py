"""HTTP 路由：交接单录入、抽检登记、双视角追查、换料与来源追查。"""

from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Request

from . import repo
from .db import connect
from .domain import COVERAGE_RULE
from .errors import ApiError
from .review import build_review
from .schemas import (
    HandoverCreate,
    HandoverDetailOut,
    HandoverOut,
    InspectionCreate,
    InspectionRegisteredOut,
    InspectionRequest,
    ReviewOut,
    SourcesOut,
    SwapCreate,
    SwapOut,
)

router = APIRouter(prefix="/api", tags=["印张质检追查"])


def get_conn(request: Request):
    """每请求一个 SQLite 连接；路由内显式 commit，异常时关闭即回滚。"""
    conn = connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()


def require_handover(conn: sqlite3.Connection, handover_id: int) -> dict:
    handover = repo.get_handover(conn, handover_id)
    if handover is None:
        raise ApiError(404, f"交接单 id={handover_id} 不存在")
    return handover


def detail_payload(conn: sqlite3.Connection, handover: dict) -> dict:
    payload = dict(handover)
    payload["sample_points"] = repo.list_sample_points_with_reports(conn, handover["id"])
    return payload


def registered_payload(
    conn: sqlite3.Connection, handover: dict, sample_point: dict, report: dict
) -> dict:
    fresh_handover = repo.get_handover(conn, handover["id"])
    assert fresh_handover is not None
    return {
        "message": (
            "登记成功。同一样点可在新的上报时间再次登记以改判；"
            "复核交接当时取 reported_at <= 实交时间 的最后一次上报，"
            "最新抽检取每个样点全部上报中的最新一次。"
        ),
        "handover": fresh_handover,
        "sample_point": sample_point,
        "report": report,
    }


@router.get("/rule", summary="查看放行依据规则的正式表述")
def get_rule() -> dict:
    return {"rule": COVERAGE_RULE, "time_semantics": "朴素时间按 UTC；带偏移时间换算为 UTC 后比较"}


@router.post(
    "/handovers",
    response_model=HandoverOut,
    status_code=201,
    summary="1. 录入交接号段与实交时间",
)
def create_handover(
    body: HandoverCreate, conn: sqlite3.Connection = Depends(get_conn)
) -> dict:
    return repo.create_handover(conn, body)


@router.get(
    "/handovers",
    response_model=list[HandoverOut],
    summary="交接单列表（含样点数/上报数）",
)
def list_handovers(conn: sqlite3.Connection = Depends(get_conn)) -> list[dict]:
    return repo.list_handovers(conn)


@router.get(
    "/handovers/by-code/{code}",
    response_model=HandoverDetailOut,
    summary="按交接单号查详情（样点及全部上报）",
)
def get_handover_by_code(
    code: str, conn: sqlite3.Connection = Depends(get_conn)
) -> dict:
    handover = repo.get_handover_by_code(conn, code)
    if handover is None:
        raise ApiError(404, f"交接单号 {code!r} 不存在")
    return detail_payload(conn, handover)


@router.get(
    "/handovers/{handover_id}",
    response_model=HandoverDetailOut,
    summary="按 id 查交接单详情（样点及全部上报）",
)
def get_handover(
    handover_id: int, conn: sqlite3.Connection = Depends(get_conn)
) -> dict:
    return detail_payload(conn, require_handover(conn, handover_id))


@router.post(
    "/handovers/{handover_id}/inspections",
    response_model=InspectionRegisteredOut,
    status_code=201,
    summary="2. 登记抽检上报（样点张号、上报时间、是否合格）",
)
def register_inspection_nested(
    handover_id: int,
    body: InspectionCreate,
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict:
    handover = require_handover(conn, handover_id)
    sample_point, report = repo.register_inspection(conn, handover, body)
    return registered_payload(conn, handover, sample_point, report)


@router.post(
    "/inspections",
    response_model=InspectionRegisteredOut,
    status_code=201,
    summary="2. 登记抽检上报（用 handover_id 或 handover_code 指定交接单）",
)
def register_inspection_top(
    body: InspectionRequest, conn: sqlite3.Connection = Depends(get_conn)
) -> dict:
    if body.handover_id is not None:
        handover = repo.get_handover(conn, body.handover_id)
        target = f"id={body.handover_id}"
    else:
        handover = repo.get_handover_by_code(conn, body.handover_code or "")
        target = f"code={body.handover_code}"
    if handover is None:
        raise ApiError(404, f"交接单 {target} 不存在，请先 POST /api/handovers")

    nested = InspectionCreate(
        sheet_no=body.sheet_no,
        reported_at=body.reported_at,
        qualified=body.qualified,
        note=body.note,
    )
    sample_point, report = repo.register_inspection(conn, handover, nested)
    return registered_payload(conn, handover, sample_point, report)


@router.get(
    "/handovers/{handover_id}/review",
    response_model=ReviewOut,
    summary="3. 复核交接：同一份记录同时返回“当时”和“最新”两份缺依据号段",
)
def review_handover(
    handover_id: int, conn: sqlite3.Connection = Depends(get_conn)
) -> dict:
    handover = require_handover(conn, handover_id)
    return build_review(conn, handover)


@router.get(
    "/handovers/{handover_id}/segments",
    summary="3b. 只取号段结果（view=both|at_handover|latest）",
)
def list_segments(
    handover_id: int,
    view: Literal["both", "at_handover", "latest"] = "both",
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict:
    handover = require_handover(conn, handover_id)
    review = build_review(conn, handover)

    def slim(result: dict) -> dict:
        return {
            "view": result["view"],
            "as_of": result["as_of"],
            "missing_segments": result["missing_segments"],
            "covered_segments": result["covered_segments"],
            "missing_sheet_count": result["missing_sheet_count"],
            "covered_sheet_count": result["covered_sheet_count"],
        }

    if view == "both":
        return {
            "handover_id": handover["id"],
            "code": handover["code"],
            "view": view,
            "at_handover": slim(review["at_handover"]),
            "latest": slim(review["latest"]),
        }
    return {
        "handover_id": handover["id"],
        "code": handover["code"],
        **slim(review[view]),
    }


@router.get(
    "/reviews",
    response_model=list[ReviewOut],
    summary="4. 按交接单分别列出全部交接单的两份复核结果",
)
def list_all_reviews(conn: sqlite3.Connection = Depends(get_conn)) -> list[dict]:
    return [build_review(conn, handover) for handover in repo.list_handovers(conn)]


# --------------------------------------------------------------------------- #
# 换料与来源追查
# --------------------------------------------------------------------------- #


def _lookup_handover_by_code(conn: sqlite3.Connection, code: str, label: str) -> dict:
    handover = repo.get_handover_by_code(conn, code)
    if handover is None:
        raise ApiError(404, f"{label} {code!r} 不存在，请先 POST /api/handovers 录入")
    return handover


@router.post(
    "/swaps",
    response_model=SwapOut,
    status_code=201,
    summary="5. 整段换料：常规单 + 待换号段 + 预期拆下来源 + 补印单",
)
def create_swap(body: SwapCreate, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    """装订返工换料。

    入账条件（全部满足才整段换料）：
    1. 待换号段整段、逐张当前在手的来源都等于提交的预期来源单；
    2. 补印件按最新抽检在待换号段内每张都有放行依据；
    3. 补印件从未换入过任何单；
    4. 补印件与常规单同版，且补印件号段覆盖待换号段（同版同号）。
    提交即按当时数据库内已变动后的记录判断（此前的补登或其他换料先入账即生效）。
    同一号段可多次换料；每次都会固化当次换出/换入来源，供按换料单号追查。
    校验与写入在同一事务内完成；任一条件不满足只退单，不改来源、不占补印件。
    """
    regular = _lookup_handover_by_code(conn, body.handover_code, "常规单")
    expected_source = _lookup_handover_by_code(conn, body.expected_source_code, "预期来源单")
    reprint = _lookup_handover_by_code(conn, body.reprint_code, "补印单")

    if regular["kind"] != "regular":
        raise ApiError(
            422, f"单号 {regular['code']!r} 不是常规单（kind={regular['kind']!r}），换料只能记在常规单上"
        )
    if not (regular["sheet_start"] <= body.segment_start <= body.segment_end <= regular["sheet_end"]):
        raise ApiError(
            422,
            f"待换号段 [{body.segment_start}–{body.segment_end}] 不在常规单号段 "
            f"[{regular['sheet_start']}–{regular['sheet_end']}] 内",
        )
    if reprint["kind"] != "reprint":
        raise ApiError(
            422, f"单号 {reprint['code']!r} 不是补印单（kind={reprint['kind']!r}），不能作为换入件"
        )
    if not (
        reprint["sheet_start"] <= body.segment_start
        and body.segment_end <= reprint["sheet_end"]
    ):
        raise ApiError(
            422,
            f"补印单 {reprint['code']!r} 的号段 [{reprint['sheet_start']}–{reprint['sheet_end']}] "
            f"未覆盖待换号段 [{body.segment_start}–{body.segment_end}]；补印件须同版同号",
        )
    if reprint["id"] in (regular["id"], expected_source["id"]):
        raise ApiError(422, "补印单不能与常规单或预期来源单是同一张单")

    swapped = repo.create_swap(conn, body, regular, expected_source, reprint)
    return swapped


@router.get(
    "/swaps/{code}",
    response_model=SwapOut,
    summary="6. 凭换料单号查当时换出（来源）与换入（补印件）",
)
def get_swap(code: str, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    swap = repo.get_swap_by_code(conn, code)
    if swap is None:
        raise ApiError(404, f"换料单号 {code!r} 不存在")
    return swap


@router.get(
    "/handovers/{handover_id}/swaps",
    response_model=list[SwapOut],
    summary="按交接单列出已入账换料单（按入账先后）",
)
def list_handover_swaps(
    handover_id: int, conn: sqlite3.Connection = Depends(get_conn)
) -> list[dict]:
    handover = require_handover(conn, handover_id)
    return repo.list_swaps_for_handover(conn, handover["id"])


@router.get(
    "/handovers/by-code/{code}/swaps",
    response_model=list[SwapOut],
    summary="按交接单号列出已入账换料单（按入账先后）",
)
def list_handover_swaps_by_code(
    code: str, conn: sqlite3.Connection = Depends(get_conn)
) -> list[dict]:
    handover = repo.get_handover_by_code(conn, code)
    if handover is None:
        raise ApiError(404, f"交接单号 {code!r} 不存在")
    return repo.list_swaps_for_handover(conn, handover["id"])


@router.get(
    "/handovers/{handover_id}/sources",
    response_model=SourcesOut,
    summary="7. 整单各号段现用来源（连续同源合并列出）",
)
def list_sources(handover_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    handover = require_handover(conn, handover_id)
    return _sources_payload(conn, handover)


@router.get(
    "/handovers/by-code/{code}/sources",
    response_model=SourcesOut,
    summary="7. 按交接单号查整单各号段现用来源（连续同源合并列出）",
)
def list_sources_by_code(code: str, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    handover = repo.get_handover_by_code(conn, code)
    if handover is None:
        raise ApiError(404, f"交接单号 {code!r} 不存在")
    return _sources_payload(conn, handover)


def _sources_payload(conn: sqlite3.Connection, handover: dict) -> dict:
    brief = repo.get_brief(conn, handover["id"])
    assert brief is not None
    swap_count = conn.execute(
        "SELECT COUNT(*) FROM swaps WHERE handover_id = ?", (handover["id"],)
    ).fetchone()[0]
    return {
        "handover": brief,
        "runs": repo.source_runs(conn, handover),
        "swap_count": swap_count,
    }
