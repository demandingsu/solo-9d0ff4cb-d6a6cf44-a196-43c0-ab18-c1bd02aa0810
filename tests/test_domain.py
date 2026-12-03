"""领域纯函数测试：覆盖配对规则、两端含入、时点取值与号段补集。"""

from __future__ import annotations

from datetime import timezone

from app.domain import (
    Segment,
    complement,
    compute_view,
    effective_report,
    merge_segments,
)
from app.timeutil import parse_ts


def rep(report_id: int, reported_at: str, qualified: bool) -> dict:
    return {
        "id": report_id,
        "reported_at": reported_at,
        "qualified": 1 if qualified else 0,
    }


def sample(sample_id: int, sheet_no: int, reports: list[dict]) -> dict:
    return {"id": sample_id, "sheet_no": sheet_no, "reports": reports}


def test_pair_interval_is_inclusive_of_both_sample_sheets() -> None:
    samples = [
        sample(1, 10, [rep(1, "2026-01-01T00:00:00Z", True)]),
        sample(2, 20, [rep(2, "2026-01-01T00:00:00Z", True)]),
    ]
    view = compute_view(1, 30, samples, None, "latest", None)

    assert view["covered_segments"] == [{"start": 10, "end": 20, "length": 11}]
    assert view["missing_segments"] == [
        {"start": 1, "end": 9, "length": 9},
        {"start": 21, "end": 30, "length": 10},
    ]
    assert view["covered_sheet_count"] == 11
    assert view["missing_sheet_count"] == 19
    assert view["pairs"][0]["qualified_pair"] is True


def test_failed_adjacent_pair_produces_no_coverage() -> None:
    samples = [
        sample(1, 10, [rep(1, "2026-01-01T00:00:00Z", True)]),
        sample(2, 20, [rep(2, "2026-01-01T00:00:00Z", False)]),
        sample(3, 30, [rep(3, "2026-01-01T00:00:00Z", True)]),
    ]
    view = compute_view(1, 40, samples, None, "latest", None)
    # 没有任何相邻对都合格 -> 整个号段都缺依据
    assert view["covered_segments"] == []
    assert view["missing_segments"] == [{"start": 1, "end": 40, "length": 40}]
    assert [p["qualified_pair"] for p in view["pairs"]] == [False, False]


def test_single_sample_never_covers() -> None:
    samples = [sample(1, 50, [rep(1, "2026-01-01T00:00:00Z", True)])]
    view = compute_view(1, 100, samples, None, "latest", None)
    assert view["covered_segments"] == []
    assert view["missing_segments"] == [{"start": 1, "end": 100, "length": 100}]


def test_as_of_picks_last_report_at_or_before_delivery() -> None:
    reports = [
        rep(1, "2026-12-01T01:00:00Z", True),
        rep(2, "2026-12-01T05:00:00Z", False),
        rep(3, "2026-12-02T00:00:00Z", True),
    ]
    delivery = parse_ts("2026-12-01T10:00:00Z")
    chosen = effective_report(reports, delivery)
    assert chosen is not None and chosen["id"] == 2 and chosen["qualified"] == 0

    # 实交时刻之前没有任何上报 -> None 结论
    early = effective_report(reports, parse_ts("2026-11-01T00:00:00Z"))
    assert early is None


def test_latest_view_uses_newest_report_even_if_after_delivery() -> None:
    samples = [
        sample(1, 110, [rep(1, "2026-12-01T01:00:00Z", True)]),
        sample(2, 120, [rep(2, "2026-12-01T02:00:00Z", True)]),
        sample(5, 140, [rep(5, "2026-12-01T03:00:00Z", False)]),
        sample(4, 180, [rep(4, "2026-12-01T05:00:00Z", True)]),
        sample(3, 190, [rep(3, "2026-12-02T01:00:00Z", True)]),
    ]
    delivery = parse_ts("2026-12-01T10:00:00Z")

    at_handover = compute_view(100, 200, samples, delivery, "at_handover", "delivery")
    # 190 在实交前无上报 -> verdict None；(180,190) 不成对；覆盖只有 [110,120]
    verdicts = {v["sheet_no"]: v for v in at_handover["verdicts"]}
    assert verdicts[190]["verdict"] is None
    assert at_handover["covered_segments"] == [{"start": 110, "end": 120, "length": 11}]
    assert at_handover["missing_segments"] == [
        {"start": 100, "end": 109, "length": 10},
        {"start": 121, "end": 200, "length": 80},
    ]

    latest = compute_view(100, 200, samples, None, "latest", None)
    # 样点按张号排序后 180 与 190 相邻且都合格 -> [180,190]，与 [110,120] 不相连
    assert latest["covered_segments"] == [
        {"start": 110, "end": 120, "length": 11},
        {"start": 180, "end": 190, "length": 11},
    ]
    assert latest["missing_segments"] == [
        {"start": 100, "end": 109, "length": 10},
        {"start": 121, "end": 179, "length": 59},
        {"start": 191, "end": 200, "length": 10},
    ]


def test_backfilled_old_report_changes_historical_view() -> None:
    # 样点 190：先补登一条交接前的不合格记录，另有一条交接后的合格记录
    samples = [
        sample(1, 180, [rep(1, "2026-12-01T05:00:00Z", True)]),
        sample(2, 190, [
            rep(2, "2026-11-30T08:00:00Z", False),  # 补登的早已上报记录
            rep(3, "2026-12-02T01:00:00Z", True),
        ]),
    ]
    delivery = parse_ts("2026-12-01T10:00:00Z")
    view = compute_view(100, 200, samples, delivery, "at_handover", "delivery")
    # 交接当时取到补登的不合格 -> (180,190) 不成立 -> 无覆盖
    assert view["covered_segments"] == []
    assert view["verdicts"][1]["verdict"] is False
    assert view["verdicts"][1]["basis_report_id"] == 2


def test_merge_and_complement_helpers() -> None:
    assert merge_segments([Segment(20, 30), Segment(10, 20)]) == [Segment(10, 30)]
    assert merge_segments([Segment(10, 15), Segment(18, 20)]) == [Segment(10, 15), Segment(18, 20)]
    assert complement(1, 100, [Segment(20, 30), Segment(60, 70)]) == [
        Segment(1, 19),
        Segment(31, 59),
        Segment(71, 100),
    ]
    assert complement(10, 20, [Segment(10, 20)]) == []
    assert parse_ts("2026-12-01T18:00:00+08:00") == parse_ts("2026-12-01T10:00:00Z")
    assert timezone.utc is not None
