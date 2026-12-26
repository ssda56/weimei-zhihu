<div align="center">

# 微酶智护 · Weimei Zhihu

**医疗 IoT 五维微环境实时可视化监测平台 × 可验证三路并行 AI 临床决策系统 × 独立跨语言医学 RAG 引擎**

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Async%20REST%20%2F%20WS%20%2F%20SSE-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=111827)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-Strict-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![MySQL](https://img.shields.io/badge/MySQL-8.4%20LTS%20%2F%20SQLite-4479A1?logo=mysql&logoColor=white)](https://www.mysql.com/)
[![ECharts](https://img.shields.io/badge/ECharts-5-AA344D?logo=apacheecharts&logoColor=white)](https://echarts.apache.org/)
[![RAG](https://img.shields.io/badge/RAG-SQLite%20FTS5%20%2B%20Qdrant-059669)](#核心工程亮点)
[![Quality Gate](https://img.shields.io/badge/Quality-ruff%20%7C%20mypy%20%7C%20tsc%20%7C%20pytest-10B981)](#质量校验与工程门禁)

<p>
  <a href="#核心工程亮点">核心亮点</a> ·
  <a href="#关键量化指标">量化指标</a> ·
  <a href="#系统架构">系统架构</a> ·
  <a href="#四大业务视图">四大视图</a> ·
  <a href="#技术栈全景">技术栈</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#深度技术文档">技术文档</a>
</p>

</div>

---

## 项目简介

**微酶智护（`weimei-zhihu`）** 是一套面向智能创面监测贴片（`ESP32-S3 + AD5940 + MXene/ZFMs/LACS`）的全栈实时监测与临床决策辅助平台，围绕 **实时 IoT 遥测采集与动力学推演、防幻觉可验证 AI 临床分析、独立跨语言医学文献 RAG 检索** 三大核心工程问题构建，支持 **云端 MySQL 8.4 生产部署** 与 **零外网依赖 SQLite + 本地确定性引擎离线运行** 双模式。

---

## 核心工程亮点

### 1. Verify-Before-Emit 三路并行 AI 决策管线 (`app/services/ai/`)
- **先校验后输出（杜绝边流式输出边产生医疗幻觉）**：服务端在完成证据汇总与五层校验前仅通过 SSE 推送 `stage` 阶段进度与心跳保活，仅在校验门禁裁决后按序输出 `verification → verified_chunk → charts → citations → done`。
- **三路异步并行编排**：基于 `asyncio.gather` 并行执行 ① 授权监测趋势分析 ② 创面测量与 LACS/ZFMs 愈合动力学预测 ③ 独立跨语言医学 RAG 检索，汇总为不可篡改的 `GroundTruth JSON`。
- **结构化草稿与五层确定性校验**：要求 LLM 输出强类型 Pydantic `StructuredClinicalDraft`（`claims[]` / `metric_refs[]` / `citation_ids[]`），逐层校验 **L1 数值与中英文单位/时间窗绑定**、**L2 引用存在性**、**L3 中英双语语义证据一致性与摘要/题录范围门禁**、**L4 8 维任务数据充分性**、**L5 句级临床合规输出红线**，并路由至六态 `VerificationStatus`（`passed` / `partial` / `corrected` / `failed` / `insufficient_evidence` / `unverified`）。
- **韧性降级与快速归档**：`FORMAT_ERROR` / `NUMERIC_BINDING` 立即回退本地确定性引擎并重过全量五层门禁；支持预构建已校验报告快照的幂等快速归档与 `(user_id, wound_id, ai_session_id)` 三元会话归属隔离。

### 2. 独立跨语言医学 RAG、三渠道开放全文与分片批导入 (`app/services/rag/`)
- **解耦架构与持久化混合检索**：通过清晰接口边界与 AI 主链路解耦；采用本地 WAL **SQLite FTS5 v3**（含 `title_zh` 双语检索列 + 1-row 版本探针增量同步）与可选 **Qdrant** 混合检索（中英文双路去重 → RRF 倒数排名融合 → 双语 Rerank → Parent-Child 上下文扩展），无 Embedding Key 或离线环境自动零错误降级为 `BM25-Only`。
- **三渠道开放全文抓取与安全隔离**：集成 NCBI PubMed 官方 API，支持 **PMC → Europe PMC → 出版商 OA** 三渠道有序开放全文获取（总预算 20s，Singleflight 去重，**DNS 钉住 + TLS SNI 防 SSRF**，以及 **512MB 隔离独立子进程**解析 PDF 防止大文件/恶意文件拖垮主进程）。
- **大文件分片断点续传与严格单调升级**：统一本地上传入口支持单篇 PDF/MD/DOCX、多 PDF、MedCite ZIP（Excel + PDF）与 Excel 清单；实现 **2MB 分片持久化 + 数据库 CAS 租约** 后台 7 阶段真实解析、流式防压缩炸弹/路径穿越/XXE 解压、参考文献前 DOI 探测与五态身份冲突人工纠偏；全链路强制 `METADATA_ONLY < ABSTRACT_ONLY < FULL_TEXT` 严格单调升级与回收站生命周期管理。

### 3. 硬件原理图级对齐 & 分流隔离解耦遥测流水线 (`app/services/telemetry/`)
- **真实 PCB 协议与多传输适配器**：对齐 `ESP32-S3 + AD5940BCBZ-RL7 + 双 TMUX1108 + OPA377 + 10k NTC + MAX17048 + TP4056` 原理图与 **20 字节 `0xAA55` CRC16-MODBUS** 透传帧；HTTP / BLE 网关 / MQTT(预留) / 模拟器统一收敛至 `pipeline.py`。
- **双流物理隔离与事务一致 Kalman 滤波**：通过 `source_stream`（`CLINICAL` / `SIMULATOR`）与唯一约束 `uk_session_stream_epoch_seq(session_id, source_stream, seq_epoch, seq_no)` 彻底隔离真实硬件与仿真流，支持 16 位序号回绕与离线补传区间归属；Kalman 滤波器按 `(session_id, source_stream, metric_key)` 隔离，采用无副作用候选态计算并在 **DB `commit()` 成功后才发布正式状态**，避免回滚污染内存。
- **$O(1)$ 增量梯形积分与告警去重**：基于持久化游标实现 $O(1)$ 时间归一化 LACS 累计释药积分（乱序/切源精准重算，单段断采封顶 4h）；阈值告警按 `(创面, 来源流, 指标, 越阈方向)` 发作周期去重并支持单调终态流转（`OPEN → ACKNOWLEDGED → RESOLVED`）。

### 4. 临床级领域建模与并发不变量 (`app/models/`, `app/services/`)
- **实测与推演物理分离**：`t_sensor_reading` 作为不可变硬件观测事实表，`t_kinetics_assessment` 按 `model_version` 独立存储版本化推演结果，支持算法迭代后无损重算。
- **并发换片与 RBAC 强约束**：固定行锁顺序（`t_wound → t_device → t_monitoring_session`）+ 原子耗材占用 + 数据库级唯一约束保障单创面/单设备唯一活跃会话；Argon2id 密码哈希 + JWT + 严格 `DOCTOR` / `PATIENT` 服务端资源级鉴权。

---

## 关键量化指标

| 工程维度 | 实测 / 设计指标 | 说明 |
| :--- | :--- | :--- |
| **数据建模与迁移** | **22** 张核心业务表 / **15** 个 Alembic 迁移（`0001`–`0015`） | MySQL 8.4 LTS 主库 + SQLite (`PRAGMA foreign_keys=ON`) 双引擎一致 |
| **千篇论文离线压测** | BM25-Only **P95 = 211.88 ms**（1,000 篇完整论文语料） | 详见 [docs/RAG_CAPACITY_BENCHMARK.md](docs/RAG_CAPACITY_BENCHMARK.md) |
| **遥测动力学复杂度** | **$O(1)$** 增量梯形积分（72h 86,400 帧无全量扫描退化） | 持久化会话游标 + 乱序确定性重算 + 4h 断采封顶 |
| **AI 校验与安全门禁** | **5 层**确定性校验 / **6 态**裁决 / **8 项**任务充分性评估 | Verify-Before-Emit 零未校验文本直出，离线确定性引擎无缝兜底 |
| **质量门禁覆盖** | **~500 项** 真实 SQL 离线单测 + 静态检查零报错 | `ruff` + `mypy` (81 files, 0 errors) + `tsc --noEmit` (0 errors) |

---

## 系统架构

### 1. 云-边-端总体架构

```mermaid
flowchart LR
    subgraph Edge["感知与边缘接入层"]
        HW["ESP32-S3 + AD5940 贴片\n(pH / ROS / 血糖 / 温湿度 / 电导率)"]
        ADAPT["多源传输适配器\nHTTP · BLE 网关 · MQTT · 模拟器"]
        HW --> ADAPT
    end

    subgraph Backend["FastAPI 异步核心服务 (Python 3.12)"]
        AUTH["Argon2id + JWT + RBAC 网关"]
        TEL["解耦遥测流水线\n20B CRC16 · 分流去重 · 事务一致 Kalman · O(1) LACS"]
        AI["Verify-Before-Emit 三路并行 AI 引擎\n趋势 · 愈合预测 · 跨语言 RAG -> 五层校验"]
        RAG["独立医学 RAG 模块\nSQLite FTS5 v3 · Qdrant · PubMed 3渠道 · MedCite 分片"]
        WS["WebSocket Broker & SSE 推送"]
        DB[("MySQL 8.4 LTS\n/ SQLite 离线兜底")]

        AUTH --> TEL --> DB
        TEL --> WS
        AUTH --> AI --> RAG --> DB
        AI --> DB
        AI --> WS
    end

    subgraph Frontend["React 19 + TypeScript + ECharts 5"]
        UI["医护工作台 · 患者移动端 · 2.5D 数字孪生 · 16:9 可视化大屏"]
    end

    ADAPT --> AUTH
    WS -- "WebSocket / SSE" --> UI
    UI -- "REST API" --> AUTH
```

### 2. Verify-Before-Emit AI 临床决策管线

```mermaid
flowchart TD
    Q["授权请求 (JWT + user_id / wound_id / ai_session_id)"] --> R["Intent Router 意图路由\n(分支开关 · 时间窗 · 检索关键词)"]
    R --> B1["分支 1: 监测趋势分析\n(来源隔离 + 质控过滤)"]
    R --> B2["分支 2: 创面愈合预测\n(LACS/ZFMs 动力学 + 24h 跨度门禁)"]
    R --> B3["分支 3: 独立跨语言 RAG\n(双语 BM25/Dense -> RRF -> Rerank)"]

    B1 --> AGG["GroundTruth 证据汇总 + 8 维充分性评估"]
    B2 --> AGG
    B3 --> AGG

    AGG --> DRAFT["服务端生成 StructuredClinicalDraft\n(全程仅推送 stage 进度，绝不裸推未校验正文)"]
    DRAFT --> VER["五层防幻觉校验器\nL1 数值绑定 · L2 引用存在 · L3 双语一致 · L4 充分性 · L5 合规红线"]
    VER --> GATE{"六态裁决\nPASSED / PARTIAL / CORRECTED / FAILED / INSUFFICIENT / UNVERIFIED"}
    GATE --> EMIT["SSE 顺序输出\nverification -> verified_chunk -> charts -> citations -> done"]
```

---

## 四大业务视图

| 业务板块 | 核心能力与工程交互细节 |
| :--- | :--- |
| **1. 医护工作台** (`/clinician/*`) | 多患者监测（卡片/列表双视图 + 实时排序冻结与差异角标防误点）、实时告警分诊队列、创面详情（主图优先 ECharts 联动缩放 + 历史会话只读切换 + 护理事件独立轨道）、AI 分析中心（Verify-Before-Emit 进度条 + 六态校验明细 + 文献溯源抽屉 + RAG/PubMed/MedCite 管理） |
| **2. 患者移动端** (`/patient/*`) | 居家健康概览（今日有效监测覆盖率圆环、面积较基线变化、独立换药安排）、护理记录与自报症状、RBAC 严格隔离的受限安全 AI 护理助手、完整 7 态 **一键 SOS 紧急呼救闭环** |
| **3. 智能贴片数字孪生** (`/digital-twin/*`) | 科研插图级 5 层材质 2.5D 轴测 SVG（连续分解滑块 / 4 项结构标签开关 / 6 步方向键讲解）、真实 PCB 传感器信号全链路可视化、ESP32-S3 多场景与质控故障仿真控制 |
| **4. 16:9 可视化大屏** (`/showcase`) | 零滚动条 `25% 实时监测 \| 50% 贴片数字孪生主角 \| 25% AI 流程 + 底部 5-Tab 舞台`，支持「明亮学术屏 / 深翠路演屏」一键切换与全屏展示，全站统一 8 态 `DataProvenanceBadge` 数据溯源标识 |

---

## 技术栈全景

| 层级 | 技术选型 |
| :--- | :--- |
| **后端框架** | Python 3.12 · `uv` · FastAPI · Uvicorn · Pydantic v2 · `structlog` · `httpx` |
| **数据与迁移** | SQLAlchemy 2.0 Async · `asyncmy` (MySQL 8.4) · `aiosqlite` (SQLite) · Alembic |
| **检索引擎** | SQLite FTS5 (WAL) · `jieba` 医学分词加权 · Qdrant (可选混合检索) · RRF + Rerank |
| **安全与鉴权** | Argon2id (`argon2-cffi`) · JWT (`PyJWT`) · 服务端资源级 RBAC · DNS 钉住 SSRF 防护 |
| **前端架构** | React 19 · TypeScript · Vite · Tailwind CSS · `shadcn/ui` · ECharts 5 · Framer Motion · Zustand |
| **工程质控** | `ruff` · `mypy` · `pytest` (真实 SQL 内存库 + `MockTransport`) · `tsc --noEmit` · `node --test` |

---

## 快速开始

> 支持 **零外网依赖离线模式**：无需外部 MySQL 或 LLM API Key，克隆后 3 分钟内即可在本地体验完整全栈功能（SQLite + 内置演示数据 + 本地确定性 AI 推理 + 本地 FTS5 医学检索）。

### 1. 克隆并安装后端依赖

```bash
git clone https://github.com/ssda56/weimei-zhihu.git
cd weimei-zhihu
uv sync
```

### 2. 配置环境变量

复制 `.env.example` 为 `.env`：

- **本地零依赖体验（推荐快速试跑）**：设置 `DB_BACKEND=sqlite`，留空 `AI_API_KEY` 与 `EMBEDDING_API_KEY` 即可自动启用本地确定性临床引擎与离线 `BM25-Only` 检索。
- **MySQL 8.4 生产/联调模式**：设置 `DB_BACKEND=mysql` 并配置 `DB_HOST` / `DB_PORT` / `DB_USER` / `DB_PASSWORD`（目标库限定为 `weimei_db`）；填入 OpenAI 兼容 `AI_BASE_URL` / `AI_API_KEY` / `AI_MODEL` 即可接入在线大模型。

执行数据库迁移并启动后端：

```bash
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8003
# Swagger API 文档: http://127.0.0.1:8003/docs
```

### 3. 启动前端开发或生产构建

```bash
cd web
npm install

# 开发模式（热更新）
npm run dev

# 生产构建（输出至 web/dist，由 FastAPI 单服务统一托管）
npm run build
```

---

## 项目结构

```text
weimei-zhihu/
├── alembic/                   # 数据库演进迁移链 (0001–0015, 22 张核心业务表)
├── app/
│   ├── api/routes/            # REST / WebSocket / SSE 路由 (auth, patients, telemetry, alerts, rag, ai, demo)
│   ├── core/                  # 配置校验、双引擎数据库、统一指标注册表、Argon2id/JWT、结构化日志
│   ├── models/                # SQLAlchemy 2.0 异步 ORM 实体与 UTC+08:00 时间契约
│   ├── schemas/               # Pydantic v2 请求/响应契约
│   └── services/
│       ├── telemetry/         # 协议解析、多源适配器、分流去重、Kalman 滤波、O(1) 动力学与告警扇出
│       ├── rag/               # FTS5 v3、Qdrant、跨语言检索、PubMed 三渠道全文、MedCite 分片批导入
│       └── ai/                # 意图路由、趋势/愈合服务、8 维充分性、五层防幻觉校验与 SSE 编排
├── web/
│   ├── src/features/          # 按业务域组织 (patients, monitoring, alerts, ai, digital-twin, showcase)
│   ├── src/components/        # 通用基础原语、三大品牌视觉组件与 8 态 DataProvenanceBadge
│   └── tests/                 # 前端核心排序状态机单测
├── tests/unit/                # 后端真实 SQL 离线单元测试套件
└── docs/                      # 千篇论文离线 RAG 容量与延迟压测报告
```

---

## 质量校验与工程门禁

```bash
# 后端代码风格、格式化、类型检查与单元测试
uv run ruff check .
uv run ruff format --check .
uv run mypy --config-file pyproject.toml app
uv run pytest tests/unit -q

# 前端类型检查、排序单测与生产构建
cd web
npx tsc --noEmit
npm run test:monitor-order
npm run build
```

---

## 深度技术文档

- [ARCHITECTURE.md](ARCHITECTURE.md)：后端领域模型、数据库迁移链、硬件分流协议、独立跨语言 RAG 与 Verify-Before-Emit AI 管线工程架构说明书
- [FRONTEND_DESIGN.md](FRONTEND_DESIGN.md)：前端 Medora OS 视觉规范、Design Tokens、四大板块交互蓝图与医疗级 ECharts 规范
- [AGENTS.md](AGENTS.md)：子系统工程不变量与代码审核门禁
- [docs/RAG_CAPACITY_BENCHMARK.md](docs/RAG_CAPACITY_BENCHMARK.md)：1,000 篇完整论文离线容量与 P95 延迟压测报告
