"""统一的业务错误，由 main 注册的异常处理器转成 FastAPI 风格 ``{"detail": ...}``。"""

from __future__ import annotations


class ApiError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
