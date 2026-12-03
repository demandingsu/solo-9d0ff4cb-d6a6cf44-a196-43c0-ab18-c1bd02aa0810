"""API 端到端测试（FastAPI TestClient + 临时 SQLite），覆盖完整业务链路与约束。"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(db_path=tmp_path / "trace-test.db", seed=False)
    with TestClient(app) as c:
        yield c


def create_handover(client: TestClient, code: str = "T-1") -> int:
    resp = client.post(
        "/api/handovers",
        json={
            "code": code,
            "edition": "EDITION-T",
            "sheet_start": 100,
            "sheet_end": 200,
            "delivered_at": "2026-12-01T18:00:00+08:00",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def inspect(client: TestClient, hid: int, sheet: int, when: str, ok: bool, note: str | None = None):
    payload = {"sheet_no": sheet, "reported_at": when, "qualified": ok}
    if note:
        payload["note"] = note
    return client.post(f"/api/handovers/{hid}/inspections", json=payload)


def missing(view: dict) -> list[tuple[int, int]]:
    return [(s["start"], s["end"]) for s in view["missing_segments"]]


def covered(view: dict) -> list[tuple[int, int]]:
    return [(s["start"], s["end"]) for s in view["covered_segments"]]


def test_docs_and_health(client: TestClient) -> None:
    assert client.get("/healthz").json()["status"] == "ok"
    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "swagger" in docs.text.lower()
    assert client.get("/api/rule").status_code == 200


def test_full_traceability_scenario_with_backfill_and_reverdict(client: TestClient) -> None:
    hid = create_handover(client, code=f"T-FULL-{time.time_ns()}")

    # 初始抽检（6 个样点）
    assert inspect(client, hid, 110, "2026-12-01T09:00:00+08:00", True).status_code == 201
    assert inspect(client, hid, 120, "2026-12-01T10:00:00+08:00", True).status_code == 201
    assert inspect(client, hid, 140, "2026-12-01T11:00:00+08:00", False).status_code == 201
    assert inspect(client, hid, 160, "2026-12-01T12:00:00+08:00", True).status_code == 201
    assert inspect(client, hid, 180, "2026-12-01T13:00:00+08:00", True).status_code == 201
    assert inspect(client, hid, 190, "2026-12-02T09:00:00+08:00", True).status_code == 201

    review = client.get(f"/api/handovers/{hid}/review").json()
    at = review["at_handover"]
    latest = review["latest"]

    # 交接当时：190 的唯一上报在实交之后 -> 无结论；覆盖仅 [110,120]、[160,180]
    assert covered(at) == [(110, 120), (160, 180)]
    assert missing(at) == [(100, 109), (121, 159), (181, 200)]
    verdict_190 = next(v for v in at["verdicts"] if v["sheet_no"] == 190)
    assert verdict_190["verdict"] is None
    assert at["missing_sheet_count"] == 10 + 39 + 20

    # 最新视角：180/190 均合格 -> [160,190]（与 [160,180] 合并）
    assert covered(latest) == [(110, 120), (160, 190)]
    assert missing(latest) == [(100, 109), (121, 159), (191, 200)]

    # 同一份记录：一次 review 响应内两个视角；详情中上报总数为 6
    detail = client.get(f"/api/handovers/{hid}").json()
    assert detail["report_count"] == 6
    assert review["storage_note"]

    # 约束：同一样点同一上报时间重复 -> 409
    dup = inspect(client, hid, 110, "2026-12-01T09:00:00+08:00", False)
    assert dup.status_code == 409
    assert "唯一" in dup.json()["detail"]

    # 约束：张号超出号段 -> 422
    out_of_range = inspect(client, hid, 999, "2026-12-01T09:00:00+08:00", True)
    assert out_of_range.status_code == 422

    # 补登 190 一条早已上报（早于实交）的不合格记录 -> 改变“当时”结论
    backfill = inspect(client, hid, 190, "2026-11-30T08:00:00+08:00", False, "补登")
    assert backfill.status_code == 201

    # 用新的上报时间把 140 改判为合格 -> 改变“最新”结论
    reverdict = inspect(client, hid, 140, "2026-12-03T10:00:00+08:00", True, "复检改判")
    assert reverdict.status_code == 201

    review2 = client.get(f"/api/handovers/{hid}/review").json()
    at2, latest2 = review2["at_handover"], review2["latest"]

    # 当时视角：190 取补登的不合格 -> (180,190) 断开，尾段恢复 [181,200]；
    # 140 的改判上报在实交之后，不影响当时视角（140 仍不合格，[121,159] 保留）
    assert missing(at2) == [(100, 109), (121, 159), (181, 200)]
    v190_at = next(v for v in at2["verdicts"] if v["sheet_no"] == 190)
    assert v190_at["verdict"] is False
    assert v190_at["basis_reported_at"] == "2026-11-30T00:00:00.000000Z"
    v140_at = next(v for v in at2["verdicts"] if v["sheet_no"] == 140)
    assert v140_at["verdict"] is False

    # 最新视角：140 改判合格后，110-120-140-160-180-190 全部相邻成链，覆盖 [110,190]
    assert covered(latest2) == [(110, 190)]
    assert missing(latest2) == [(100, 109), (191, 200)]
    v140_latest = next(v for v in latest2["verdicts"] if v["sheet_no"] == 140)
    assert v140_latest["verdict"] is True
    assert v140_latest["basis_reported_at"] == "2026-12-03T02:00:00.000000Z"

    # 号段专用端点与全量复核列表
    seg = client.get(f"/api/handovers/{hid}/segments?view=latest").json()
    assert [(s["start"], s["end"]) for s in seg["missing_segments"]] == [(100, 109), (191, 200)]
    seg_both = client.get(f"/api/handovers/{hid}/segments?view=both").json()
    assert set(seg_both) == {"handover_id", "code", "view", "at_handover", "latest"}
    reviews = client.get("/api/reviews").json()
    assert any(r["handover"]["id"] == hid for r in reviews)


def test_handover_code_uniqueness_and_top_level_inspection(client: TestClient) -> None:
    resp = client.post(
        "/api/handovers",
        json={
            "code": "DUP-1",
            "edition": "E",
            "sheet_start": 1,
            "sheet_end": 10,
            "delivered_at": "2026-12-01T10:00:00Z",
        },
    )
    assert resp.status_code == 201
    dup = client.post(
        "/api/handovers",
        json={
            "code": "DUP-1",
            "edition": "E",
            "sheet_start": 1,
            "sheet_end": 10,
            "delivered_at": "2026-12-01T10:00:00Z",
        },
    )
    assert dup.status_code == 409

    # 顶层登记接口按 code 定位
    reg = client.post(
        "/api/inspections",
        json={
            "handover_code": "DUP-1",
            "sheet_no": 5,
            "reported_at": "2026-12-01T09:00:00Z",
            "qualified": True,
        },
    )
    assert reg.status_code == 201, reg.text

    # 既不给 id 也不给 code -> 422
    bad = client.post(
        "/api/inspections",
        json={"sheet_no": 5, "reported_at": "2026-12-01T09:00:00Z", "qualified": True},
    )
    assert bad.status_code == 422

    # 不存在的交接单 -> 404
    assert client.get("/api/handovers/9999/review").status_code == 404
    assert client.get("/api/handovers/by-code/NOPE").status_code == 404

    # 号段起>止 -> 422
    bad_range = client.post(
        "/api/handovers",
        json={
            "code": "BAD-RANGE",
            "edition": "E",
            "sheet_start": 20,
            "sheet_end": 10,
            "delivered_at": "2026-12-01T10:00:00Z",
        },
    )
    assert bad_range.status_code == 422


def test_persistence_across_app_instances(tmp_path) -> None:
    db_path = tmp_path / "persist.db"
    app1 = create_app(db_path=db_path, seed=False)
    with TestClient(app1) as c1:
        r = c1.post(
            "/api/handovers",
            json={
                "code": "PERSIST-1",
                "edition": "E",
                "sheet_start": 1,
                "sheet_end": 50,
                "delivered_at": "2026-12-01T10:00:00Z",
            },
        )
        hid = r.json()["id"]
        c1.post(
            f"/api/handovers/{hid}/inspections",
            json={"sheet_no": 10, "reported_at": "2026-12-01T09:00:00Z", "qualified": True},
        )

    # 用同一数据库文件新建应用（模拟容器重启），数据仍在且可计算
    app2 = create_app(db_path=db_path, seed=False)
    with TestClient(app2) as c2:
        review = c2.get(f"/api/handovers/{hid}/review").json()
        assert review["handover"]["code"] == "PERSIST-1"
        assert review["latest"]["sample_count"] == 1
        assert review["latest"]["missing_segments"] == [{"start": 1, "end": 50, "length": 50}]
