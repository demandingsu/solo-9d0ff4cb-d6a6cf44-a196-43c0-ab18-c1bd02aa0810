# 实测报告（印张质检依据追查接口）

测试日期：2026-12-02（UTC 环境）。被测代码为工作区当前版本，未使用任何模拟业务数据替代真实链路。

## 1. 环境

| 项 | 实测 |
|---|---|
| OS | Debian GNU/Linux 12 (bookworm)，内核 6.8 |
| Python | 3.11.2（本地 venv，uv 0.13.12 创建） |
| 关键依赖 | fastapi 0.165.0、uvicorn 0.55.0、pydantic 2.x、pytest 8、httpx（TestClient） |
| 数据库 | SQLite（Python 标准库 `sqlite3`，WAL 模式，文件库） |
| Docker | **本沙箱无 `docker`/`dockerd`/compose 插件，也无 `/var/run/docker.sock`，且无 root/sudo**，故 Compose 未在本机实跑；已做 YAML/ Dockerfile 静态校验，应用在等价依赖下真实启动并完成全部 HTTP 自测 |

容器目标运行时为 `python:3.12-slim`（Dockerfile 固定基础镜像，依赖均有 3.12 wheel）。

## 2. 自动化测试：pytest（11/11 通过）

命令：`.venv/bin/python -m pytest tests/ -v`

```
tests/test_api.py::test_docs_and_health PASSED
tests/test_api.py::test_full_traceability_scenario_with_backfill_and_reverdict PASSED
tests/test_api.py::test_handover_code_uniqueness_and_top_level_inspection PASSED
tests/test_api.py::test_persistence_across_app_instances PASSED
tests/test_domain.py::test_pair_interval_is_inclusive_of_both_sample_sheets PASSED
tests/test_domain.py::test_failed_adjacent_pair_produces_no_coverage PASSED
tests/test_domain.py::test_single_sample_never_covers PASSED
tests/test_domain.py::test_as_of_picks_last_report_at_or_before_delivery PASSED
tests/test_domain.py::test_latest_view_uses_newest_report_even_if_after_delivery PASSED
tests/test_domain.py::test_backfilled_old_report_changes_historical_view PASSED
tests/test_domain.py::test_merge_and_complement_helpers PASSED
======================== 11 passed, 1 warning in 1.04s ========================
```

覆盖点：

- 闭区间含两端样点；相邻对双合格才覆盖；不合格/无结论断链；单样点无覆盖；
- `as_of` 取实交时刻及以前最后一次上报；晚于实交的上报不进入当时视角、但进入最新视角；
- 补登旧记录可改变历史视角结论；新上报时间改判只改变对应视角；
- API 全链路（建单 → 6 样点 6 上报 → 双视角断言 → 409 重复时间 → 422 越界 →
  补登 → 改判 → 号段端点 → `/api/reviews`）；
- 单号唯一 409、顶层 `/api/inspections` 按 code 定位、缺目标参数 422、404、号段倒置 422；
- 两个应用实例打开同一 SQLite 文件验证重启持久化；
- `/docs` 与 `/healthz` 可访问。

> 开发中曾出现 2 个失败，均已修复并复跑通过：
> ① 健康检查把 `Path` 类型 db 路径直接放进 `JSONResponse` 导致 `TypeError`（已在
> `app/main.py` 的 `create_app` 中统一 `str(db_path)`）；
> ② 领域测试样例漏放一个不合格样点，使 120 与 180 在排序后成为相邻合格对（测试预期错误，
> 已补齐 140 不合格样点，与 API 场景口径一致）。

## 3. 真实 HTTP 端到端自检：scripts/selfcheck.py（29/29 通过）

方式：先以 `DB_PATH=/workspace/data/trace.db SEED_DEMO=true uvicorn app.main:app
--host 0.0.0.0 --port 8000` 从**空数据目录**全新启动（等价 Compose 首次启动），再运行
`BASE_URL=http://127.0.0.1:8000 python scripts/selfcheck.py`。脚本使用带时间戳的独立交接单，
不依赖演示数据。

```
== 印张质检追查接口自测，目标 http://127.0.0.1:8000 ==
[PASS] 健康检查 200
[PASS] /docs Swagger 页面可访问
[PASS] POST /api/handovers -> 201
   交接单 SELFCHECK-1796255022 id=2
[PASS] POST /api/handovers/2/inspections -> 201  (×6 初始样点)
[PASS] 当时-有依据段 [110,120],[160,180]
[PASS] 当时-缺依据段 [100,109],[121,159],[181,200]
[PASS] 当时-190 因上报晚于实交而无结论
[PASS] 最新-有依据段 [110,120],[160,190]
[PASS] 最新-缺依据段 [100,109],[121,159],[191,200]
[PASS] POST .../inspections -> 409        (同一样点同一上报时间重复)
[PASS] POST .../inspections -> 422        (张号 999 超出 [100,200])
[PASS] POST .../inspections -> 201        (补登 190 在 2026-11-30 的不合格记录)
[PASS] POST .../inspections -> 201        (140 用 2026-12-03 新时间改判合格)
[PASS] 补登后-当时缺依据段恢复尾段 [181,200]
[PASS] 补登后-当时 190 取补登的不合格结论 (basis=2026-11-30T00:00:00.000000Z)
[PASS] 改判上报晚于实交-当时 140 仍为不合格
[PASS] 改判后-最新覆盖链 [110,190]
[PASS] 改判后-最新缺依据段 [100,109],[191,200]
[PASS] 改判后-最新 140 取新上报时间的合格结论 (basis=2026-12-03T02:00:00.000000Z)
[PASS] 入库记录单位：6 个样点
[PASS] 入库记录单位：8 条上报
[PASS] 两个视角来自同一份记录（storage_note）
[PASS] segments?view=both 含两个视角
[PASS] /api/reviews 按交接单列出结果

== 自测完成：29/29 项通过 ==
全部关键断言通过 ✅
```

该场景的业务数字与手工推导一致：号段 100–200（101 张）；初始 6 样点
110✓ 120✓ 140✗ 160✓ 180✓ 190（仅交接后上报）。交接当时仅 `[110,120]`、`[160,180]`
两对成立；补登 190 交接前不合格后，`(180,190)` 断链；140 被更晚上报改判合格后，
最新视角整条相邻链 110–190 全部成立，覆盖 `[110,190]`，仅剩两端尾段 `[100,109]`、`[191,200]` 缺依据。

## 4. 内置演示单实测结果（/docs 演示数据）

`JJ-DEMO-20261201-01`，版别 `EDITION-A / 教材彩印版`，号段 1001–1200，
实交 `2026-12-01T18:00:00+08:00`（库内归一 `2026-12-01T10:00:00.000000Z`），
8 个样点、10 条上报（经 `/api/handovers/by-code/.../review` 实测）：

| 视角 | 样点有效结论（张号: 结论） | 合格相邻对 | 有依据号段（张数） | 缺依据号段（张数） |
|---|---|---|---|---|
| at_handover | 1010✓(09:00)、1030✗、1050✓、1070✓、1090✗(13:00)、1110✓(11-29 补登)、1130 无结论、1150✓(16:00) | (1050,1070) | `[1050,1070]`(21) | `[1001,1049]`(49)、`[1071,1200]`(130)，合计 179 |
| latest | 1010✗(次日 09:30 改判)、1030✗、1050✓、1070✓、1090✗、1110✓、1130✓(12-02)、1150✓ | (1050,1070)、(1110,1130)、(1130,1150) | `[1050,1070]`(21)、`[1110,1150]`(41) | `[1001,1049]`(49)、`[1071,1109]`(39)、`[1151,1200]`(50)，合计 138 |

## 5. 其他收尾核对

- `python -m compileall app scripts tests`：全部模块编译通过。
- `python -m app.seed` 对全新临时库：首次创建（1 交接单 / 8 样点 / 10 上报），第二次执行输出
  `already exists, skipped`，幂等性验证通过。
- `GET /openapi.json`：标题“印张质检依据追查接口 1.0.0”，11 个路由全部注册
  （`/`、`/healthz`、`/api/rule`、`/api/handovers` GET/POST、
  `/api/handovers/by-code/{code}`、`/api/handovers/{id}`、
  `/api/handovers/{id}/inspections`、`/api/inspections`、
  `/api/handovers/{id}/review`、`/api/handovers/{id}/segments`、`/api/reviews`）。
- `GET /docs` 返回 200 且页面含 swagger 资源标识；`/healthz` 返回
  `{"status":"ok","db":...}` 并通过 `SELECT 1` 连通性检查。
- `docker-compose.yml` 经 PyYAML 解析通过：服务 `trace-api`，端口 `8000:8000`，
  环境 `DB_PATH=/app/data/trace.db`、`SEED_DEMO=true`，绑定卷 `./data:/app/data`，
  `restart: unless-stopped`；Dockerfile 含基础镜像、依赖安装、代码拷贝、`EXPOSE 8000`、
  基于 `urllib` 的 HEALTHCHECK 与 uvicorn CMD。`.dockerignore` 已排除 `.venv/data/tests/.git` 等。
- 数据完整性：SQLite 外键开启（`PRAGMA foreign_keys=ON`）、`reports` 与 `sample_points`
  级联删除、唯一约束 `(sample_id, reported_at)` 与 `(handover_id, sheet_no)` 均由库兜底。

## 6. 未能在本沙箱完成 / 余项

1. **Docker Compose 实跑未执行**：沙箱内没有 Docker 二进制与守护进程、无 root 权限。
   交付的 `Dockerfile`/`docker-compose.yml` 已通过语法与指令核对，应用已用相同 FastAPI/
   Uvicorn/Pydantic 版本在本地 Python 3.11 真实启动并通过全部测试；在有 Docker 的环境执行
   `docker compose up --build` 后打开 `http://localhost:8000/docs` 即可演示。
2. 测试结束后已停止本地 uvicorn 并删除运行期 `./data`，交付目录不含测试数据库；
   首次 `docker compose up` 会自动建库并写入幂等演示单。
3. 未做鉴权、分页与多用户；定位为厂内单机追查工具。若后续需要，可在 `app/api.py` 加依赖鉴权
   并对 `GET /api/reviews` 加分页。
4. 区间口径按“闭区间含两端样点、号段首尾尾段不自动放行”实现（见 README 第 8 节）；
   若厂方口径要求号段端点作为虚拟合格锚点，改动集中在 `app/domain.py` 配对构造，
   响应 `pairs` 已保留完整推导链可供核对。
