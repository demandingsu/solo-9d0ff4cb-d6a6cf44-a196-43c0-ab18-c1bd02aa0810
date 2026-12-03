"""请求/响应模型（OpenAPI 文档由 FastAPI 自动生成）。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator


class HandoverCreate(BaseModel):
    code: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[\w\-.:/]+$",
        description="交接单号，全局唯一；字母/数字/下划线/连字符/点/冒号/斜杠（\\w 含中文）",
        examples=["JJ-20261201-01"],
    )
    edition: str = Field(
        min_length=1,
        max_length=64,
        description="版别/版本标识（同一版），如 EDITION-A 或 教材彩印版",
        examples=["EDITION-A"],
    )
    sheet_start: int = Field(ge=1, description="交接号段起始张号（含）")
    sheet_end: int = Field(ge=1, description="交接号段结束张号（含），须 >= sheet_start")
    delivered_at: datetime = Field(
        description="实交时间，ISO-8601；带偏移按 UTC 归一，朴素时间按 UTC 解释",
        examples=["2026-12-01T18:00:00+08:00"],
    )
    note: Optional[str] = Field(default=None, max_length=500, description="备注")

    @model_validator(mode="after")
    def _check_range(self) -> "HandoverCreate":
        if self.sheet_start > self.sheet_end:
            raise ValueError("sheet_start 不能大于 sheet_end（交接号段必须连续且起<=止）")
        self.code = self.code.strip()
        self.edition = self.edition.strip()
        return self


class InspectionCreate(BaseModel):
    sheet_no: int = Field(ge=1, description="样点张号，必须落在交接号段 [sheet_start, sheet_end] 内")
    reported_at: datetime = Field(
        description="上报时间（业务时间，可早于当前时间=补登早已上报的记录；同一样点该时间唯一）",
        examples=["2026-12-01T09:00:00+08:00"],
    )
    qualified: bool = Field(description="是否合格：true 合格 / false 不合格")
    note: Optional[str] = Field(default=None, max_length=500, description="抽检备注")


class InspectionRequest(InspectionCreate):
    """顶层登记接口：用 handover_id 或 handover_code 指定交接单。"""

    handover_id: Optional[int] = Field(default=None, description="交接单数据库 id（与 handover_code 二选一）")
    handover_code: Optional[str] = Field(default=None, max_length=64, description="交接单号（与 handover_id 二选一）")

    @model_validator(mode="after")
    def _check_target(self) -> "InspectionRequest":
        if self.handover_id is None and not (self.handover_code and self.handover_code.strip()):
            raise ValueError("必须提供 handover_id 或 handover_code 之一")
        return self


class SegmentOut(BaseModel):
    start: int = Field(description="号段起始张号（含）")
    end: int = Field(description="号段结束张号（含）")
    length: int = Field(description="号段内印张数量 = end-start+1")


class ReportOut(BaseModel):
    id: int
    reported_at: str = Field(description="归一化为 UTC 的上报时间 ISO-8601（Z 结尾）")
    qualified: bool
    note: Optional[str] = None
    created_at: str


class SamplePointOut(BaseModel):
    id: int
    handover_id: int
    sheet_no: int
    created_at: str
    reports: list[ReportOut] = Field(default_factory=list, description="该样点的全部上报，按上报时间升序")


class HandoverOut(BaseModel):
    id: int
    code: str
    edition: str
    sheet_start: int
    sheet_end: int
    delivered_at: str
    note: Optional[str] = None
    created_at: str
    sample_count: int = Field(description="样点（不同张号）数量")
    report_count: int = Field(description="上报记录总数")


class HandoverDetailOut(HandoverOut):
    sample_points: list[SamplePointOut] = Field(default_factory=list)


class VerdictOut(BaseModel):
    sample_id: int
    sheet_no: int
    verdict: Optional[bool] = Field(description="该视角下的有效结论；null 表示该时点及以前无上报")
    basis_report_id: Optional[int] = Field(description="采用的最后一次上报记录 id")
    basis_reported_at: Optional[str] = Field(description="采用的上报时间")
    report_count: int


class PairOut(BaseModel):
    index: int
    left_sample_id: int
    right_sample_id: int
    left_sheet_no: int
    right_sheet_no: int
    left_verdict: Optional[bool]
    right_verdict: Optional[bool]
    qualified_pair: bool = Field(description="两个相邻样点是否都合格")
    covered_segment: Optional[SegmentOut] = Field(description="该对产生依据的闭区间（含两端样点）")


class ViewResultOut(BaseModel):
    view: Literal["at_handover", "latest"]
    as_of: Optional[str] = Field(description="该视角的时间上限；at_handover 为实交时间，latest 为 null")
    rule: str
    sample_count: int
    verdicts: list[VerdictOut]
    pairs: list[PairOut]
    covered_segments: list[SegmentOut]
    missing_segments: list[SegmentOut] = Field(description="缺依据号段（极大连续区间，按张号升序）")
    covered_sheet_count: int
    missing_sheet_count: int


class ReviewOut(BaseModel):
    handover: HandoverOut
    at_handover: ViewResultOut = Field(description="复核交接当时：每样点取实交时刻及以前最后一次上报")
    latest: ViewResultOut = Field(description="按最新抽检：每样点取全部上报中最新一次（可用新上报时间改判）")
    computed_at: str
    storage_note: str


class InspectionRegisteredOut(BaseModel):
    message: str
    handover: HandoverOut
    sample_point: SamplePointOut
    report: ReportOut
