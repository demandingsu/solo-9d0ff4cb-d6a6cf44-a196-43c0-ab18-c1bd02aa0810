"""FastAPI 应用工厂与入口。

本地运行：
    DB_PATH=data/trace.db SEED_DEMO=true .venv/bin/uvicorn app.main:app --reload

Docker Compose 运行：
    docker compose up --build
然后浏览器打开 http://localhost:8000/docs
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import __version__
from .api import router
from .db import connect, init_schema
from .errors import ApiError
from .seed import seed_demo, seed_rework


def create_app(db_path: Optional[str] = None, seed: Optional[bool] = None) -> FastAPI:
    resolved_db = str(db_path) if db_path is not None else os.environ.get("DB_PATH", "data/trace.db")
    if seed is None:
        seed = os.environ.get("SEED_DEMO", "0").strip().lower() in {"1", "true", "yes", "on"}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        conn = connect(resolved_db)
        try:
            init_schema(conn)
            if seed:
                seed_demo(conn)
                seed_rework(conn)
        finally:
            conn.close()
        yield

    app = FastAPI(
        title="印张质检依据追查接口",
        version=__version__,
        description=(
            "面向印厂交接场景的追查服务：只管同一版连续编号的印张号段。\n\n"
            "**核心规则**\n"
            "1. 录入交接单号、版别、连续张号段与实交时间；\n"
            "2. 按样点张号登记抽检上报（上报时间 + 是否合格），"
            "支持补登早已上报的记录，也支持用新的上报时间改判；同一样点上报时间唯一；\n"
            "3. 复核交接时，每个样点取实交时刻及以前最后一次上报；\n"
            "4. 样点按张号排序，仅两个相邻样点都合格时，其闭区间（含两端样点）内印张有放行依据；\n"
            "5. 每个交接单同时返回「交接当时缺依据号段」与「按最新抽检缺依据号段」，"
            "两者基于同一份已入库记录实时计算。\n\n"
            "**装订返工换料**\n"
            "- 补印件标 `kind=reprint` 录入交接单，旧单按常规单录入；\n"
            "- `POST /api/swaps` 提交常规单 + 待换号段 + 预期拆下的来源单 + 补印单；\n"
            "- 只有整段逐张都来自预期来源、补印件按最新抽检都有放行依据且从未换入过任何单，才整段换料；\n"
            "- 已入账的补登/换料按变动后的记录判断；退单不改来源、不占补印件；同一段可多次换料。\n"
            "- `GET /api/handovers/{id}/sources` 查整单现用来源（连续同源合并）；"
            "`GET /api/swaps/{code}` 凭换料单号查当次换出/换入。\n\n"
            "时间约定：输入 ISO-8601；带时区偏移换算为 UTC 存储与比较，朴素时间按 UTC 解释。"
        ),
        lifespan=lifespan,
    )
    app.state.db_path = resolved_db
    app.state.seed_demo = seed

    @app.exception_handler(ApiError)
    async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    app.include_router(router)

    @app.get("/", tags=["meta"], summary="服务入口与导航")
    async def root() -> dict:
        return {
            "service": "print-sheet-trace",
            "version": __version__,
            "docs": "/docs",
            "redoc": "/redoc",
            "health": "/healthz",
            "api_prefix": "/api",
            "key_endpoints": [
                "POST /api/handovers",
                "POST /api/handovers/{id}/inspections",
                "GET /api/handovers/{id}/review",
                "GET /api/reviews",
                "POST /api/swaps",
                "GET /api/handovers/by-code/{code}/sources",
                "GET /api/swaps/{code}",
            ],
        }

    @app.get("/healthz", tags=["meta"], summary="健康检查（含 SQLite 连通性）")
    async def healthz() -> JSONResponse:
        try:
            conn = connect(app.state.db_path)
            try:
                conn.execute("SELECT 1").fetchone()
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - 健康检查需把任何故障转成 503
            return JSONResponse(status_code=503, content={"status": "error", "detail": str(exc)})
        return JSONResponse(content={"status": "ok", "db": app.state.db_path})

    return app


# uvicorn app.main:app
app = create_app()
