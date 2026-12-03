# 印张质检依据追查接口（FastAPI + SQLite）

印厂交接场景的追查服务：录入**同一版、连续编号**的交接号段与实交时间，按样点张号登记抽检上报
（上报时间 + 是否合格，支持补登旧记录、用新上报时间改判），复核交接时的结论，并按交接单分别给出

- **交接当时**缺依据号段：每个样点取 `reported_at <= 实交时间` 的最后一次上报；
- **按最新抽检**缺依据号段：每个样点取全部上报中最新一次。

两份结果由**同一份已入库记录**实时计算，计算与存储以**样点**和**号段**为单位。

在此基础上支持**装订返工换料**：库管用同版同号的补印件换下手上的印张。手续上先录入交接单
（补印件标为补印单，旧单/常规单按常规单录入），再提交换料单（常规单 + 待换号段 + 预期拆下的
来源单 + 补印单）。同一号段可多次换料；每次换料只追加一条换料记录并更新当前来源，
装订员可查整单各号段的现用来源（连续同源合并），也可凭换料单号查当时的换出与换入来源。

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

## 1.1 换料规则（补充口径）

术语与数据：

- 交接单分两类：`kind=regular` 常规单（旧单也按常规单录入）、`kind=reprint` 补印单
  （同版同号的补印件，只能作为换入方，不会被当成常规单再次接受换料）。
- **当前来源**（每张号段内印张）：默认是常规单本身；一旦换料，就记为补印单。
  `sheet_sources` 只保存“当前在手的来源”，逐张一行。
- **换料单**（`swaps`）：一张换料单 = 换料单号 + 常规单 + 待换号段 + 预期来源单 + 补印单，
  逐张固化“换出 / 换入”的来源（`swap_items` 两列），以后再次换料也**不会改写历史**。

入账条件（`POST /api/swaps`，全部满足才整段换料）：

1. **整段来源一致**：待换号段内**每一张**当前在手的来源都等于提交的预期来源单；
   只要有一张不符就整单退回，不存在“只换符合条件的部分”。
2. **补印件有放行依据**：补印单按最新抽检（最新上报）在待换号段内每张都有放行依据
   （沿用第 1 节的相邻合格样点规则；整单号段更大时，只校验待换段是否被覆盖）。
3. **补印件从未换入过任何单**：换料记录里从没作为换入方出现过才算；换入过一次后即被占用。
4. **同版同号**：补印单与常规单版别一致，号段覆盖待换号段。

- **按变动后的记录判断**：换料前已入账的补登（旧上报时间）或其他换料会立即影响当前来源与
  “最新抽检”结论，换料按变动后的记录重新判断；校验与写入在同一个 SQLite
  `BEGIN IMMEDIATE` 事务内完成，并发补登/换料不会穿插成“半段换料”。
- **退单不改来源也不占补印件**：任一条件不满足只回滚，不写换料记录、不改 `sheet_sources`，
  补印件是否“被占用”只看是否真的换入过。
- **同一段可以多次换料**：第二次换料的“预期来源”应填当时在手的来源（通常就是上一次的补印单）。
- **补印单自身也有“来源”**：未换料的常规单，每张来源是自己；补印单上查来源也是它自己。
  补印单不因换入而“拥有”常规单的号段——来源查询按某个交接单自身号段计算。

## 2. 目录结构

```
.
├── app/
│   ├── main.py        # FastAPI 工厂、lifespan（建表 + 可选演示种子）、/ 与 /healthz
│   ├── api.py         # /api 路由：交接单、抽检、复核、换料、来源追查
│   ├── schemas.py     # Pydantic 请求/响应模型（OpenAPI 文档来源）
│   ├── db.py          # SQLite 连接、WAL、表结构与索引（含 swaps/sheet_sources）
│   ├── repo.py        # 仓储读写、唯一性/越界校验、换料入账与来源合并
│   ├── domain.py      # 纯函数：时点取值、相邻配对、区间并集/补集
│   ├── review.py      # 组装 at_handover / latest 双视角结果
│   ├── timeutil.py    # ISO-8601 归一化
│   └── seed.py        # 幂等演示数据（python -m app.seed）
├── scripts/selfcheck.py   # 对运行中服务的 53 项端到端断言（仅标准库）
├── tests/                # pytest：21 项领域/API/换料/争用测试（TestClient + 临时库）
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
- 首次启动自动写入幂等演示数据（`SEED_DEMO=true`）：
  - 质检演示单 `JJ-DEMO-20261201-01`（双视角缺依据场景）；
  - 返工换料演示单 `JJ-DEMO-20261203-01`（常规单 1001–1200）+ 两张补印单
    `JJ-DEMO-20261203-01-BU` / `-BU2`（号段 1080–1100）+ 两张换料单
    `HL-DEMO-20261203-01` / `-02`（同一段连续两次换料，可直接在 `/docs` 查来源与历史）。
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

### 5.2 换料演示（内置返工单）

```bash
# 整单现用来源：连续同源已合并（1001–1079 常规单 / 1080–1100 第二张补印 / 1101–1200 常规单）
curl -s http://localhost:8000/api/handovers/by-code/JJ-DEMO-20261203-01/sources | python3 -m json.tool

# 凭换料单号查当次换出/换入来源（第一、第二次换料）
curl -s http://localhost:8000/api/swaps/HL-DEMO-20261203-01 | python3 -m json.tool
curl -s http://localhost:8000/api/swaps/HL-DEMO-20261203-02 | python3 -m json.tool

# 按常规单列出已入账换料（按入账先后）
curl -s http://localhost:8000/api/handovers/by-code/JJ-DEMO-20261203-01/swaps | python3 -m json.tool
```

从零演练一次换料（在 `/docs` 展开 `POST /api/swaps` 点 Try it out 等价）：

```bash
# 1) 常规单（旧单/常规单）与补印单分别录入，补印单标 kind=reprint，号段同版同号
curl -s -X POST http://localhost:8000/api/handovers -H 'Content-Type: application/json' -d '{
  "code":"JJ-RW-001","edition":"EDITION-B","sheet_start":100,"sheet_end":300,
  "delivered_at":"2026-12-03T09:00:00+08:00"}'
curl -s -X POST http://localhost:8000/api/handovers -H 'Content-Type: application/json' -d '{
  "code":"JJ-RW-001-BU","edition":"EDITION-B","kind":"reprint","sheet_start":200,"sheet_end":230,
  "delivered_at":"2026-12-03T09:30:00+08:00"}'

# 2) 补印件按最新抽检要有放行依据（整段相邻合格样点）
for s in 200 210 220 230; do
  curl -s -X POST http://localhost:8000/api/inspections -H 'Content-Type: application/json' \
    -d "{\"handover_code\":\"JJ-RW-001-BU\",\"sheet_no\":$s,\"reported_at\":\"2026-12-03T09:20:00+08:00\",\"qualified\":true}"
done

# 3) 提交换料：常规单 + 待换段 + 预期来源（旧印张来自常规单本身）+ 补印单
curl -s -X POST http://localhost:8000/api/swaps -H 'Content-Type: application/json' -d '{
  "code":"HL-RW-001","handover_code":"JJ-RW-001","segment_start":200,"segment_end":230,
  "expected_source_code":"JJ-RW-001","reprint_code":"JJ-RW-001-BU"}'

# 4) 查现用来源与本次换出/换入
curl -s http://localhost:8000/api/handovers/by-code/JJ-RW-001/sources | python3 -m json.tool
curl -s http://localhost:8000/api/swaps/HL-RW-001 | python3 -m json.tool
```

退单示例：把 `expected_source_code` 写成并非当前来源的单号，或换入一张缺放行依据/已换入过的
补印单，接口返回 `409` 且不改任何来源；再把补印件号段改到不覆盖待换段、版别不同或 `kind`
不是 `reprint`，返回 `422`。

### 5.3 从零演练一张新交接单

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
| POST | `/api/swaps` | **换料**：常规单 + 待换号段 + 预期来源 + 补印单，整段换料 |
| GET | `/api/swaps/{code}` | 凭换料单号查当次换出/换入来源（逐张固化） |
| GET | `/api/handovers/{id}/swaps` | 按交接单列出已入账换料（按入账先后） |
| GET | `/api/handovers/by-code/{code}/swaps` | 同上，按单号 |
| GET | `/api/handovers/{id}/sources` | **装订员**查整单各号段现用来源（连续同源合并） |
| GET | `/api/handovers/by-code/{code}/sources` | 同上，按单号 |

错误约定：`404` 交接单/换料单不存在；`409` 单号重复 / 同一样点上报时间重复 /
换料条件不满足（整段来源不符、补印件缺放行依据、补印件已换入、并发冲突）；
`422` 号段倒置、张号越界、换料号段越界、补印单类型/版别/覆盖不符、请求体校验失败；
错误体为 FastAPI 风格 `{"detail": "..."}`。

## 7. 测试与自测

```bash
# 静态/单元 + API 测试（临时 SQLite，无需 Docker、无需联网）
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests/ -q

# 服务启动后，对真实 HTTP 服务跑 53 项关键断言
BASE_URL=http://127.0.0.1:8000 .venv/bin/python scripts/selfcheck.py
```

最近一次实测：**pytest 21/21 通过；线上 selfcheck 53/53 通过**，明细与原始输出见
[TEST_REPORT.md](TEST_REPORT.md)。

## 8. 设计取舍与余项

- **区间端点口径**：需求“两端也算”按“合格相邻对覆盖其两个样点张号本身（闭区间）”实现；
  交接号段两端到首/末样点之间的尾段不被任何合格相邻对覆盖，列为缺依据。若厂内另有
  “号段端点视为虚拟锚点”的口径，只需调整 `app/domain.py::compute_view` 的配对构造，
  响应中的 `pairs` 已暴露全部中间判断，便于核对。
- **时间时区**：朴素时间按 UTC（见第 1 节）。若现场统一按北京时间录入且不带偏移，
  可在 `app/timeutil.py` 把 naive 分支改为 `ZoneInfo("Asia/Shanghai")`。
- **审计性**：上报记录只增不改不删，改判靠新增更晚上报；换料记录同样只追加，
  逐张固化当次换出/换入来源，后续换料不改写历史；未提供删除/编辑接口（符合追查留痕）。
- **换料原子性**：校验与写入在 `BEGIN IMMEDIATE` 事务内完成；SQLite 单写者保证并发换料
  只有一笔成功，另一笔按变动后的记录退单（实测见 TEST_REPORT 的争用用例）。
  退单不写任何记录，因此不占补印件；“补印件是否被占用”只由是否真的换入过来判断。
- **鉴权/多租户/分页**：当前为单机内网工具，未加认证与分页；数据量为印厂交接量级，
  全量加载到内存计算足够，后续可加索引视图与鉴权。
- **Docker 实测**：本沙箱无 Docker 运行时，Compose 启动未在本机实跑；交付物按标准
  `python:3.12-slim` + 挂载卷编写，在具备 Docker 的环境执行第 3 节命令即可。
- **换料未做鉴权/审批流**：当前任何调用方都可提交换料；若需库管与装订员分权、
  或换料需复核审批，可在路由层加鉴权/状态字段，领域校验逻辑可直接复用。
- **补印单范围**：按“同版同号”只校验补印单号段覆盖待换段，允许补印单号段更大；
  若厂内要求严格等号段，可在 `app/api.py` 把覆盖判断改成等号判断。
