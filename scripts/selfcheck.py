#!/usr/bin/env python3
"""针对运行中的服务做端到端关键自测（仅用标准库）。

用法：
    BASE_URL=http://127.0.0.1:8000 python scripts/selfcheck.py

会创建一个带时间戳的独立交接单，完整演练：
录入号段 -> 6 个样点登记 -> 双视角号段断言 -> 重复上报时间 409 ->
越界张号 422 -> 补登旧记录改变“当时”结论 -> 新上报时间改判改变“最新”结论；
随后用独立常规单/补印单演练整段换料、来源合并查询、凭换料单号查历史、
退单与二次换料。
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

BASE_URL = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
FAILURES: list[str] = []
CHECKS = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" -- {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(f"{name}: {detail}")


def request(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    expected_status: int | None = None,
) -> tuple[int, Any]:
    url = f"{BASE_URL}{path}"
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        status = exc.code
    try:
        payload = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        payload = raw
    if expected_status is not None:
        check(f"{method} {path} -> {expected_status}", status == expected_status, f"实际 {status}: {payload}")
    return status, payload


def pairs(segments: list[dict]) -> list[tuple[int, int]]:
    return [(s["start"], s["end"]) for s in segments]


def main() -> int:
    print(f"== 印张质检追查接口自测，目标 {BASE_URL} ==")

    status, health = request("GET", "/healthz")
    check("健康检查 200", status == 200 and health.get("status") == "ok", str(health))

    status, docs_html = request("GET", "/docs")
    check("/docs Swagger 页面可访问", status == 200 and isinstance(docs_html, str) and "swagger" in docs_html.lower())

    code = f"SELFCHECK-{int(time.time())}"
    status, handover = request(
        "POST",
        "/api/handovers",
        {
            "code": code,
            "edition": "SELFCHECK-EDITION",
            "sheet_start": 100,
            "sheet_end": 200,
            "delivered_at": "2026-12-01T18:00:00+08:00",
        },
        expected_status=201,
    )
    hid = handover["id"]
    print(f"   交接单 {code} id={hid}")

    def inspect(sheet: int, when: str, ok: bool, expected: int = 201, note: str | None = None):
        body = {"sheet_no": sheet, "reported_at": when, "qualified": ok}
        if note:
            body["note"] = note
        return request("POST", f"/api/handovers/{hid}/inspections", body, expected_status=expected)

    inspect(110, "2026-12-01T09:00:00+08:00", True)
    inspect(120, "2026-12-01T10:00:00+08:00", True)
    inspect(140, "2026-12-01T11:00:00+08:00", False)
    inspect(160, "2026-12-01T12:00:00+08:00", True)
    inspect(180, "2026-12-01T13:00:00+08:00", True)
    inspect(190, "2026-12-02T09:00:00+08:00", True)

    _, review = request("GET", f"/api/handovers/{hid}/review")
    at, latest = review["at_handover"], review["latest"]

    check("当时-有依据段 [110,120],[160,180]", pairs(at["covered_segments"]) == [(110, 120), (160, 180)],
          str(pairs(at["covered_segments"])))
    check("当时-缺依据段 [100,109],[121,159],[181,200]",
          pairs(at["missing_segments"]) == [(100, 109), (121, 159), (181, 200)],
          str(pairs(at["missing_segments"])))
    v190_at = next(v for v in at["verdicts"] if v["sheet_no"] == 190)
    check("当时-190 因上报晚于实交而无结论", v190_at["verdict"] is None, str(v190_at))

    check("最新-有依据段 [110,120],[160,190]", pairs(latest["covered_segments"]) == [(110, 120), (160, 190)],
          str(pairs(latest["covered_segments"])))
    check("最新-缺依据段 [100,109],[121,159],[191,200]",
          pairs(latest["missing_segments"]) == [(100, 109), (121, 159), (191, 200)],
          str(pairs(latest["missing_segments"])))

    # 唯一约束
    inspect(110, "2026-12-01T09:00:00+08:00", False, expected=409)
    # 越界
    inspect(999, "2026-12-01T09:00:00+08:00", True, expected=422)

    # 补登早已上报的记录（190 在实交前有一条不合格旧记录）
    inspect(190, "2026-11-30T08:00:00+08:00", False, note="补登旧记录")
    # 用新的上报时间改判 140
    inspect(140, "2026-12-03T10:00:00+08:00", True, note="新时间改判")

    _, review2 = request("GET", f"/api/handovers/{hid}/review")
    at2, latest2 = review2["at_handover"], review2["latest"]

    check("补登后-当时缺依据段恢复尾段 [181,200]",
          pairs(at2["missing_segments"]) == [(100, 109), (121, 159), (181, 200)],
          str(pairs(at2["missing_segments"])))
    v190_at2 = next(v for v in at2["verdicts"] if v["sheet_no"] == 190)
    check("补登后-当时 190 取补登的不合格结论", v190_at2["verdict"] is False
          and v190_at2["basis_reported_at"] == "2026-11-30T00:00:00.000000Z",
          str(v190_at2))
    v140_at2 = next(v for v in at2["verdicts"] if v["sheet_no"] == 140)
    check("改判上报晚于实交-当时 140 仍为不合格", v140_at2["verdict"] is False, str(v140_at2))

    check("改判后-最新覆盖链 [110,190]", pairs(latest2["covered_segments"]) == [(110, 190)],
          str(pairs(latest2["covered_segments"])))
    check("改判后-最新缺依据段 [100,109],[191,200]",
          pairs(latest2["missing_segments"]) == [(100, 109), (191, 200)],
          str(pairs(latest2["missing_segments"])))
    v140_latest = next(v for v in latest2["verdicts"] if v["sheet_no"] == 140)
    check("改判后-最新 140 取新上报时间的合格结论",
          v140_latest["verdict"] is True and v140_latest["basis_reported_at"] == "2026-12-03T02:00:00.000000Z",
          str(v140_latest))

    # 同一份记录核对：详情里 6 个样点、8 条上报
    _, detail = request("GET", f"/api/handovers/{hid}")
    check("入库记录单位：6 个样点", detail["sample_count"] == 6, str(detail.get("sample_count")))
    check("入库记录单位：8 条上报", detail["report_count"] == 8, str(detail.get("report_count")))
    check("两个视角来自同一份记录（storage_note）", "同一份" in review2["storage_note"])

    _, seg = request("GET", f"/api/handovers/{hid}/segments?view=both")
    check("segments?view=both 含两个视角", set(seg.keys()) >= {"at_handover", "latest"}, str(seg.keys()))

    _, all_reviews = request("GET", "/api/reviews")
    check("/api/reviews 按交接单列出结果", isinstance(all_reviews, list) and any(r["handover"]["id"] == hid for r in all_reviews))

    # ------------------------------------------------------------------ #
    # 换料：常规单 + 补印单 + 二次换料
    # ------------------------------------------------------------------ #
    rework_code = f"SELFCHECK-RW-{int(time.time())}"
    reprint_code = f"{rework_code}-BU"
    reprint2_code = f"{rework_code}-BU2"
    request("POST", "/api/handovers", {
        "code": rework_code, "edition": "SELFCHECK-EDITION",
        "sheet_start": 300, "sheet_end": 420,
        "delivered_at": "2026-12-01T18:00:00+08:00",
    }, expected_status=201)
    for code in (reprint_code, reprint2_code):
        request("POST", "/api/handovers", {
            "code": code, "edition": "SELFCHECK-EDITION", "kind": "reprint",
            "sheet_start": 340, "sheet_end": 360,
            "delivered_at": "2026-12-01T18:00:00+08:00",
        }, expected_status=201)
        for sheet in (340, 345, 350, 355, 360):
            request("POST", "/api/inspections", {
                "handover_code": code, "sheet_no": sheet,
                "reported_at": "2026-12-02T09:00:00+08:00", "qualified": True,
            }, expected_status=201)

    def do_swap(swap_code: str, expected: str, reprint: str, expected_status: int):
        return request("POST", "/api/swaps", {
            "code": swap_code, "handover_code": rework_code,
            "segment_start": 340, "segment_end": 360,
            "expected_source_code": expected, "reprint_code": reprint,
        }, expected_status=expected_status)

    status, swap1 = do_swap(f"{rework_code}-HL1", rework_code, reprint_code, 201)
    check("整段换料入账 201", status == 201 and swap1["segment"]["length"] == 21, str(swap1)[:200])
    check("换料单固化换出=常规单、换入=补印单",
          swap1["items"][0]["source_before"]["code"] == rework_code
          and swap1["items"][0]["source_after"]["code"] == reprint_code,
          str(swap1["items"][0]))

    # 退单（仍在用旧来源声称整段）不改来源、不占补印件
    status, rejected = do_swap(f"{rework_code}-HL-BAD", rework_code, reprint_code, 409)
    check("整段来源不符 -> 退单 409（按变动后记录判断）",
          status == 409 and "并非整段来自预期来源" in rejected["detail"], str(rejected)[:200])

    # 二次换料：当前来源（第一张补印件）换成第二张补印件
    status, swap2 = do_swap(f"{rework_code}-HL2", reprint_code, reprint2_code, 201)
    check("同一号段二次换料 201", status == 201
          and swap2["items"][0]["source_before"]["code"] == reprint_code
          and swap2["items"][0]["source_after"]["code"] == reprint2_code,
          str(swap2["items"][0]))

    _, sources = request("GET", f"/api/handovers/by-code/{rework_code}/sources")
    check("来源合并：[300,339] 常规 / [340,360] 第二张补印 / [361,420] 常规",
          [(r["start"], r["end"], r["source"]["code"]) for r in sources["runs"]]
          == [(300, 339, rework_code), (340, 360, reprint2_code), (361, 420, rework_code)],
          str([(r["start"], r["end"], r["source"]["code"]) for r in sources["runs"]]))

    _, history1 = request("GET", f"/api/swaps/{rework_code}-HL1")
    _, history2 = request("GET", f"/api/swaps/{rework_code}-HL2")
    check("凭换料单号查当次换出/换入（第一次）",
          history1["items"][0]["source_before"]["code"] == rework_code
          and history1["items"][0]["source_after"]["code"] == reprint_code, str(history1["items"][0]))
    check("凭换料单号查当次换出/换入（第二次）",
          history2["items"][0]["source_before"]["code"] == reprint_code
          and history2["items"][0]["source_after"]["code"] == reprint2_code, str(history2["items"][0]))
    check("退单未写入换料历史",
          len(request("GET", f"/api/handovers/by-code/{rework_code}/swaps")[1]) == 2,
          str(request("GET", f"/api/handovers/by-code/{rework_code}/swaps")[1])[:200])

    print(f"\n== 自测完成：{CHECKS - len(FAILURES)}/{CHECKS} 项通过 ==")
    if FAILURES:
        print("失败项：")
        for item in FAILURES:
            print(f"  - {item}")
        return 1
    print("全部关键断言通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
