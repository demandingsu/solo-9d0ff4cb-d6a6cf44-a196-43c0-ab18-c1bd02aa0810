"""领域计算：样点结论取值、相邻样点配对、号段补集。

放行依据规则（与需求逐条对应）：

1. 样点按张号升序排列；
2. 每个样点在指定复核时点取 ``reported_at <= as_of`` 的最后一次上报
   （交接当时视角 ``as_of = 实交时间``；最新抽检视角不取时间上限）；
   该时点之前没有任何上报的样点结论为 ``None``（尚无结论），按不合格锚点处理；
3. 只有一对**相邻**样点在该视角下都为合格（``True``），它们张号的
   **闭区间（含两端样点张号，即“两端也算”）** 内的印张才有放行依据；
4. 把所有合格相邻对产生的区间取并集，再在交接号段 ``[sheet_start, sheet_end]``
   内求补集，得到“缺依据号段”（极大连续整数区间）。
   因此首样点之前、末样点之后的两端尾段若不被任何合格相邻对覆盖，自然落入缺依据。

全部为纯函数，便于单测；不访问数据库。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from .timeutil import parse_ts

COVERAGE_RULE = (
    "样点按张号升序；每个样点取复核时点及以前最后一次上报作为该时点结论"
    "（交接当时视角以实交时间为上限，最新抽检视角取全部上报中的最新一次）。"
    "仅当两个相邻样点在该视角下均合格时，其张号闭区间[左样点张号, 右样点张号]"
    "（含两端样点张号）内的印张有放行依据；任一样点无结论或不合格则该相邻对不产生依据。"
    "合格相邻区间的并集在交接号段内的补集，即为缺依据号段。"
)


@dataclass(frozen=True)
class Segment:
    """号段单位：闭区间整数张号。"""

    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start + 1

    def to_dict(self) -> dict[str, int]:
        return {"start": self.start, "end": self.end, "length": self.length}


def merge_segments(segments: list[Segment]) -> list[Segment]:
    """合并相交或首尾相接（整数张号连续）的区间。"""
    if not segments:
        return []
    ordered = sorted(segments, key=lambda s: (s.start, s.end))
    merged: list[Segment] = []
    for seg in ordered:
        if not merged or seg.start > merged[-1].end + 1:
            merged.append(Segment(seg.start, seg.end))
        else:
            merged[-1] = Segment(merged[-1].start, max(merged[-1].end, seg.end))
    return merged


def complement(
    range_start: int, range_end: int, covered: list[Segment]
) -> list[Segment]:
    """求 covered 并集在 [range_start, range_end] 内的补集（极大连续段）。"""
    missing: list[Segment] = []
    cursor = range_start
    for seg in sorted(covered, key=lambda s: (s.start, s.end)):
        if seg.end < cursor:
            continue
        if seg.start > cursor:
            missing.append(Segment(cursor, min(seg.start - 1, range_end)))
        cursor = max(cursor, seg.end + 1)
        if cursor > range_end:
            break
    if cursor <= range_end:
        missing.append(Segment(cursor, range_end))
    return missing


def effective_report(
    reports: list[dict[str, Any]], as_of: Optional[datetime]
) -> Optional[dict[str, Any]]:
    """取 as_of 及以前最后一次上报；as_of=None 时取最新一次。"""
    eligible: list[tuple[datetime, dict[str, Any]]] = []
    for report in reports:
        reported_at = parse_ts(report["reported_at"])
        if as_of is None or reported_at <= as_of:
            eligible.append((reported_at, report))
    if not eligible:
        return None
    eligible.sort(key=lambda item: item[0])
    return eligible[-1][1]


def compute_view(
    range_start: int,
    range_end: int,
    samples: list[dict[str, Any]],
    as_of: Optional[datetime],
    view: str,
    as_of_label: Optional[str],
) -> dict[str, Any]:
    """计算一个复核视角下的样点结论、相邻对评估、覆盖段与缺依据段。"""
    ordered = sorted(samples, key=lambda s: s["sheet_no"])

    verdicts: list[dict[str, Any]] = []
    effective: dict[int, tuple[Optional[dict[str, Any]], Optional[bool]]] = {}

    for sample in ordered:
        report = effective_report(sample.get("reports", []), as_of)
        verdict: Optional[bool] = None if report is None else bool(report["qualified"])
        effective[sample["id"]] = (report, verdict)
        verdicts.append(
            {
                "sample_id": sample["id"],
                "sheet_no": sample["sheet_no"],
                "verdict": verdict,
                "basis_report_id": None if report is None else report["id"],
                "basis_reported_at": None if report is None else report["reported_at"],
                "report_count": len(sample.get("reports", [])),
            }
        )

    pairs: list[dict[str, Any]] = []
    raw_covered: list[Segment] = []

    for index, (left, right) in enumerate(zip(ordered, ordered[1:]), start=1):
        _, left_verdict = effective[left["id"]]
        _, right_verdict = effective[right["id"]]
        qualified_pair = left_verdict is True and right_verdict is True
        segment = Segment(left["sheet_no"], right["sheet_no"]) if qualified_pair else None
        if segment is not None:
            raw_covered.append(segment)
        pairs.append(
            {
                "index": index,
                "left_sample_id": left["id"],
                "right_sample_id": right["id"],
                "left_sheet_no": left["sheet_no"],
                "right_sheet_no": right["sheet_no"],
                "left_verdict": left_verdict,
                "right_verdict": right_verdict,
                "qualified_pair": qualified_pair,
                "covered_segment": segment.to_dict() if segment is not None else None,
            }
        )

    covered = merge_segments(raw_covered)
    missing = complement(range_start, range_end, covered)
    total_sheets = range_end - range_start + 1
    covered_count = sum(seg.length for seg in covered)

    return {
        "view": view,
        "as_of": as_of_label,
        "rule": COVERAGE_RULE,
        "sample_count": len(ordered),
        "verdicts": verdicts,
        "pairs": pairs,
        "covered_segments": [seg.to_dict() for seg in covered],
        "missing_segments": [seg.to_dict() for seg in missing],
        "covered_sheet_count": covered_count,
        "missing_sheet_count": total_sheets - covered_count,
    }
