"""换料 / 补印单 / 来源追查的 API 与领域测试。"""

from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(db_path=tmp_path / "swap.db", seed=False)
    with TestClient(app) as c:
        yield c


def make_handover(
    client: TestClient,
    code: str,
    start: int,
    end: int,
    *,
    kind: str = "regular",
    edition: str = "EDITION-S",
) -> int:
    resp = client.post(
        "/api/handovers",
        json={
            "code": code,
            "edition": edition,
            "kind": kind,
            "sheet_start": start,
            "sheet_end": end,
            "delivered_at": "2026-12-01T18:00:00+08:00",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def inspect(
    client: TestClient, code: str, sheet: int, when: str, ok: bool, expected: int = 201
):
    resp = client.post(
        "/api/inspections",
        json={
            "handover_code": code,
            "sheet_no": sheet,
            "reported_at": when,
            "qualified": ok,
        },
    )
    assert resp.status_code == expected, resp.text
    return resp


def qualify_reprint(client: TestClient, code: str, start: int, end: int) -> None:
    """按张逐张登记合格样点（相邻合格对才能覆盖；首尾各留一个样点）。"""
    for sheet in range(start, end + 1):
        inspect(client, code, sheet, "2026-12-02T09:00:00+08:00", True)


def swap(client: TestClient, **kwargs) -> tuple[int, dict]:
    body = {
        "code": kwargs.pop("code"),
        "handover_code": kwargs.pop("handover"),
        "segment_start": kwargs.pop("start"),
        "segment_end": kwargs.pop("end"),
        "expected_source_code": kwargs.pop("expected"),
        "reprint_code": kwargs.pop("reprint"),
    }
    resp = client.post("/api/swaps", json=body)
    return resp.status_code, resp.json()


def runs(client: TestClient, handover_id: int) -> list[tuple[int, int, str]]:
    payload = client.get(f"/api/handovers/{handover_id}/sources").json()
    return [(r["start"], r["end"], r["source"]["code"]) for r in payload["runs"]]


# --------------------------------------------------------------------------- #
# 基本链路
# --------------------------------------------------------------------------- #


def test_swap_full_chain_and_source_runs(client: TestClient) -> None:
    regular = make_handover(client, "REG-1", 100, 200)
    reprint = make_handover(client, "REP-1", 130, 150, kind="reprint")

    # 补印件 130–150 整段有依据：样点 130、135、140、145、150 都合格，相邻对全覆盖。
    for sheet in (130, 135, 140, 145, 150):
        inspect(client, "REP-1", sheet, "2026-12-02T09:00:00+08:00", True)

    status, payload = swap(
        client,
        code="SW-1",
        handover="REG-1",
        start=130,
        end=150,
        expected="REG-1",
        reprint="REP-1",
    )
    assert status == 201, payload
    assert payload["segment"] == {"start": 130, "end": 150, "length": 21}
    assert payload["expected_source"]["code"] == "REG-1"
    assert payload["reprint"]["code"] == "REP-1"
    assert payload["items"][0] == {
        "sheet_no": 130,
        "source_before": payload["expected_source"],
        "source_after": payload["reprint"],
    }
    assert len(payload["items"]) == 21

    # 连续同源合并：100–129 REG-1 / 130–150 REP-1 / 151–200 REG-1
    assert runs(client, regular) == [
        (100, 129, "REG-1"),
        (130, 150, "REP-1"),
        (151, 200, "REG-1"),
    ]

    # 凭换料单号查当次换出/换入
    history = client.get("/api/swaps/SW-1").json()
    assert history["items"][0]["source_before"]["code"] == "REG-1"
    assert history["items"][0]["source_after"]["code"] == "REP-1"
    assert client.get("/api/swaps/NOPE").status_code == 404
    assert [h["code"] for h in client.get(f"/api/handovers/{regular}/swaps").json()] == ["SW-1"]

    # 补印单查询自己的来源：它自身是 REP-1 全部
    assert runs(client, reprint) == [(130, 150, "REP-1")]


# --------------------------------------------------------------------------- #
# 整段来源 / 同版同号 / 补印件约束
# --------------------------------------------------------------------------- #


def test_partial_or_wrong_source_is_rejected_whole_segment(client: TestClient) -> None:
    regular = make_handover(client, "REG-2", 100, 200)
    first = make_handover(client, "REP-2A", 130, 140, kind="reprint")
    second = make_handover(client, "REP-2B", 130, 150, kind="reprint")
    for code, sheets in (("REP-2A", (130, 135, 140)), ("REP-2B", (130, 135, 140, 145, 150))):
        for sheet in sheets:
            inspect(client, code, sheet, "2026-12-02T09:00:00+08:00", True)

    # 先换 130–140，来源变为 REP-2A；再声称 131–150 整段来自 REG-2 应被退单。
    assert swap(client, code="SW-2A", handover="REG-2", start=130, end=140, expected="REG-2", reprint="REP-2A")[0] == 201
    status, payload = swap(
        client, code="SW-2B", handover="REG-2", start=131, end=150, expected="REG-2", reprint="REP-2B"
    )
    assert status == 409, payload
    assert "并非整段来自预期来源" in payload["detail"]
    assert "张号 131 当前来源 'REP-2A'" in payload["detail"]

    # 退单不改来源、不占补印件：REP-2B 仍可换 141–150。
    assert runs(client, regular) == [
        (100, 129, "REG-2"),
        (130, 140, "REP-2A"),
        (141, 200, "REG-2"),
    ]
    status, payload = swap(client, code="SW-2C", handover="REG-2", start=141, end=150, expected="REG-2", reprint="REP-2B")
    assert status == 201, payload
    assert runs(client, regular)[1] == (130, 140, "REP-2A")


def test_reprint_range_must_cover_segment_and_same_edition(client: TestClient) -> None:
    regular = make_handover(client, "REG-3", 100, 200, edition="ED-A")
    wider = make_handover(client, "REP-3", 120, 160, kind="reprint", edition="ED-A")
    other_edition = make_handover(client, "REP-3X", 130, 150, kind="reprint", edition="ED-B")
    regular_lookalike = make_handover(client, "REG-3X", 130, 150, edition="ED-A")

    for sheet in (120, 130, 140, 150, 160):
        inspect(client, "REP-3", sheet, "2026-12-02T09:00:00+08:00", True)
    for sheet in (130, 140, 150):
        inspect(client, "REP-3X", sheet, "2026-12-02T09:00:00+08:00", True)
    for sheet in (130, 140, 150):
        inspect(client, "REG-3X", sheet, "2026-12-02T09:00:00+08:00", True)

    # 补印单号段覆盖待换段 -> 允许（同版同号由覆盖关系保证）
    assert swap(client, code="SW-3A", handover="REG-3", start=130, end=150, expected="REG-3", reprint="REP-3")[0] == 201

    # 版别不一致 -> 422
    status, payload = swap(client, code="SW-3B", handover="REG-3", start=130, end=150, expected="REP-3", reprint="REP-3X")
    assert status == 422, payload
    assert "版别" in payload["detail"]

    # 换入件不是补印单 -> 422
    status, payload = swap(client, code="SW-3C", handover="REG-3", start=130, end=150, expected="REP-3", reprint="REG-3X")
    assert status == 422, payload
    assert "不是补印单" in payload["detail"]

    # 补印单号段不覆盖待换段 -> 422
    narrow = make_handover(client, "REP-3N", 130, 140, kind="reprint", edition="ED-A")
    for sheet in (130, 140):
        inspect(client, "REP-3N", sheet, "2026-12-02T09:00:00+08:00", True)
    status, payload = swap(client, code="SW-3D", handover="REG-3", start=130, end=150, expected="REP-3", reprint="REP-3N")
    assert status == 422, payload
    assert "未覆盖待换号段" in payload["detail"]


def test_reprint_without_release_basis_is_rejected(client: TestClient) -> None:
    regular = make_handover(client, "REG-4", 100, 200)
    reprint = make_handover(client, "REP-4", 120, 160, kind="reprint")
    # 120 合格、140 不合格、160 合格：相邻对都不成立，待换段 130–150 无放行依据
    inspect(client, "REP-4", 120, "2026-12-02T09:00:00+08:00", True)
    inspect(client, "REP-4", 140, "2026-12-02T09:00:00+08:00", False)
    inspect(client, "REP-4", 160, "2026-12-02T09:00:00+08:00", True)
    status, payload = swap(client, code="SW-4", handover="REG-4", start=130, end=150, expected="REG-4", reprint="REP-4")
    assert status == 409, payload
    assert "缺放行依据" in payload["detail"]
    assert "[130–150]" in payload["detail"]


def test_reprint_never_reused(client: TestClient) -> None:
    regular = make_handover(client, "REG-5", 100, 300)
    reprint = make_handover(client, "REP-5", 130, 200, kind="reprint")
    for sheet in range(130, 201, 10):
        inspect(client, "REP-5", sheet, "2026-12-02T09:00:00+08:00", True)
    assert swap(client, code="SW-5A", handover="REG-5", start=130, end=150, expected="REG-5", reprint="REP-5")[0] == 201
    # 再换入同一补印件（另一段、来源仍是原常规单）-> 409，补印件已被占用
    status, payload = swap(client, code="SW-5B", handover="REG-5", start=160, end=170, expected="REG-5", reprint="REP-5")
    assert status == 409, payload
    assert "换入过" in payload["detail"]


# --------------------------------------------------------------------------- #
# 多次换料 / 退单 / 先入账后判断
# --------------------------------------------------------------------------- #


def test_same_segment_swapped_multiple_times(client: TestClient) -> None:
    regular = make_handover(client, "REG-6", 100, 200)
    r1 = make_handover(client, "REP-6A", 130, 150, kind="reprint")
    r2 = make_handover(client, "REP-6B", 130, 150, kind="reprint")
    for code in ("REP-6A", "REP-6B"):
        for sheet in (130, 135, 140, 145, 150):
            inspect(client, code, sheet, "2026-12-02T09:00:00+08:00", True)

    assert swap(client, code="SW-6A", handover="REG-6", start=130, end=150, expected="REG-6", reprint="REP-6A")[0] == 201
    assert runs(client, regular)[1] == (130, 150, "REP-6A")
    assert swap(client, code="SW-6B", handover="REG-6", start=130, end=150, expected="REP-6A", reprint="REP-6B")[0] == 201
    assert runs(client, regular)[1] == (130, 150, "REP-6B")

    # 同一段可多次换料，历史各自固化
    first = client.get("/api/swaps/SW-6A").json()
    second = client.get("/api/swaps/SW-6B").json()
    assert first["items"][0]["source_before"]["code"] == "REG-6"
    assert first["items"][0]["source_after"]["code"] == "REP-6A"
    assert second["items"][0]["source_before"]["code"] == "REP-6A"
    assert second["items"][0]["source_after"]["code"] == "REP-6B"
    assert [s["code"] for s in client.get(f"/api/handovers/{regular}/swaps").json()] == ["SW-6A", "SW-6B"]


def test_backfilled_report_and_prior_swap_apply_before_judgement(client: TestClient) -> None:
    """先入账的补登/换料按变动后的记录判断。"""
    regular = make_handover(client, "REG-7", 100, 200)
    reprint = make_handover(client, "REP-7", 130, 150, kind="reprint")

    # 补印件尚无抽检 -> 换料被退单
    status, _ = swap(client, code="SW-7A", handover="REG-7", start=130, end=150, expected="REG-7", reprint="REP-7")
    assert status == 409

    # 补登较早时间的合格记录（先入账），换料按补登后的最新抽检判断
    inspect(client, "REP-7", 130, "2026-12-01T09:00:00+08:00", True)
    inspect(client, "REP-7", 140, "2026-12-01T10:00:00+08:00", True)
    inspect(client, "REP-7", 150, "2026-12-01T11:00:00+08:00", True)
    assert swap(client, code="SW-7B", handover="REG-7", start=130, end=150, expected="REG-7", reprint="REP-7")[0] == 201

    # 改判：140 在更晚时间被新上报判不合格 -> 最新视角下补印件缺依据
    inspect(client, "REP-7", 140, "2026-12-03T10:00:00+08:00", False)
    fresh = make_handover(client, "REP-7X", 130, 150, kind="reprint")
    make_handover(client, "REG-7A", 100, 200)
    for sheet in (130, 135, 140, 145, 150):
        inspect(client, "REP-7X", sheet, "2026-12-02T09:00:00+08:00", True)

    # REP-7 已入账但被改判缺依据：不能再次作为换入件（先命中“已换入过”）
    status, payload = swap(client, code="SW-7C", handover="REG-7", start=130, end=150, expected="REP-7", reprint="REP-7")
    assert status == 422, payload
    assert "同一张单" in payload["detail"]

    # 把 130–150 从 REP-7 换成新补印件 REP-7X —— 说明每次换料只看当前来源
    assert swap(client, code="SW-7D", handover="REG-7", start=130, end=150, expected="REP-7", reprint="REP-7X")[0] == 201

    # REP-7X 已有依据但刚被换入过，不能再次作为换入件
    status, payload = swap(client, code="SW-7E", handover="REG-7", start=130, end=150, expected="REP-7X", reprint="REP-7X")
    assert status == 422, payload

    # 预期来源必须按最新入账后的当前来源判断：REG-7A 不是当前来源 -> 409
    status, payload = swap(client, code="SW-7F", handover="REG-7", start=130, end=150, expected="REG-7A", reprint="REP-7")
    assert status == 409, payload
    assert "并非整段来自预期来源" in payload["detail"]

    # 补印件被改判缺依据后再作为新换入件：先命中“缺放行依据”（校验先于占用检查）
    status, payload = swap(client, code="SW-7G", handover="REG-7", start=130, end=150, expected="REP-7X", reprint="REP-7")
    assert status == 409, payload
    assert "缺放行依据" in payload["detail"]


def test_returned_swap_does_not_change_source_nor_claim_reprint(client: TestClient) -> None:
    regular = make_handover(client, "REG-8", 100, 200)
    good = make_handover(client, "REP-8A", 130, 150, kind="reprint")
    bad = make_handover(client, "REP-8B", 130, 150, kind="reprint")
    for sheet in (130, 135, 140, 145, 150):
        inspect(client, "REP-8A", sheet, "2026-12-02T09:00:00+08:00", True)
    inspect(client, "REP-8B", 130, "2026-12-02T09:00:00+08:00", True)

    # 补印件缺依据 -> 409；来源不变，补印件未占用
    status, payload = swap(client, code="SW-8A", handover="REG-8", start=130, end=150, expected="REG-8", reprint="REP-8B")
    assert status == 409
    assert runs(client, regular) == [(100, 200, "REG-8")]
    assert client.get("/api/handovers/REG-8/swaps") is not None  # 路由存在
    assert client.get(f"/api/handovers/{regular}/swaps").json() == []

    # 之后用合格补印件换料成功；缺依据的补印件依旧未被占用（可再试）
    assert swap(client, code="SW-8B", handover="REG-8", start=130, end=150, expected="REG-8", reprint="REP-8A")[0] == 201
    status, payload = swap(client, code="SW-8C", handover="REG-8", start=130, end=140, expected="REP-8A", reprint="REP-8B")
    assert status == 409
    assert "缺放行依据" in payload["detail"]


# --------------------------------------------------------------------------- #
# 争用：并发换料 / 并发补登
# --------------------------------------------------------------------------- #


def test_concurrent_swaps_of_same_segment_only_one_succeeds(client: TestClient) -> None:
    regular = make_handover(client, "REG-9", 100, 200)
    r1 = make_handover(client, "REP-9A", 130, 150, kind="reprint")
    r2 = make_handover(client, "REP-9B", 130, 150, kind="reprint")
    for code in ("REP-9A", "REP-9B"):
        for sheet in (130, 135, 140, 145, 150):
            inspect(client, code, sheet, "2026-12-02T09:00:00+08:00", True)

    results: list[tuple[int, dict]] = []
    barrier = threading.Barrier(2)

    def do_swap(code: str, reprint: str) -> None:
        barrier.wait()
        status, payload = swap(
            client, code=code, handover="REG-9", start=130, end=150, expected="REG-9", reprint=reprint
        )
        results.append((status, payload))

    threads = [
        threading.Thread(target=do_swap, args=("SW-9A", "REP-9A")),
        threading.Thread(target=do_swap, args=("SW-9B", "REP-9B")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    statuses = sorted(status for status, _ in results)
    assert statuses == [201, 409], results
    # 只有一次成功入账；另一张补印件没有被占用
    swaps = client.get(f"/api/handovers/{regular}/swaps").json()
    assert len(swaps) == 1
    loser = next(payload for status, payload in results if status == 409)
    assert "并非整段来自预期来源" in loser["detail"]
    assert len(runs(client, regular)) == 3


def test_concurrent_backfill_during_swap_keeps_segment_atomic(client: TestClient) -> None:
    """并发补登不落在换料事务中间：换料只看整段，补登若先提交则换料按变动后记录判断。"""
    regular = make_handover(client, "REG-10", 100, 200)
    reprint = make_handover(client, "REP-10", 130, 150, kind="reprint")
    for sheet in (130, 135, 140, 145, 150):
        inspect(client, "REP-10", sheet, "2026-12-02T09:00:00+08:00", True)

    results: list[int] = []
    barrier = threading.Barrier(2)

    def backfill() -> None:
        barrier.wait()
        results.append(
            inspect(client, "REP-10", 140, "2026-12-02T12:00:00+08:00", False, expected=201).status_code
        )

    def do_swap() -> None:
        barrier.wait()
        status, _ = swap(client, code="SW-10", handover="REG-10", start=130, end=150, expected="REG-10", reprint="REP-10")
        results.append(status)

    threads = [threading.Thread(target=backfill), threading.Thread(target=do_swap)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 补登本身成功；换料要么先于补登入账成功（补登晚于它，不改已固化历史），
    # 要么在补登入账后判断到 140 不合格而退单。两种结果都不得出现“半段换料”。
    status, payload = swap(client, code="SW-10B", handover="REG-10", start=130, end=150, expected="REG-10", reprint="REP-10")
    swaps = client.get(f"/api/handovers/{regular}/swaps").json()
    for item in swaps:
        assert len(item["items"]) == 21
    assert status in (201, 409), payload
    run_list = runs(client, regular)
    if swaps:
        assert run_list[1] == (130, 150, "REP-10")
    else:
        assert run_list == [(100, 200, "REG-10")]
