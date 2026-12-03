# 印张质检依据追查接口（FastAPI + SQLite）

印厂交接场景的追查服务：录入**同一版、连续编号**的交接号段与实交时间，按样点张号登记抽检上报
（上报时间 + 是否合格，支持补登旧记录、用新上报时间改判），复核交接时的结论，并按交接单分别给出

- **交接当时**缺依据号段：每个样点取 `reported_at <= 实交时间` 的最后一次上报；
- **按最新抽检**缺依据号段：每个样点取全部上报中最新一次。

两份结果由**同一份已入库记录**实时计算，计算与存储以**样点**和**号段**为单位。

## 1. 放行依据规则（实现口径）

1. 一张交接单 = 一个版别 `edition` + 连续张号闭区间 `[sheet_start, sheet_end]` + 实交时间 `delivered_at`。
   样点张号必须落在该区间内，否则登记返回 `422`。本服务不处理跨版、不连续编号的印张。
2. 一个样点 = 交接单内一个样点张号（`sample_points` 对 `(handover_id, sheet_no)` 唯一）；
   每次抽检登记是一条不可变上报事件（`reports`），`UNIQUE(sample_id, reported_at)` 保证
   **同一样点的上报时间唯一**，重复时间返回 `409`。
3. 补登“早已上报”的记录 = 直接写入一个较早的 `reported_at`（入库时间 `created_at` 仍为现在）；
   “用新的上报时间改判” = 再写一条时间更晚的上报。历史与最新视角都从同一批事件推导，不做冗余快照。
4. 复核某视角时，每个样点取该时点及以前**最后一次**上报的合格结论；该时点前无上报则结论为 `null`
   （当时尚无结论，不能充当合格锚点）。
5. 样点按张号升序。**只有两个相邻样点在该视角下都合格**，它们张号的**闭区间（含两端样点张号，
   即“两端也算”）**内的印张才有放行依据。任一样点无结论/不合格，该相邻对不产生依据。
6. 所有合格相邻对区间取并集（相交/相接合并），再在交接号段内求整数补集，得到**极大连续缺依据号段**。
   因此首个样点之前、末个样点之后的两端尾段若不被合格相邻对覆盖，会出现在缺依据清单中。

> 时间约定：接口接受 ISO-8601；带时区偏移的时间统一换算为 UTC 存储与比较（库内为 `...Z` 定宽字符串，
> 字典序即时间序）；**不带时区的朴素时间按 UTC 解释**。演示数据均带 `+08:00` 偏移。

## 2. 目录结构

```
.
├── app/
│   ├── main.py        # FastAPI 工厂、lifespan（建表 + 可选演示种子）、/ 与 /healthz
│   ├── api.py         # /api 路由：交接单、抽检登记、review/segments/reviews
│   ├── schemas.py     # Pydantic 请求/响应模型（OpenAPI 文档来源）
│   ├── db.py          # SQLite 连接、WAL、表结构与索引
│   ├── repo.py        # 仓储读写、唯一性/越界校验
│   ├── domain.py      # 纯函数：时点取值、相邻配对、区间并集/补集
│   ├── review.py      # 组装 at_handover / latest 双视角结果
│   ├── timeutil.py    # ISO-8601 归一化
│   └── seed.py        # 幂等演示数据（python -m app.seed）
├── scripts/selfcheck.py   # 对运行中服务的 29 项端到端断言（仅标准库）
├── tests/                # pytest：11 项领域 + API 测试（TestClient + 临时库）
├── Dockerfile
├── docker-compose.yml    # 一键启动，端口 8000，数据卷 ./data
├── requirements.txt
├── requirements-dev.txt
└── TEST_REPORT.md        # 实测结果记录
```

## 3. 用 Docker Compose 启动（推荐）

```bash
docker compose up --build
# 后台运行：docker compose up --build -d
```

启动后：

- 接口文档（Swagger UI，可直接在页面上发请求演示）：<http://localhost:8000/docs>
- ReDoc：<http://localhost:8000/redoc>
- 健康检查：<http://localhost:8000/healthz>
- 首次启动自动写入幂等演示交接单 `JJ-DEMO-20261201-01`（`SEED_DEMO=true`），
  SQLite 数据持久化在宿主机 `./data/trace.db`（容器内 `/app/data/trace.db`）。
- 停止：`docker compose down`；连数据一并清除：`rm -rf data`（或 `docker compose down -v` 不适用本绑定挂载，直接删 `./data`）。

> 本开发沙箱内没有 Docker 守护进程/CLI，未能实际执行 `docker compose up`；
> compose YAML 与 Dockerfile 指令已做静态校验，应用本身在同版本 Python 依赖下完整实测通过，
> 详见 [TEST_REPORT.md](TEST_REPORT.md) 的“余项”。

## 4. 本地直接运行（无 Docker 时）

```bash
python3 -m venv .venv          # 或使用 uv：uv venv .venv
.venv/bin/pip install -r requirements.txt
DB_PATH=data/trace.db SEED_DEMO=true .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 5. 在 /docs 的演示路径（curl 等价操作）

### 5.1 看内置演示单的双视角结果

```bash
curl -s http://localhost:8000/api/handovers/by-code/JJ-DEMO-20261201-01 | python3 -m json.tool
curl -s http://localhost:8000/api/handovers/by-code/JJ-DEMO-20261201-01/review | python3 -m json.tool
# 或只看号段：
curl -s 'http://localhost:8000/api/handovers/1/review' | jq '.at_handover.missing_segments, .latest.missing_segments'
```

演示单：版别 `EDITION-A / 教材彩印版`，号段 **1001–1200**，实交 **2026-12-01 18:00 (+08:00)**，
8 个样点、10 条上报（含补登、交接后上报、次日改判）。实测结果：

| 视角 | 有依据号段（张数） | 缺依据号段 |
|---|---|---|
| 交接当时 `at_handover` | `[1050,1070]`（21） | `[1001,1049]`（49）、`[1071,1200]`（130） |
| 最新抽检 `latest` | `[1050,1070]`（21）、`[1110,1150]`（41） | `[1001,1049]`（49）、`[1071,1109]`（39）、`[1151,1200]`（50） |

差异成因：样点 1010 在次日（实交后）被新上报改判不合格（只影响最新视角）；
样点 1130 的唯一上报在实交之后（当时无结论，最新合格），与 1150 组成新的合格相邻对 `[1110,1150]`；
样点 1090 虽补登过 11-30 的合格记录，但交接当日 13:00 又登记了不合格，两个视角的当时/最新取值均为不合格。

### 5.2 从零演练一张新交接单

```bash
# 1) 录入交接号段与实交时间
curl -s -X POST http://localhost:8000/api/handovers -H 'Content-Type: application/json' -d '{
  "code": "JJ-DEMO-002", "edition": "EDITION-B",
  "sheet_start": 100, "sheet_end": 200,
  "delivered_at": "2026-12-01T18:00:00+08:00"
}'

# 2) 登记抽检（样点张号 / 上报时间 / 是否合格）
curl -s -X POST http://localhost:8000/api/handovers/1/inspections -H 'Content-Type: application/json' -d '{
  "sheet_no": 110, "reported_at": "2026-12-01T09:00:00+08:00", "qualified": true
}'
# ……也可用 POST /api/inspections 并带 "handover_code": "JJ-DEMO-002"

# 3) 追查：一次返回两份结果
curl -s http://localhost:8000/api/handovers/1/review | python3 -m json.tool

# 4) 补登一条早已上报的记录（例如样点 190 在实交前的不合格结论）
curl -s -X POST http://localhost:8000/api/handovers/1/inspections -H 'Content-Type: application/json' -d '{
  "sheet_no": 190, "reported_at": "2026-11-30T08:00:00+08:00", "qualified": false, "note": "补登"
}'

# 5) 用新的上报时间改判（例如样点 140 复检合格）
curl -s -X POST http://localhost:8000/api/handovers/1/inspections -H 'Content-Type: application/json' -d '{
  "sheet_no": 140, "reported_at": "2026-12-03T10:00:00+08:00", "qualified": true, "note": "复检改判"
}'
```

在 `/docs` 页面展开任意接口点 **Try it out** 即可完成同样操作；`GET /api/handovers/{id}/review`
响应里的 `verdicts`（每个样点采用的上报 id/时间/结论）与 `pairs`（每对相邻样点是否都合格、
对应覆盖段）给出了完整推导链，`missing_segments` 即所求号段。

## 6. API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/healthz` | 健康检查 + SQLite 连通性 |
| GET | `/api/rule` | 规则正式表述与时间语义 |
| POST | `/api/handovers` | 录入交接单（号段 + 实交时间），单号重复 `409` |
| GET | `/api/handovers` | 交接单列表（含样点数/上报数） |
| GET | `/api/handovers/by-code/{code}` | 按单号查详情（样点 + 全部上报） |
| GET | `/api/handovers/{id}` | 按 id 查详情 |
| POST | `/api/handovers/{id}/inspections` | 登记一次抽检上报（自动建样点） |
| POST | `/api/inspections` | 同上，body 带 `handover_id` 或 `handover_code` |
| GET | `/api/handovers/{id}/review` | **核心**：同时返回 `at_handover` 与 `latest` 两份结果 |
| GET | `/api/handovers/{id}/segments?view=both\|at_handover\|latest` | 只取号段结果 |
| GET | `/api/reviews` | 按交接单分别列出全部双视角复核结果 |

错误约定：`404` 交接单不存在；`409` 单号重复 / 同一样点上报时间重复；`422` 号段倒置、
张号越界、请求体校验失败；错误体为 FastAPI 风格 `{"detail": "..."}`。

## 7. 测试与自测

```bash
# 静态/单元 + API 测试（临时 SQLite，无需 Docker、无需联网）
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests/ -q

# 服务启动后，对真实 HTTP 服务跑 29 项关键断言
BASE_URL=http://127.0.0.1:8000 .venv/bin/python scripts/selfcheck.py
```

最近一次实测：**pytest 11/11 通过；线上 selfcheck 29/29 通过**，明细与原始输出见
[TEST_REPORT.md](TEST_REPORT.md)。

## 8. 设计取舍与余项

- **区间端点口径**：需求“两端也算”按“合格相邻对覆盖其两个样点张号本身（闭区间）”实现；
  交接号段两端到首/末样点之间的尾段不被任何合格相邻对覆盖，列为缺依据。若厂内另有
  “号段端点视为虚拟锚点”的口径，只需调整 `app/domain.py::compute_view` 的配对构造，
  响应中的 `pairs` 已暴露全部中间判断，便于核对。
- **时间时区**：朴素时间按 UTC（见第 1 节）。若现场统一按北京时间录入且不带偏移，
  可在 `app/timeutil.py` 把 naive 分支改为 `ZoneInfo("Asia/Shanghai")`。
- **审计性**：上报记录只增不改不删，改判靠新增更晚上报；未提供删除/编辑接口（符合追查留痕）。
- **鉴权/多租户/分页**：当前为单机内网工具，未加认证与分页；数据量为印厂交接量级，
  全量加载到内存计算足够，后续可加索引视图与鉴权。
- **Docker 实测**：本沙箱无 Docker 运行时，Compose 启动未在本机实跑；交付物按标准
  `python:3.12-slim` + 挂载卷编写，在具备 Docker 的环境执行第 3 节命令即可。
