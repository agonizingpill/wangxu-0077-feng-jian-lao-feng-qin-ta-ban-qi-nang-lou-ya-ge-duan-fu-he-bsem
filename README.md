# 风拣 · 老风琴踏板气囊漏压隔段复核

风桥礼堂维护组三位技师使用 `踏风修复记录.csv` 交接老踏风琴。手记容易混淆前风箱、储风箱和封堵阀；短时泄压被当作正常波动，且旧测迹偶被误作复测。风拣记录实物隔段、测迹、实际补缝和后续保压验收。演示为合成台架数据。

## 启动

```bash
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
docker compose port gateway 80
```

五服务是 Nginx 网关、FastAPI、Python worker、PostgreSQL 和 Redis。宿主端口见 `.env.example`。网关 `/health` 与 `/openapi.json` 可直接访问。通过 `/auth/login` 获取 JWT Bearer。领域模块见 `backend/domain/`，SQL 约束在 `backend/migrations/`。本地安装后端依赖，配置 `DATABASE_URL`、`REDIS_URL`、`PROJECT_ID` 和 `JWT_SECRET`，在 backend 分别运行 `uvicorn main:app`、`python -m core.queue_worker`。播种有一台风琴、两处分隔和 48 条合成参考；自然键幂等。MIT License。

| 角色示例 | 工作 |
|---|---|
| `admin / admin-wangxu-demo` | 录资产、参考段及独立保压验收 |
| `operator / operator-wangxu-demo` | 实物隔离、测迹录入、补缝 |
| `viewer / viewer-wangxu-demo` | 查询原始轨迹、模型和签收据 |

## 当班流程

1. 09:00 查 `ORGAN-WIND` 两级气囊；前级 `BELLOWS-FEED` 须用 `VALVE-W-1`。
2. 09:15 记录隔离凭证，再录八个等距压力点。
3. 09:20 用森林诊断漏压，错误封阀的观测不能写入。
4. 09:40 写修补接缝与实际维修凭证。
5. 10:15 重新采保压，旧序列即使用新编号仍会被拒。
6. 10:30 现场保压仍掉落时验证不签，并重新量取后复核。
7. 10:50 主管按同段、同阀和独立的后续测量签收。

模型以首压归一化，提取保压比例、线性斜率、最大单跳漏压及平均漂移，按 48 树随机森林分类。每类至少十二段；保存证据训练摘要。每只气囊另设实测保压底线。测迹阶段 `before`、`hold` 定义于 `isolations.py` 和迁移；最终通过由签收表派生。

## 月底交班：400 拍批次复核

送检森林诊断对“好隔段多、读数轻微回落”的批次会系统性多报。`domain/shift_review.py` 把同一批八拍测迹（最多 2000 条）一次处理：集合式 SQL 取数、整批只拟合一次森林，400 条实测约 0.1–0.3 秒返回（远低于 20 秒 SLA）。复核口径：

1. **已签收隔段**（`organ_releases` 有记录）一律 `signed_off`，只回看原签收收据、复核人与时间，不重判、不新增签收记录。
2. **独立保压复测**按所属气囊 `min_hold_ratio` 计算末压/首压：跌破底线即 `confirmed_leak`，进入待修队列；复核单 `review_leak_count` 与独立复测漏压数对齐（响应同时给出 `hold_retest_leak_count` 与 `leak_count` 等别名）。
3. 复测合格但八拍迹本身呈**明显掉压**（末压比例 < 0.92 或单拍归一化跌落 ≥ 1.2%）的隔段，仍以 `pending_repair` 进入待修队列做实物复核；尚无复测的明显掉压同样入队。
4. 仅轻微回落且复测合格记为 `minor_drift`（诊断误报/波动），不计漏压。已补缝且复测合格、待主管签收的隔段记为 `awaiting_signoff`。

主要接口（均经 JWT；写复核单需 `operator`/`admin`，查询任意登录角色）：

```bash
# 生成/取回班次复核单：batch_id 是幂等键，重试返回同一张单
curl -X POST "$GW/shift-reviews" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"batch_id":"SHIFT-202612-001","trace_codes":["TR-B-0001", ...]}'
# 可选 "mode":"async"：返回 sheet_id 与 jobs.id，worker 跑 shift_review_batch，轮询 GET /shift-reviews/{sheet_id}
curl "$GW/shift-reviews/SH-SR-xxxx" -H "Authorization: Bearer $TOKEN"
curl "$GW/repair-queue?sheet_id=SH-SR-xxxx" -H "Authorization: Bearer $TOKEN"   # 全局最新单的待修队列
```

路径别名兼容：`POST /shift-review`、`POST /review-sheets`、`POST /reviews/shift`、`POST /shift-reviews/batch`，请求头 `Idempotency-Key` 等价于 `batch_id`；请求体也接受 `codes`/`traces`/`items:[{"trace_code":...}]`/`isolation_codes`，并可用 `retest_codes` 显式指定独立复测。

**补录参考的断点续收与幂等**：`POST /calibration-batches`（`admin`）以客户端 `batch_id` 建批，`references` 为八拍参考；中断后用同一 `batch_id` 再次提交整批或向 `POST /calibration-batches/{batch_id}/items` 追加分块即可续收。参考按自然键 `code` 与 `(batch_id,item_code)` 去重，重试不会新增 `calibration_traces`、批次明细；`GET /calibration-batches/{batch_id}` 可查已收编码。别名：`POST /calibration-traces/batch`、`POST /reference-batches`。既有 `POST /calibration-traces` 也改为冲突返回原记录。诊断入队对已有 finding/排队任务去重；补缝与签收提交对已存在记录幂等回放，重试不新增参考、诊断、签收记录。批量测迹录入见 `POST /traces/batch`（同事务、按 trace 自然键跳过已收）。

## 目录结构

```text
├── backend/                 FastAPI 应用、业务处理和后台任务
│   ├── main.py              应用入口，注册 API 路由并在启动时执行数据库迁移
│   ├── Dockerfile           构建 API 和 worker 共用的 Python 镜像
│   ├── requirements.txt     Python 依赖清单
│   ├── core/                运行配置、权限、数据库、审计与任务队列
│   │   ├── config.py        读取数据库、Redis 和应用运行配置
│   │   ├── auth_routes.py   登录和身份查询接口
│   │   ├── jobs.py          后台任务入队与状态查询
│   │   └── queue_worker.py  从 PostgreSQL 取任务，执行后记录结果并更新 Redis 心跳
│   ├── domain/              风琴气囊隔段台架、漏压判定及补缝复验
│   │   ├── routes.py        业务 API 的路由入口
│   │   ├── inventory.py     登记风箱、阀门及实际连接段
│   │   ├── isolations.py    保存隔段测试的压力轨迹（含 /traces/batch 批量录入）
│   │   ├── leak_model.py    利用压力变化分析隔段漏压（整批拟合森林）
│   │   ├── findings.py      worker 诊断持久化与幂等入队
│   │   ├── repair.py        登记补缝和修复后的保压复验（签收幂等回放）
│   │   ├── reference_batch.py  补录参考的断点续收批次与幂等去重
│   │   ├── shift_review.py  月底班次复核单：复测对齐、待修队列、签收回看
│   │   ├── shift_routes.py  复核单、参考批次与维修队列路由
│   │   ├── tasks.py         为 worker 注册本项目的异步任务
│   │   └── seed.py          准备业务演示数据
│   ├── migrations/          按编号执行的 PostgreSQL 迁移，覆盖风琴部件、隔段测量、修复验收与复核批次
│   │   ├── 001_core.sql     创建账号、审计事件和任务队列表
│   │   └── 040_shift_review.sql  参考批次与班次复核单/复核明细
│   └── scripts/             演示环境初始化命令
│       └── seed_demo.py     初始化演示账号并导入业务样例
├── gateway/                 Nginx 网关配置
│   └── default.conf         转发 HTTP 请求到 API，并限制登录频率
├── .env.example             本地启动所需的环境变量示例
└── docker-compose.yml       编排网关、API、worker、PostgreSQL 与 Redis
```
