# ARCHITECTURE.md — 微酶智护 (`weimei-zhihu`) 工程架构设计说明书

> **项目全称**：微酶智护——在生理微环境下能响应给药的可视化高稳定性 ZFMs 纳米酶智能促愈贴片  
> **赛道定位**：2026 国创赛高教主赛道 · 新医科  
> **平台核心**：五维微环境实时可视化监测平台 + 可验证三路并行 AI 临床决策引擎  
> **文档用途**：作为全栈开发、团队协作、代码审核（Code Review）与项目上线的唯一架构基线。

---

## 1. 总体技术栈与工程边界

| 层次 | 技术选型 | 设计理由 |
| :--- | :--- | :--- |
| **前端应用 (`web/`)** | **React 19 + Vite + TypeScript + Tailwind CSS + ECharts 5 + Lucide** | 满足比赛级高颜值医疗 UI、微动效、AI 编排进度实时可视化与对话内嵌交互式图表；生产环境 `vite build` 输出静态产物由 FastAPI 统一托管，部署零负担 |
| **后端服务 (`app/`)** | **Python 3.12 + `uv` + FastAPI + Uvicorn + Pydantic v2 + `structlog`** | 异步高并发，原生支持 `asyncio.gather()` 三路并行 AI 编排、SSE 流式输出与 WebSocket 实时推送 |
| **数据持久层** | **SQLAlchemy 2.0 Async + `asyncmy` + Alembic (`0001`–`0013`)** | 主用云端 **MySQL 8.4 LTS**（严格隔离至 `weimei_db`）；`.env` 保留 `DB_BACKEND=sqlite` 一键离线兜底开关，防止答辩现场断网；SQLite 运行与 `pytest` 内存测试均按连接强制启用 `PRAGMA foreign_keys=ON`（`0001`–`0013` 共 21 张核心业务表） |
| **认证与权限** | **Argon2id (`argon2-cffi`) + JWT (`pyjwt`) + 严格 RBAC** | `DOCTOR`（医护端）与 `PATIENT`（患者端）服务端强权限隔离；所有监测数据查询与 AI 链路强制携带授权上下文 |
| **实时通信** | **FastAPI WebSocket (`TelemetryBroker`) + SSE (`text/event-stream`)** | WebSocket 负责 ESP32-S3 五维遥测、阈值告警与患者 SOS 毫秒推送；SSE 负责 AI 管线各节点状态、流式文本、校验结果与图表规范推送 |
| **AI 接入层** | **OpenAI 兼容 HTTP 客户端 (`httpx`) + 本地确定性临床降级引擎** | 无缝对接 DeepSeek / 阿里百炼 Qwen / OpenAI 等任意模型；无 `AI_API_KEY` 或上游超时自动降级本地推理，确保演示 100% 可用 |
| **质量门禁** | **`pytest` + `ruff` + `mypy` + `tsc --noEmit` + `vite build`** | 后端与前端双侧静态类型检查 + 核心链路自动化测试 |

---

## 2. 系统总体与 AI 管线架构

### 2.1 云-边-端总体拓扑

```mermaid
flowchart LR
    subgraph Edge["感知与边缘层 (ESP32-S3 + AD5940 + MXene)"]
        HW["真实/仿真贴片硬件\n(pH / ROS / 血糖 / 温湿度 / 电导率)"]
        HEX["十六进制 CRC-16 透传帧\n+ Kalman 滤波"]
        HW --> HEX
    end

    subgraph Backend["云端业务与 AI 平台 (FastAPI · weimei-zhihu)"]
        API["REST / WebSocket / SSE 网关\n(Argon2 + JWT + RBAC)"]
        TEL["遥测解析 & 阈值告警引擎"]
        BRK["TelemetryBroker\n(WebSocket 实时广播)"]
        AI["可验证三路并行 AI 决策管线"]
        DB[("MySQL 8.4 (weimei_db)\n/ SQLite 离线兜底")]
        API --> TEL --> DB
        TEL --> BRK
        API --> AI
        AI --> DB
    end

    subgraph Frontend["双端可视化前端 (React + Vite + ECharts)"]
        DOC["医护工作台 (DOCTOR)\n监护大屏 / AI诊断 / 硬件仿真 / 档案管理"]
        PAT["患者居家端 (PATIENT)\n小程序风居家视图 / AI护理 / 一键SOS"]
    end

    HEX -- "HTTP REST (JSON / Hex)" --> API
    BRK -- "WebSocket 实时推送" --> DOC
    BRK -- "WebSocket 实时推送" --> PAT
    API -- "REST + SSE (含图表 Spec)" --> DOC
    API -- "REST + SSE (仅本人数据)" --> PAT
```

### 2.2 AI 临床决策管线架构（Verify-Before-Emit 先校验后输出 + 五层防幻觉门禁）

彻底消除“边流式输出未校验文本、事后才发现数值幻觉”的医疗安全矛盾：后端在服务端完成结构化草稿生成与**五层校验**，等待期通过 SSE 持续推送 `stage` 执行进度点亮前端流程图，**仅在校验门禁裁决后**才推送已校验正文/受限摘要/证据不足提示，并同步渲染图表与文献引用。

```mermaid
flowchart TD
    Q["1. AI 开始分析\n(携带 JWT 身份与目标 wound_id)"] --> ST["2. SSE 推送执行阶段 (stage 事件)\n前端实时点亮管线节点"]
    ST --> R["3. LLM 理解查询意图 (Intent Router)\n输出结构化计划: 分支开关 + 时间窗 + 检索关键词 + 图表类型"]

    R --> B1A["分支 1: 授权监测记录 -> 趋势分析服务\n(RBAC + quality!='INVALID' -> t_sensor_reading + t_kinetics_assessment + t_care_event)"]
    R --> B2A["分支 2: 创面测量记录 -> 愈合预测服务\n(RBAC -> t_wound + t_wound_measurement + t_patch + LACS/ZFMs 模型)"]
    R --> B3["分支 3: 独立 RAG 模块检索医学文献\n(app/services/rag: Dense+BM25 -> RRF -> Rerank -> Parent扩展)"]

    B1A --> AGG["4. 结构化结果汇总 (Evidence Aggregator)\n生成不可篡改 GroundTruth JSON + 数据充分性指标 + ECharts 候选数据"]
    B2A --> AGG
    B3 --> AGG

    AGG --> DRAFT["5. LLM 生成结构化草稿 (服务端缓冲，绝不裸推前端)\n输出 Pydantic StructuredClinicalDraft (claims[] + metric_refs + citation_ids)"]
    DRAFT --> VER["6. 五层校验器 (verifier.py)\n数值 / 引用 / 证据一致性 / 数据充分性 / 输出范围红线"]
    VER --> GATE{"7. VerificationStatus 裁决"}

    GATE -- "PASSED / PARTIAL / CORRECTED" --> OUT_OK["输出已校验正文 (verified_chunk)\n附带六态徽章与修正/局限说明"]
    GATE -- "FAILED (重生成1次仍不过) / UNVERIFIED" --> OUT_FAIL["静默 Repair Retry 或退回\n基于 GroundTruth 的「受限事实摘要」"]
    GATE -- "INSUFFICIENT_EVIDENCE" --> OUT_INSUFF["明确提示无法判断\n列出缺失的实测/测量数据项"]

    OUT_OK --> RENDER["8. 渲染 ECharts 可视化图表 + 文献原文引用抽屉 (charts + citations + done)"]
    OUT_FAIL --> RENDER
    OUT_INSUFF --> RENDER
```

---

## 3. 数据库 Schema 设计 (`weimei_db` — 21 张核心业务表，Alembic `0001`–`0013`)

采用「患者 → 创面 → 监测会话（三元绑定：创面 + 主控板 + 一次性贴片）」的临床级领域模型，新增独立医学知识库表，严格践行**「原始实测不可变 + 模型推演可版本化重算 + 全链路数据溯源与质控 + 文献证据可溯源」**四大医疗数据规范。

### 3.1 实体关系图 (ER Diagram)

```mermaid
erDiagram
    t_user ||--o| t_patient : "binds"
    t_user ||--o{ t_ai_session : "starts"
    t_patient ||--o{ t_wound : "has"
    t_wound ||--o{ t_wound_measurement : "records"
    t_wound ||--o{ t_care_event : "receives"
    t_wound ||--o{ t_ai_report : "generates"
    t_wound ||--o{ t_ai_session : "contexts"
    t_wound ||--o{ t_monitoring_session : "opens"
    t_device ||--o{ t_monitoring_session : "monitors"
    t_patch ||--o{ t_monitoring_session : "uses"
    t_monitoring_session ||--o{ t_sensor_reading : "collects"
    t_sensor_reading ||--o{ t_kinetics_assessment : "infers"
    t_monitoring_session ||--o{ t_kinetics_assessment : "tracks"
    t_monitoring_session ||--o{ t_alert : "generates"
    t_monitoring_session ||--o{ t_care_event : "annotates"
    t_ai_session ||--o{ t_ai_message : "contains"
    t_user |o--o{ t_knowledge_audit_log : "operates"
    t_user |o--o{ t_knowledge_doc : "moves to trash"
    t_knowledge_doc ||--o{ t_knowledge_chunk : "splits"
    t_patient ||--o{ t_demo_patch_policy : "simulates"
    t_wound ||--o| t_demo_patch_policy : "lifecycle"
    t_user ||--o{ t_rag_import_session : "uploads"
    t_rag_import_session ||--o{ t_rag_import_item : "tracks"
```

### 3.2 表结构明细与业务不变量

所有主键采用 `AutoBigInt`（MySQL 映射 `BIGINT`，SQLite 映射 `INTEGER`），时间戳统一采用 `UTC+08:00` Naive Datetime，经由 Alembic 统一管理迁移。

| 领域 | 表名 | 用途 | 核心字段与索引约束 |
| :--- | :--- | :--- | :--- |
| **身份** | `t_user` | 医护与患者账号 | `id`, `username` (UNIQUE), `password_hash` (Argon2id), `full_name`, `role` (`DOCTOR`/`PATIENT`), `linked_patient_id` (FK `t_patient.id`, NULLABLE), `is_active`, `created_at` |
| **临床** | `t_patient` | 患者主档案 | `id`, `patient_code` (UNIQUE), `name`, `age`, `gender`, `ward`, `baseline_glucose`, `attending_doctor`, `care_mode` (`CLINICAL`/`HOME_CARE`), `status`, `notes`, `created_at` |
| **临床** | `t_wound` | 创面主实体（一级聚合根） | `id`, `patient_id` (FK), `wound_code` (UNIQUE), `wound_type` (`DIABETIC_FOOT`/`POST_OP_SSI`/`PRESSURE_ULCER`/`DRUG_RESISTANT`), `wound_site`, `initial_area_cm2`, `current_stage` (`INFECTION`/`INFLAMMATION`/`PROLIFERATION`/`REMODELING`), `next_dressing_due_at` (医嘱换药时间), `status` (`ACTIVE`/`HEALED`), `onset_date`, `notes`；索引 `(patient_id, status)` |
| **临床** | `t_wound_measurement` | 创面宏观测量随访记录 | `id`, `wound_id` (FK), `measured_at`, `area_cm2`, `depth_mm`, `exudate_level` (`LOW`/`MODERATE`/`HIGH`), `granulation_pct`, `stage_label`, `data_source` (`CLINICIAN_ENTRY`/`SIMULATOR`), `recorded_by_user_id` (FK `t_user.id`), `notes`；联合索引 `(wound_id, measured_at)` |
| **临床** | `t_care_event` | 护理与临床干预事件 | `id`, `wound_id` (FK), `session_id` (FK `t_monitoring_session.id`, NULLABLE), `operator_user_id` (FK `t_user.id`, NULLABLE), `event_type` (`DEBRIDEMENT`/`PATCH_CHANGE`/`MEDICATION`/`DOCTOR_ORDER`/`PATIENT_SYMPTOM`/`SOS_RESPONSE`), `title`, `detail`, `occurred_at`；联合索引 `(wound_id, occurred_at)` |
| **硬件** | `t_device` | 可复用 ESP32-S3 + AD5940 主控板 | `id`, `device_uid` (UNIQUE), `firmware_version`, `comm_mode` (`BLE_5_0`/`WIFI_MQTT`), `battery_pct` (MAX17048 SOC), `battery_mv` (MAX17048 mV), `charging_state` (`CHARGING`/`FULL`/`DISCHARGING`, TP4056), `mux_channel_health_json` (双 TMUX1108 四路电极自检), `sleep_duty_cycle`, `parylene_status`, `last_seen_at`, `is_online` |
| **耗材** | `t_patch` | 一次性 MXene/ZFMs/LACS 智能贴片 | `id`, `patch_sn` (UNIQUE), `batch_no` (ISO13485 批次追溯), `patch_model` (`CHRONIC`/`POST_OP`/`DAILY`/`PEDIATRIC`), `lacs_grafting_pct` (默认 `4.0`), `zfms_loading_ug_ml` (默认 `150.0`), `shelf_life_hours` (默认 `72`), `status` (`UNUSED`/`IN_USE`/`REPLACED`/`EXPIRED`), `manufactured_at`, `expires_at` |
| **会话** | `t_monitoring_session` | **创面-主控板-贴片三元监测会话** | `id`, `wound_id` (FK), `device_id` (FK), `patch_id` (FK), `status` (`ACTIVE`/`CLOSED`), `active_flag` (`1`=ACTIVE / `NULL`=CLOSED，含防 SQL 三值逻辑 `UNKNOWN` 穿透的 `ck_session_active_flag` 检查约束，迁移 `0002`+`0006`), `is_simulated` (`0010`), `started_at`, `ended_at`, `end_reason` (`PATCH_CHANGE`/`HEALED`/`DEVICE_SWAP`), `cumulative_lacs_release_pct`, **增量 LACS 积分游标（迁移 `0013`）**: `lacs_integral_source_mode`, `lacs_last_assessed_at`, `lacs_last_assessment_id`, `lacs_last_release_rate_pct`；联合索引 `(wound_id, status)`、`(device_id, status)`；**数据库级唯一约束 `uq_active_session_wound(wound_id, active_flag)`、`uq_active_session_device(device_id, active_flag)`**（兼容 MySQL 8.4 FK-CASCADE 与 SQLite） |
| **遥测（不可变实测）** | `t_sensor_reading` | 五维微环境硬件实测事实表 | `id`, `session_id` (FK `t_monitoring_session.id`), `source_stream` (`CLINICAL`/`SIMULATOR`，迁移 `0013`), `seq_epoch`, `seq_no`, `recorded_at`, **物理量**: `ph_value`, `ros_umol`, `glucose_mmol`, `temp_c` (NTC RT1), `humidity_pct` (IDE 推算), `conductivity_ms` (IDE); **原始电化学量**: `raw_ph_ocp_mv`, `raw_glucose_na`, `raw_ros_dpv_na`, `raw_ide_impedance_ohm`, `raw_hex_frame`; **溯源与分指标质控**: `data_source` (`HARDWARE_WIFI`/`HARDWARE_BLE`/`SIMULATOR`/`MANUAL`), `calibration_version`, `quality_status` (`VALID`/`SUSPECT`/`INVALID`), **`metric_quality_json`** (独立六指标质控映射), `quality_flags_json`；**分流唯一去重约束 `uk_session_stream_epoch_seq(session_id, source_stream, seq_epoch, seq_no)`**（迁移 `0013`），联合索引 `(session_id, recorded_at)`、`idx_reading_session_stream_time(session_id, source_stream, recorded_at)`、`(quality_status, data_source)` |
| **推演（版本化派生）** | `t_kinetics_assessment` | **LACS/ZFMs 动力学与风险模型推演表** | `id`, `reading_id` (FK `t_sensor_reading.id`), `session_id` (FK `t_monitoring_session.id`), `model_version` (如 `lacs-zfms-v1.0`), `lacs_release_rate_pct`, `zfms_pod_activity`, `zfms_sod_activity`, `wound_stage` (`INFECTION`/`INFLAMMATION`/`PROLIFERATION`/`REMODELING`), `risk_score`, `assessed_at`；联合索引 `(session_id, assessed_at)`、`(reading_id, model_version)` |
| **告警** | `t_alert` | 阈值告警与患者 SOS 事件 | `id`, `session_id` (FK `t_monitoring_session.id`), `reading_id` (FK `t_sensor_reading.id`, NULLABLE), `alert_type` (`THRESHOLD`/`SOS`/`DEVICE_QUALITY`), `severity` (`INFO`/`WARNING`/`CRITICAL`), `metric_name`, `metric_value` (`VARCHAR(64)`，SOS 紧凑摘要截断保护), `threshold_desc`, `title`, `recommendation`, `status` (`OPEN`/`ACKNOWLEDGED`/`RESOLVED`，`RESOLVED` 终态单调迁移), **`acknowledged_by_user_id`** (FK `t_user.id`), **`acknowledged_by_name`**, **`acknowledged_at`**, `created_at`, `resolved_at`；联合索引 `(session_id, status)` |
| **AI** | `t_ai_report` | 结构化 AI 诊断与愈合预测报告 | `id`, `wound_id` (FK), `session_id` (FK `t_monitoring_session.id`, NULLABLE), `wound_stage`, `infection_risk_score` (**NULLABLE**，迁移 `0003`，无动力学依据时为 `NULL` 不兜底 `15`), `predicted_healing_days`, `traditional_healing_days`, `lacs_release_advice`, `summary_md`, `charts_json`, `verification_json`, `citations_json`, `model_used`, `created_at`；联合索引 `(wound_id, created_at)` |
| **AI** | `t_ai_session` & `t_ai_message` | AI 临床助手会话与多轮消息 | `t_ai_session`: `id`, `user_id` (FK), `wound_id` (FK, NULLABLE), `title`, `created_at`, `updated_at`<br>`t_ai_message`: `id`, `ai_session_id` (FK `t_ai_session.id`), `role` (`user`/`assistant`), `content`, `verification_status` (`VerificationStatus`), `pipeline_trace_json`, `charts_json`, `verification_json`, `citations_json`, `model_used`, `created_at`；联合索引 `(ai_session_id, created_at)` |
| **文献审计** | `t_knowledge_audit_log` | 生命周期操作与旧向量清理 | `doc_id`（无外键），`operator_user_id`（SET NULL），`action`，`pending_vector_chunk_ids_json`，`vector_cleaned_at`，`created_at` |
| **知识库 (RAG)** | `t_knowledge_doc` & `t_knowledge_chunk` | **独立医学文献与纳米酶实验知识库** | `t_knowledge_doc`: `id`, `file_sha256` (UNIQUE 去重，迁移 `0005` 清理冗余单列唯一索引), `title` (`VARCHAR(512)`，`0009`), `title_zh` (`VARCHAR(512)`，辅助检索用中文标题，`0012`), `collection_name` (`VARCHAR(128)`，`0012`), `source_type` (`GUIDELINE`/`SCI_PAPER`/`PROJECT_EXP`/`SOP`), `evidence_level` (`LEVEL_1A`/`LEVEL_2`/`PRECLINICAL`), `wound_tags_json`, `year`, `doi_or_ref`, `authors_json`, `journal`, `publication_types_json`, `mesh_terms_json`, `fulltext_license`, `fulltext_source_channel` & `fulltext_source_url` (`0011`), `source_origin`, `external_id`, `pmid`, `pmcid`, `doi_normalized`, `content_scope` (`METADATA_ONLY`/`ABSTRACT_ONLY`/`FULL_TEXT`), `import_batch_id`, `is_deleted`, `deleted_at`, `deleted_by_user_id`, `deleted_by_name`, `vector_cleanup_pending`, `status` (`INDEXING`/`INDEXED`/`FAILED`), `content_version`, `updated_at`, `assertions_version`, `vector_status` (`NOT_CONFIGURED`/`PENDING`/`INDEXED`/`FAILED`), `vector_error` (`VARCHAR(512)`), `vector_indexed_at`, `created_at`<br>`t_knowledge_chunk`: `id`, `doc_id` (FK), `parent_chunk_id` (NULLABLE), `chunk_role` (`PARENT`/`CHILD`), `section_title`, `page_ref`, `content`, `supported_assertions_json`, `token_count`, `updated_at`；联合索引 `(doc_id, chunk_role)` |
| **批量导入（第十五阶段 · 迁移 `0012`）** | `t_rag_import_session` & `t_rag_import_item` | **本地大文件分片上传、MedCite 解析与持久化批导入** | `t_rag_import_session`: `uid` (PK), `owner` (FK `t_user.id`), `request_key` (幂等键，联合唯一 `(owner, request_key)`), `status` (`UPLOADING`/`PARSING`/`PREVIEW`/`QUEUED`/`RUNNING`/`COMPLETED`/`FAILED`/`CANCELLED`/`EXPIRED`), `expires_at`, `data` (JSON：来源类型、分片清单、逻辑附件池、汇总统计、入库选项)。<br>`t_rag_import_item`: `session_uid` (PK, FK `t_rag_import_session.uid`), `item_id` (PK), `status`, `data` (JSON：预览状态、冲突分类 `conflict_kind`、人工纠偏结果、入库/升级状态与渠道原因) |
| **演示生命周期（第十三阶段 · 迁移 `0010`）** | `t_demo_runtime_config` & `t_demo_patch_policy` | **模拟患者贴片自动轮换与独立演示时间表** | 同步在 `t_patient` / `t_device` / `t_patch` / `t_monitoring_session` 新增显式 `is_simulated` (`BOOLEAN NOT NULL DEFAULT 0`，仅 4 名预置模拟患者/设备/贴片/会话置 `1`，严格隔离真实临床)。<br>`t_demo_runtime_config`: `config_key` (PK, 如 `demo_auto_rotate_enabled`), `config_value`, `updated_at`。<br>`t_demo_patch_policy`: `id`, `patient_id` (FK `t_patient.id`), `wound_id` (FK `t_wound.id`, UNIQUE), `preset_key`, `default_used_hours`, `default_scenario`, `auto_rotate_enabled`, `demo_time_offset_seconds` (独立演示时间偏移量，严禁篡改 `started_at` 与历史观测), `hold_expired` (手动模拟 72h 到期停留锁), `rotation_count`, `last_rotated_at`, `updated_at` |

**告警实时推送契约**：`GET /api/v1/alerts`、`PATCH /api/v1/alerts/{id}` 的响应及 WebSocket 的 `alert` / `sos` / `alert_updated` 事件 `data` 均使用同一个 `AlertResponse` 结构（必含正整数 `id`、`wound_id`、`patient_id`、`patient_name`、`wound_site`、`session_id`、`threshold_desc` 与状态/确认字段）。实时 `alert` 必须由落库后的同一告警对象序列化，前端不得把缺少身份字段的推送当作可操作告警插入队列。

**多患者排序冻结提示**：冻结顺序与实时风险排序不一致时才显示待重排提示，数量为当前相对冻结顺序位置发生变化的患者数；仅数值刷新但排序未变（以及告警等其他 `liveTick` 来源）不得累加提示，排序恢复原样或手动重排后归零。

**关键业务不变量**：
- **单一活跃会话与并发换片约束**：同一台 `DEVICE` 同一时刻仅允许 1 个 `ACTIVE` 的 `t_monitoring_session`；同一处 `WOUND` 同一时刻最多 1 个 `ACTIVE` 会话。换贴片在单事务内按固定顺序加 `FOR UPDATE` 行锁（`t_wound → t_device → t_monitoring_session`），同步校验新 `t_patch` 满足 `status='UNUSED'` 且库存有效期未过期（`expires_at > now`）并通过条件更新原子占用，同时由 `uq_active_session_wound` / `uq_active_session_device` 及严格防 `UNKNOWN` 穿透的 `ck_session_active_flag`（迁移 `0002` + `0006`）兜底，关闭旧会话、将旧 `t_patch.status` 置为 `REPLACED`、开启新会话并写入 `t_care_event(event_type='PATCH_CHANGE')`；事务提交后立即清理已关闭旧会话的 Kalman 内存状态。
- **实测与推演分离、来源隔离与乱序保护**：`t_sensor_reading` 一经写入即为不可变观测事实（Immutable Fact），禁止因算法升级而覆盖修改；所有模型推演写入 `t_kinetics_assessment` 并附带 `model_version`，支持无损重算。`data_provenance.py` 统一区分真实临床来源（`HARDWARE_WIFI` / `HARDWARE_BLE` / `MANUAL`；测量源 `CLINICIAN_ENTRY`）与仿真演示来源（`SIMULATOR`），真实监测会话收到仿真数据时严格隔离实时 Kalman、累计释药、动力学分期、趋势样本与临床告警，同时完整保留纯仿真演示/路演模式；乱序或历史补传帧仅落库不回退最新设备状态或创面分期。
- **质控拦截、时间口径与状态机守卫**：仅 `quality_status != 'INVALID'` 的实测记录参与阈值告警触发、时间归一化 LACS 累计释药积分、Kalman 状态演进与 AI 趋势分析；当整帧判定 `quality_status == 'INVALID'` 时，原始观测与六指标独立质控标记照常落库，但**禁止整帧初始化或更新任何指标的 Kalman 内部状态**；全系统时间统一经 `to_mysql_naive` 转为 `UTC+08:00` Naive Datetime（采集时钟超前容忍 5 秒，统计窗口均限制 `<= now`）；告警严格遵循 `OPEN → ACKNOWLEDGED → RESOLVED` 单调终态迁移（幂等保留首次确认人/时间）；阈值告警按 `(创面, 来源流, 指标, 越阈方向)` 维护未解决告警周期，`OPEN/ACKNOWLEDGED` 期间重复或降级读数不得新建告警，仅严重度升级可新建更高级别告警，显式 `RESOLVED` 后保留 60 秒冷却再允许新周期；今日有效监测覆盖率按 `UTC+08:00` 自然日 24 小时桶跨当日全部会话统计。
- **RBAC 授权链路与数据库约束验证**：患者 (`PATIENT`) 访问任意 `wound_id` / `session_id` 时，服务端通过 `wound.patient_id == user.linked_patient_id` 强校验；SQLite 环境按连接强制开启 `PRAGMA foreign_keys=ON`，并通过完整 Alembic 迁移链测试验证 ORM 与数据库 Schema 一致性。

---

## 4. 核心服务模块与 AI 工程细则

### 4.1 后端目录结构 (`app/`)

```text
app/
├── main.py                         # FastAPI 入口、lifespan、托管 web/dist 静态构建产物
├── core/
│   ├── config.py                   # pydantic-settings 配置与 DB/AI 校验
│   ├── database.py                 # AsyncEngine + sessionmaker + enable_sqlite_foreign_keys (MySQL/SQLite 双支持)
│   ├── metrics.py                  # 统一指标注册表 (名称/单位/固定色/精度/临床阈值)
│   ├── security.py                 # Argon2id 密码哈希 + JWT 签发/解析 + RBAC 枚举
│   └── logging.py                  # structlog 结构化日志
├── models/
│   ├── base.py                     # DeclarativeBase + AutoBigInt + to_mysql_naive / now_mysql_naive (UTC+08:00)
│   └── entities.py                 # 21 张 ORM 表定义 (与 Alembic 0001..0013 迁移严格一致)
├── schemas/                        # Pydantic v2 请求/响应契约 (auth, telemetry, wound, rag, ai, demo)
├── api/
│   ├── deps.py                     # get_current_user, require_doctor, authorize_wound_access
│   └── routes/
│       ├── auth.py                 # 登录、注册、当前用户信息
│       ├── patients.py             # 患者档案、创面、测量记录、护理事件 CRUD、会话换片
│       ├── telemetry.py            # 遥测上报(JSON/20B Hex)、历史曲线、WebSocket、硬件仿真、SOS
│       ├── demo.py                 # 第十三阶段 DOCTOR 专属模拟贴片生命周期管理与场景重置接口
│       ├── alerts.py               # 告警列表、单调状态机确认/解除
│       ├── rag.py                  # 医学文献上传、生命周期/回收站、PubMed 检索导入、跨语言检索调试、缺失向量补建
│       └── ai.py                   # AI 管线 SSE、一键诊断报告、历史会话、状态检查
└── services/
    ├── auth_service.py             # 注册/登录/演示账号初始化
    ├── clinical_service.py         # 患者/创面/换贴片(含过期校验与 expected_active_session_id 并发幂等)/自然日小时桶覆盖率计算
    ├── demo_lifecycle_service.py   # 第十三阶段模拟贴片 72h 自动轮换、错峰配置、独立演示时间偏移、重启恢复与守护巡检
    ├── alert_service.py            # 单调告警状态机 (FOR UPDATE + 条件更新) + SOS 64字符摘要守卫
    ├── data_provenance.py          # 统一真实临床/仿真演示数据来源隔离策略
    ├── seed_service.py             # 演示数据初始化 (与在线管线共用时间积分口径)
    ├── telemetry/                  # 解耦的硬件与仿真遥测接入子系统
    │   ├── schemas.py              # RawTelemetryEnvelope / ParsedFrame / NormalizedReading
    │   ├── adapters/               # 多源传输适配器 (http / ble / mqtt预留 / simulator)
    │   │   ├── http_adapter.py     # REST API 直接上报适配器
    │   │   ├── ble_adapter.py      # 微信小程序 BLE 5.0 网关中继适配器
    │   │   ├── mqtt_adapter.py     # 可选 MQTT 订阅适配器 (预留即插即用)
    │   │   └── sim_adapter.py      # ESP32-S3 四场景答辩模拟器 (cal-mxene-v1.0 IDE耦合标定 + 3秒自动流)
    │   ├── pipeline.py             # 统一数据接入层编排器 (session_id 异步锁 + MySQL FOR UPDATE 行锁对齐 + 事务后发布 Kalman 候选态)
    │   ├── parser.py               # 协议解析 (20B 0xAA55 CRC-16 Hex & 严格 JSON 校验 422，禁止缺失值虚构填充)
    │   ├── validator.py            # 会话归属三分支 fail-closed 校验 + 离线补传区间核验 + 未来时钟拦截 + 分流幂等去重 (session_id + source_stream + seq_epoch + seq_no)
    │   ├── normalizer.py           # 标定映射 + 按 (session_id, source_stream, metric_key) LRU 隔离的无副作用 Kalman 候选滤波 + 整帧 INVALID 隔离 + 质控标记
    │   ├── persistence.py          # 不可变落库 t_sensor_reading + 仅最新时间戳更新 t_device 状态 (防乱序与仿真帧覆盖)
    │   └── consumers/              # 持久化后三路独立下游消费者
    │       ├── alert_engine.py     # 阈值告警引擎 -> 落库 t_alert (未解决告警周期去重、升级新建、来源流隔离)
    │       ├── broker.py           # WebSocket 实时消息广播
    │       └── analytics.py        # O(1) 持久化游标增量梯形 LACS 累计释药积分 (乱序/切源精准重算，断采封顶 4h) + ZFMs 推演 -> 落库 t_kinetics_assessment
    ├── rag/                        # 独立完整医学知识检索模块 (可零改造拆分为独立微服务)
    │   ├── schemas.py              # LiteratureEvidence / RetrievalResult / IngestResult / PubMed* 契约
    │   ├── ingestion.py            # PDF/MD/DOCX 解析 + 医学小数/单位断句保护 + 多键去重与严格单调升级 (METADATA_ONLY < ABSTRACT_ONLY < FULL_TEXT) + Parent-Child 分块
    │   ├── lifecycle.py            # 软删除、批量删除、回收站、恢复、永久删除与待清理向量补偿
    │   ├── bm25_index.py           # SQLite FTS5 v3 持久化 WAL 索引 (含 title_zh 辅助列) + 轻量级 1-row 探针 + jieba 医学加权 BM25
    │   ├── vector_store.py         # 共享 Qdrant 客户端 + 分批断点续建 + search_many 批量多查询向量检索
    │   ├── retriever.py            # 中英文双路去重 BM25/Dense -> RRF -> 双语 Rerank -> READ COMMITTED -> Parent 扩展
    │   ├── fulltext_fetcher.py     # 第十四阶段三渠道开放全文获取 (PMC 4s / Europe PMC 8s / Publisher OA 12s, 总预算 20s, DNS 钉住+TLS SNI 防 SSRF, Singleflight+LRU 缓存)
    │   ├── _pdf_worker.py          # 512MB 隔离独立子进程 PDF 正文提取器 (防恶意/超大 PDF 拖垮主进程)
    │   ├── medcite_parser.py       # 第十五/十八阶段流式安全 ZIP/XLSX 解析、参考文献前 DOI 提取、多维附件身份核验与五态 conflict_kind 判定
    │   ├── batch_importer.py       # 2MB 分片断点续传、预览去重、PATCH 冲突纠偏重验、延迟批建索引与重启恢复
    │   ├── jobs.py / workers.py    # 2 线程隔离执行器 + 有界异步任务队列
    │   └── pubmed_*.py             # PubMed 官方接口客户端、15s AI 检索式/跨语言自然语言转换、权威出版类型优先医学分类器、统一 PMCID 补全与异步批次导入
    └── ai/
        ├── schemas.py              # StructuredClinicalDraft / VerificationStatus / VerificationResult
        ├── intent_router.py        # 节点1: LLM 意图理解与结构化路由 (支持本地规则回退)
        ├── trend_service.py        # 分支1: 来源隔离趋势斜率 + 独立固定 24h 有效样本统计 (不受查询窗口影响)
        ├── healing_service.py      # 分支2: 未舍入 24h 跨度门禁 + ForecastStatus 四态 + 可空风险分 + LACS/ZFMs 评估
        ├── verifier.py             # 节点6: 五层防幻觉校验器 (中英文相邻指标/中文单位/裸数值/时间窗双向/空白拦截/修正后二次只读核验 + 局限提示解耦 + L5句级否定识别)
        ├── chart_builder.py        # 节点8: 基于 GroundTruth 自动生成 ECharts 图表 Spec (精准 provenance 标注)
        └── orchestrator.py         # 全管线异步编排 (SSE 启动前+流入口+落库前 (user_id, wound_id, ai_session_id) 三重归属校验 + 三路并行 + 先校验后输出 SSE + 异常 event:error 完整终止)
```

### 4.2 五层防幻觉与临床合规校验 (`verifier.py`)

为彻底消除医疗 AI 幻觉与越界建议，节点 5 要求 LLM 输出结构化草稿 `StructuredClinicalDraft`（含逐条 `claims[]`、`metric_refs[]`、`citation_ids[]`、`claim_type`），由 `verifier.py` 在服务端完成**五层校验**后才允许向前端推送正文：

| 校验层 | 校验内容 | 核心机制与不通过处置 |
| :--- | :--- | :--- |
| **1. 数值校验** | 数字、中英文单位（`°C`/`摄氏度`、`μmol/L`/`微摩尔每升`、`mmol/L`/`毫摩尔每升`、`mS/cm`/`毫西门子/厘米`、`cm²`/`平方厘米`、`%`/`百分之`、`天`）、时间窗口、统计口径与对应指标绑定 | 使用 ASCII 字母边界支持中英文相邻指标（如「创面pH为9.20」）与指标名引导裸数值，防 `ms` 遮罩误抹 `mS/cm` 且排除文献年份/设备型号/材料规格；拒绝空白与纯标点声明；双向核验结构化 `metric_refs` 与正文监测时间窗（防正文写近 12h 而引用标 48h）；核验指标归属与统计口径冲突；自动修正后对最终声明与渲染正文主体执行只读二次 L1 核验，未真实修正或残留偏差立即降级 `FAILED` |
| **2. 引用校验** | 引用角标 `[1][2]` 对应的文献是否存在 | 核验所有 `citation_ids` 必须真实存在于本次 `rag.retrieve_evidence()` 返回集合中，自动剔除越界/伪造编号 |
| **3. 证据一致性校验** | 被引文献的原文片段是否**实际支持**该条结论 | 通过中英文双语概念组（`topics_align`）比对 claim 语义方向（升高/降低/抗菌/促愈/适用创面类型）与对应 `t_knowledge_chunk` 原文及 `supported_assertions`，支持中文论断合规引用英文 PubMed 文献并拦截无关假引用；同步执行 `ABSTRACT_ONLY` / `METADATA_ONLY` 证据范围门禁（禁止题录冒充疗效结论或非全文宣称“全文证实”） |
| **4. 数据充分性校验** | 固定近 24h 独立窗口的 `VALID` 遥测数量（不受图表查询窗口影响）、未舍入 `>= 86400s` 测量跨度与来源合规性 | 愈合周期拟合需 ≥2 次间隔 ≥24h 的合规测量记录 + 近 24h ≥3 条合规 `VALID` 遥测，并显式区分 `ForecastStatus`（`ELIGIBLE` / `INSUFFICIENT_DATA` / `ZERO_AREA_PENDING_CONFIRMATION` / `NON_DECREASING_AREA`）；不满足时路由至 `INSUFFICIENT_EVIDENCE` 或降级 `PARTIAL`，且数据局限提示与 `CORRECTED` 状态解耦共存，绝不被覆盖 |
| **5. 输出范围校验** | 是否出现未经授权的确诊性诊断、处方级给药剂量或绝对化承诺 | 句级语境医疗合规红线规则引擎（区分肯定性确诊与否定/审慎免责声明如“目前不能确诊为感染”，拦截越权确诊/处方剂量/绝对化承诺；对 `PATIENT` 角色额外收束为居家护理与及时就医/SOS 提示） |

**六态 `VerificationStatus(StrEnum)` 与输出路由策略**：

```python
class VerificationStatus(StrEnum):
    PASSED = "passed"                               # 五层全通过 -> 输出已校验正文
    PARTIAL = "partial"                             # 核心通过、部分维度证据有限 -> 输出正文 + 显式局限说明
    CORRECTED = "corrected"                         # 轻微偏差已安全修正(单位/无效引用) -> 输出修正后正文 + 修正明细
    FAILED = "failed"                               # 严重冲突或触碰医疗红线(重试1次仍不过) -> 退回确定性「受限事实摘要」
    INSUFFICIENT_EVIDENCE = "insufficient_evidence" # 第4层数据充分性不足 -> 明确提示无法判断并列出缺失数据
    UNVERIFIED = "unverified"                       # 校验器内部异常/超时 -> 显式安全降级标识，绝不伪装为 PASSED
```

**失败分类与校验阶段耗时边界**：五层校验均为进程内纯确定性检查，不调用 LLM、网络或数据库。首轮校验因 `FORMAT_ERROR` / `NUMERIC_BINDING` 失败时，不再等待在线 Repair Retry，直接以同一 GroundTruth 生成确定性本地草稿并完整重跑五层校验（仍记录 `engine_used` / `fallback_reason`）；`CITATION_ERROR` / `CLINICAL_SCOPE` 保留最多 1 次在线静默修复，该次调用受独立 `AI_REPAIR_TIMEOUT_SECONDS`（默认 8 秒，且不超过 `AI_TIMEOUT_SECONDS`）约束，超时或再次失败则按既有规则回退本地确定性引擎或受限事实摘要，绝不跳过五层门禁。

### 4.2.1 独立医学 RAG 模块设计 (`app/services/rag/`)

迁移 `0008_rag_doc_lifecycle` 将 is_deleted、deleted_at、deleted_by_user_id、deleted_by_name、vector_cleanup_pending 与索引状态分离。仅检索在库且 INDEXED 的文献。API 与 AI 分支使用独立检索会话，在 MySQL 上以 READ COMMITTED 开启检索事务，确保重排后的分块复查可见期间已提交的删除及升级。回收站保留分块，无自动清空。永久删除级联清理分块，空间由存储引擎复用。SQLite 文献及分块 ID 单调分配，避免历史引用和向量补偿误指。历史报告和消息只在响应中标记来源移除。
第 17 张表 `t_knowledge_audit_log` 保存操作人、文献快照和待清理向量 ID，doc_id 无外键。离线导入依次匹配 SHA-256、pmid、(source_origin, external_id)、pmcid 和 doi_normalized。pmid 与 external_id 允许 NULL。source_origin 支持 LOCAL_UPLOAD、SEED_BUILTIN、PUBMED_API、EXTERNAL_IMPORT，import_batch_id 标记批次。content_scope 支持 METADATA_ONLY、ABSTRACT_ONLY、FULL_TEXT。仅在库摘要可原位升级全文。

迁移 `0009_pubmed_academic_metadata` 保留 17 张表，标题扩至 512 字符，增加作者、期刊、出版类型、MeSH 和全文许可。FTS5 快照 v2 随旧索引自动重建。独立 `pubmed_query`、`pubmed_client`、`pubmed_classifier`、`pubmed_importer` 模块提供医学词典与可选 AI 转换、NCBI 限速访问、精准医学语境分类建议及批次导入。仅医生主动检索或导入时访问外部服务，不传病历上下文。仅 PMC OAI 明确开放许可的正文可作全文，否则降级到摘要或题录。题录不能支持疗效判断，L4 对实际引用标注范围。`RagJobs` 共享并发额度，内存保留最近 200 批，重启后依赖持久化题录和多键去重重新提交。

- **PubMed 检索式稳定性与精准分类（第十一阶段专项加固）**：
  - AI 检索式转换使用独立配置 `PUBMED_AI_TRANSLATE_TIMEOUT_SECONDS=15.0`（不改动其他 AI 模块超时），`temperature=0.0`，瞬时错误最多重试 1 次（`0.5s` 退避），严格校验单行 ASCII PubMed 语法并输出脱敏 `structlog`。
  - 通过向后兼容字段 `fallback_reason` 明确区分 `ai_timeout` / `ai_service_error` / `ai_invalid_response` / `dictionary_uncovered`；仅缓存成功非空结果（LRU 256）；发送隐私校验后的完整原始查询以保留数字/分型、英文术语、词序与布尔关系，提示词禁止将高/低血糖等非同义概念做 OR 扩展。
  - `pubmed_classifier.py` 采用带词边界与完整医学语境规则（如 `DRUG_RESISTANT` 仅匹配细菌/抗菌药物耐药，避免误标 `insulin resistance`；`POST_OP_SSI` 排除裸词 `postoperative`；`LACS` / `ZFMs` 排除 `FLACS` / `lacunar stroke` / `ZFM1`）。
- **中英文跨语言混合检索（第十二阶段）**：
  - 复用 `pubmed_query.py` 只读 `_TERMS` 词典、`_PRIVATE` 隐私防火墙与 15s AI 转换设施，新增 `translate_retrieval_query()` 将中文/中英混合查询转换为**纯自然语言英文关键词**（严禁 `[Mesh]`/`[tiab]`/布尔运算符进入本地索引，纯英文零 AI 调用，成功结果独立 LRU 256 缓存，隐私查询阻断一切外发请求）。
  - `retriever.py` 提供 `retrieve_evidence_detailed()`（`retrieve_evidence()` 直接委托保持兼容）：中英文双路 BM25 与批量单次 Embedding `vector_store.search_many()` 双路 Dense 均在通道内按 `chunk_id` 去重取最高分后再执行标准 RRF 融合与单次双语 Rerank（`f"{query} ({english_query})"`），消除重复分块与评分失真，并如实回传 `original_query` / `translated_query` / `translation_source` / `cross_lingual` / `recall_sources` 与真实 `mode`；AI 临床决策分支无缝复用。
- **三渠道开放全文智能获取与可信入库（第十四 & 第十八阶段 · 迁移 `0011`）**：
  - 结构化识别主体开放许可（标准 Creative Commons 许可链接与 `license-type`），精准区分文章主体 CC 许可与第三方素材免责声明，同时严格保留版权限制、许可冲突与未知许可拦截（`license_blocked` 阻断跨渠道绕过）。
  - 三渠道有序获取（不接入 Unpaywall）：**PMC（4s）** → **Europe PMC（8s 按需）** → **出版商开放全文（12s 按需，DOI/LinkOut 通用元数据发现 + DNS 钉住与 TLS SNI 防 SSRF + 512MB 隔离 `_pdf_worker.py` 子进程解析，总预算 20s）**；支持 Singleflight 去重、含正文 LRU 缓存复用与失败原因码精细区分（网络超时/限流/不可用/许可失败/解析失败/正文不完整），绝不静默降级。
  - 搜索、异步全文核验（`POST /api/v1/rag/pubmed/verify-fulltext`）与正式入库共用 `_enrich_pmcid()` 补全逻辑；前端严格展示三态全文状态（`VERIFIED` 已验证可获取全文 / `UNVERIFIED` 存在全文链接待验证 / `ABSTRACT_ONLY` 仅摘要可用，无摘要且无全文沿用 `METADATA_ONLY` 题录提示）及三种入库模式（`PREFER_FULLTEXT` / `FULLTEXT_ONLY` / `ABSTRACT_ONLY`）。
  - `pubmed_classifier.py` 采用权威 `publication_types` / `mesh_terms` 优先 + 叙述语境防误提升守卫（区分研究自身设计与讨论对象，防止“回顾性指南依从性分析”被误升至 `CLINICAL_GUIDELINE / LEVEL_1A`），PubMed 与 MedCite 批量导入共用。
- **本地批量导入、MedCite 智能解析与严格单调升级（第十五 & 第十八阶段 · 迁移 `0012`）**：
  - 复用统一本地上传入口自动路由单篇（PDF/MD/DOCX）与批量（多 PDF / ZIP 纯 PDF / MedCite ZIP(Excel+PDF) / 纯 Excel 清单）；采用 2MB 分片断点续传、流式解压（拦截路径穿越、符号链接、压缩炸弹、嵌套压缩包、宏、外部链接与 XXE），不导入个人笔记与私有链接。
  - `t_knowledge_doc` 新增 `title_zh` 与 `collection_name`，FTS5 升级至 **v3** 纳入 `title_zh` 辅助中英文混合检索（原始英文正文仍为医学引用唯一依据）；批量导入延迟至批次收尾统一同步 FTS5 并分批构建向量索引，支持后台任务进度、取消、失败重试与服务重启恢复。
  - **严格单调完整度升级**：统一定义 `METADATA_ONLY(0) < ABSTRACT_ONLY(1) < FULL_TEXT(2)`，打通 PubMed、单文件上传（返回 `upgradable` + 二次确认 `allow_content_upgrade=true`）与 MedCite 批量导入的 `METADATA_ONLY → ABSTRACT_ONLY/FULL_TEXT` 与 `ABSTRACT_ONLY → FULL_TEXT` 升级路径；禁止平级或降级覆盖，升级保留原 `doc.id` 与人工维护元数据并同步重建分块、BM25 与向量索引，失败自动回滚保留原内容。
  - **MedCite 身份核验与冲突处置**：`probe_pdf` 优先 PDF 元数据并在参考文献之前截断提取 DOI（防误抓参考文献 DOI）；明确区分 `NONE` / `WEAK_MATCH` / `MISSING_IDENTITY` / `IDENTITY_CONFLICT` / `CORRUPT_ATTACHMENT`，硬冲突（`identity_conflict=True`）禁止仅勾选确认直接入库，提供 `PATCH /api/v1/rag/batch-imports/sessions/{uid}/items/{item_id}` 支持纠偏、采用附件身份、解除错附件或改绑包内附件并实时重验去重，单篇冲突默认跳过不阻塞同批其他文献。


- **对外统一契约**：仅暴露 `ingest_document(file, metadata)`、`retrieve_evidence(query, wound_type, top_k)` 与缺失向量修复接口 `reindex_missing_vectors()`，与 `ai/orchestrator.py`、`ai/verifier.py` 彻底解耦，后续可零改造拆分为独立微服务。
- **医学分句、轻量级版本探针与零误召回**：
  - 分句与断言提取严格保护医学小数、百分比、数值区间与单位（如 `86.3%`、`22.2 mmol/L`、`pH 6.5–7.0`），应用启动时按 assertions_version 分批修复过期断言。
  - `t_knowledge_doc` 维护 `content_version`（ORM `before_flush` 自动递增）与 `updated_at`；每次检索以单条 SQL 聚合文献版本和 CHILD 索引元数据。SQLite 触发器维护文献版本，MySQL 以分块 DATETIME(6) 自动更新时间捕获带外修改。按文献差集分批同步本地 SQLite FTS5 索引（RAG_BM25_INDEX_PATH，WAL），由 jieba 分词并对有限候选做医学加权。索引含完整论文，按源库权限保护并为每个源库配置独立路径。
  - BM25 无正分命中直接返回空列表（绝不返回 0.05 兜底候选再归一化成虚假高分），并使用单调绝对相关性映射。
- **双模式检索（在线混合 + 离线降级 + 向量自愈）**：
  - **Hybrid 模式**：Qdrant 向量检索与 `jieba` 中文医学 BM25 各取最多 40 个候选，取 **ID 并集进行 RRF 倒数排名融合**（融合前批量回表核验两个通道的有效 `CHILD` + `INDEXED` 状态，丢弃过期/删除条目；BM25 无命中时不阻断有效 Dense 结果）→ 可选 `gte-rerank` 精排最多 16 个候选，执行相关性拒答阈值 (`RERANK_REFUSAL_THRESHOLD`) → 扩展至 `PARENT` 分块提供完整上下文。
  - **独立向量状态与幂等修复**：`t_knowledge_doc` 独立记录 `vector_status`（`NOT_CONFIGURED` / `PENDING` / `INDEXED` / `FAILED`）、`vector_error` 与 `vector_indexed_at`；Embedding/Qdrant 写入失败时 BM25 始终保持可用，重复上传相同 SHA-256 文献或调用 `POST /api/v1/rag/vectors/reindex` 可幂等补建缺失向量。
  - **部署与资源隔离**：进程内复用 Qdrant 客户端。单进程可用嵌入式目录，多进程请统一配置独立服务 `QDRANT_URL` 和可选密钥 `QDRANT_API_KEY`。新建服务端集合时 `QDRANT_ON_DISK` 与 `QDRANT_QUANTIZATION_ENABLED` 默认开启。解析、FTS5 与同步向量操作共用 `RAG_MAX_WORKER_THREADS`（默认 2）线程池。单文件上限 `RAG_MAX_UPLOAD_BYTES`（默认 20 MiB）。
  - **分批与恢复**：`EMBEDDING_BATCH_SIZE`、`EMBEDDING_MAX_BATCH_CHARS`、`EMBEDDING_MAX_CONCURRENCY`、`EMBEDDING_MAX_RETRIES` 默认分别为 32、24000、2、3。每批按 CHILD ID 写入，网络等待前释放导入事务。普通补建跳过已有点，切换模型或刷新已有点须使用 force。每进程最多接纳 8 个未完成任务，同时运行 2 个，队列满时返回 429。任务队列与最近 500 个完成记录仅在本进程内，重启后按文献状态及已有向量恢复进度，未完成任务需重新提交。
  - **BM25-Only 离线兜底**：未配置 Embedding Key 或比赛现场断网时，自动无缝切换纯本地 `jieba` BM25 + 纳米酶/创面术语加权检索，零外网依赖。
- **预置核心权威语料**：系统初始化自动入库 ZFMs 纳米酶稳定性/抗菌促愈实验数据、4% LACS 三响应释药动力学数据、IWGDF 糖尿病足溃疡指南、术后切口感染 (SSI) 防控共识与压疮护理规范。

### 4.3 LACS 三响应给药 & ZFMs 双酶量化模型 (`analytics.py` & `healing_service.py`)

严格基于申报书第 3.1–3.2 节实验数据建模：
- **LACS (4% 接枝率) 24h 累计释药率与时间积分模型**：
  - 基准生理态（pH 6.5–7.0, ROS < 50 μmol/L, 血糖 ~5.5 mmol/L）→ 等效 24h 缓释率约 **25%–28%**。
  - pH 异常偏移（慢性感染高碱 pH 7.5–8.5 或急性酸化 pH < 6.0）、ROS 升高（100–500 μmol/L）、高糖应激（10–22.2 mmol/L）三因子耦合 → 爆发释药最高达 **86.3%**（约正常生理态 3 倍）。
  - **时间归一化 $O(1)$ 增量累计释药积分（第十六阶段 · 迁移 `0013`）**：按相邻有效观测实际时间差 `delta_hours / 24` 做梯形积分（单段断采上限 `DEFAULT_MAX_INTEGRATION_GAP_HOURS = 4.0h`，防止长断采虚增与高频采样帧数依赖）。正常顺序帧基于 `t_monitoring_session` 持久化的 4 个积分游标字段以 $O(1)$ 增量推进（避免 72h 86,400 帧产生 $O(N^2)$ 全量扫描），乱序补传或仿真→真机切换时自动执行确定性校准重算，服务重启无缝恢复，换片后新会话独立归零；在线管线与 `seed_service.py` 共用同一积分公式，MySQL 事务内按固定锁顺序（`t_wound → t_device → t_monitoring_session`）加 `FOR UPDATE` 行锁防并发丢增量。
- **ZFMs 纳米酶双酶活性平衡**：
  - 感染/高 ROS 期 → 激活类过氧化物酶 (**POD**) 催化产 ·OH 广谱杀菌（对 MRSA / ESBL 大肠杆菌杀菌率 ≥98%）。
  - 增殖/修复期 → 发挥类超氧化物歧化酶 (**SOD**) 清除过量 ROS（实验数据参考清除率 63.9%）、促进 VEGF-α 上调与成纤维细胞迁移 (+50%)；**注意**：实验/文献中报告的愈合周期缩短比例仅作标明出处的科研参考展示，个体患者预后预测须基于其真实测量序列并经独立临床验证，不直接套用固定比例。

### 4.4 真实硬件原理图对齐与遥测帧协议（基于嘉立创 EDA V1.0 原理图）

为保障软件平台与硬件组 PCB（`Schematic1 V1.0`）无缝直连，后端遥测与仿真器严格按真实芯片和 `J3 (HDR1X10)` 电极接口建模：

1. **硬件芯片与采集通道映射**：
   - **主控**：`ESP32-S3` (`U1`)，SPI 驱动 `AD5940BCBZ-RL7` (`U2`，`AFE_IRQ` 中断触发)，I2C 读取 `MAX17048G+T10` (`U7`) 电量计，GPIO 控制双路 `TMUX1108PWR` (`U8/U9`) 8:1 模拟复用开关。
   - **传感通道（`J3` 10-pin 接口）**：
     - `EL_WE_G / EL_CE_G` → 经 `TMUX1108` 切换至 `AD5940 SE0/CE0`，安培法采集葡萄糖电流 (`nA`)。
     - `EL_WE_R / EL_CE_R` → 经 `TMUX1108` 切换至 `AD5940 SE0/CE0`，差分脉冲伏安法 (DPV) 采集 ROS 氧化峰电流 (`nA`)。
     - `EL_WE_PH` → 经 **`OPA377AIDBVR` (`U10`) 高阻单位增益缓冲** 直连 `AD5940 AIN0`，采集 pH 开路电位 (`mV`)。
     - `EL_IDE_A / EL_IDE_B` → 经 `TMUX1108` 切换至 `AD5940` 测叉指电极 (IDE) 渗出液阻抗 (`Ω`)，同步解算 **电导率 (`mS/cm`)** 与 **创面渗出液湿润度 (%)**。
     - `EL_RE` → 经 `R13 (100Ω)` 接入 `AFE_RE0` 共享参比电极。
   - **温度与电源**：
     - 温度由 `NCP18XH103F03RB` (`RT1`, 10k NTC) + `R9 (10k)` 分压接入 `ESP32 NTC_ADC`，经 Steinhart-Hart 公式解算（修正为真实 NTC 测温方案）。
     - 电量由 `MAX17048` 上报精准 `battery_pct (%)` 与 `battery_mv (mV)`；充电状态由 `TP4056` (`U3`) 的 `CHRG_SIG / STDBY_SIG` 直接反映；模拟/数字供电采用独立双 LDO（`ME6211` `+3V3` 与低噪声 `LP5907` `+3V3A`）。

2. **解耦后的硬件接入流水线 (`app/services/telemetry/`)**：

   ```mermaid
   flowchart LR
       HTTP["HTTP 上报"] --> GW["统一数据接入层\n(pipeline.py)"]
       MQTT["MQTT (预留)"] --> GW
       BLE["BLE 网关 (小程序)"] --> GW
       SIM["ESP32 模拟器"] --> GW

       GW --> PARSE["协议解析\n(parser.py: 20B Hex/CRC16 & JSON)"]
       PARSE --> VAL["数据校验、补传归属与幂等去重\n(validator.py: session_id/captured_at + seq_epoch + seq_no)"]
       VAL --> NORM["标准化、会话级 Kalman 候选滤波与质控\n(normalizer.py: (session_id, metric_key) + 整帧 INVALID 隔离)"]
       NORM --> DB["数据库事务持久化与提交\n(persistence.py: 不可变写入 t_sensor_reading + commit 后发布 Kalman 状态)"]

       DB --> C1["告警引擎\n(consumers/alert_engine.py，事务内落库)"]
       DB --> C2["实时消息广播\n(consumers/broker.py -> WS，提交后锁外执行，失败不回滚)"]
       DB --> C3["统计分析与动力学推演\n(consumers/analytics.py -> t_kinetics_assessment，历史补传隔离实时态)"]
   ```

3. **紧凑型十六进制透传帧定义 (`parser.py`)**：
   - 单帧严格对应 `AD5940` 轮询 `TMUX1108` 一轮扫描与 `MAX17048/NTC` 采样结果（固定字节序，总长 20 Bytes）：
     ```text
     [Header: 0xAA 0x55 (2B)] | [SeqNo (2B)] | [pH_OCP_mV (int16, 2B)] | [Glucose_nA (int16, 2B)] |
     [ROS_DPV_nA (int16, 2B)] | [IDE_Impedance_Ohm (uint16, 2B)] | [NTC_Temp_0.01C (int16, 2B)] |
     [Battery_SOC_Pct (uint8, 1B)] | [Battery_mV (uint16, 2B)] | [Chrg_Mux_Flags (uint8, 1B)] |
     [CRC16-MODBUS (uint16, 2B)]   --> 总长 20 Bytes
     ```
   - **分流幂等防重与离线补传归属保护**：迁移 `0004` 将历史记录归入第 0 代，迁移 `0013` 新增 `source_stream`（`CLINICAL` / `SIMULATOR`）并将唯一约束升级为 `uk_session_stream_epoch_seq(session_id, source_stream, seq_epoch, seq_no)`，彻底隔离模拟帧与真机帧的序号与代次空间。优先采用信封或 JSON 中的 `boot_epoch`，缺省时在会话锁和数据库行锁内按采集时间、16 位回绕与重启特征复核代次。遥测信封同时支持显式 `session_id` 与原始采集时间 `captured_at`（统一为 UTC+08:00 无时区时间，采集时钟允许超前 5 秒，统计窗口截止服务器当前时间），当设备更换贴片开启新会话后收到旧会话离线缓存帧，按会话时间区间严格归属至原历史会话（无法确定归属时 fail-closed 拒绝），且历史补传仅落库不覆盖实时设备状态或污染当前会话的在线 Kalman 状态。
   - **Kalman 分流会话级隔离与事务一致性（第十六阶段）**：`DeviceKalmanBank` 以 `(session_id, source_stream, metric_key)` 为键维护 LRU 状态（彻底防止模拟帧先到初始化或污染真实硬件会话的滤波状态），换贴片事务提交后清理已关闭旧会话状态；单帧在 `session_id` 级细粒度异步锁内以无副作用候选态（Candidate）完成计算，**仅在数据库 `commit` 成功后发布正式状态**，任何落库/动力学/告警异常回滚或协程取消均自动丢弃候选态，确保内存滤波状态与数据库持久化事实严格一致。

### 4.5 模拟患者长期运行与智能贴片生命周期管理（第十三阶段 · 迁移 `0010`）

为解决长期运行下预置模拟患者贴片 72h 归零问题，同时绝对保证真实临床数据不受影响，采用以下隔离机制：
- **显式模拟隔离（`is_simulated`）**：`t_patient` / `t_device` / `t_patch` / `t_monitoring_session` 仅 4 名预置模拟患者（`PT-2026-101..104`）、对应设备/贴片与会话置 `is_simulated=True`，真实患者/硬件/耗材默认 `False`，严禁对非模拟上下文触发自动换片、进度覆写或场景重置。
- **四名预置模拟患者错峰初始配置**：陈建国 `48h/24h`、张明远 `66h/6h`、周秀兰 `14h/58h`、李婉清 `32h/40h`；仅用于首次初始化与演示重置，服务重启不覆盖已持久化进度。
- **独立演示时间机制**：通过 `t_demo_patch_policy.demo_time_offset_seconds` 计算模拟会话权威已用/剩余秒数，快捷调整进度（`0/12/36/60/71/72h`）绝不篡改 `session.started_at`、历史 `t_sensor_reading.recorded_at` 或动力学记录；手动模拟到期置 `hold_expired=True` 暂留 `0h / 已到期` 态便于现场演示。
- **复用换片事务、多 worker 防重与长停机恢复**：自动轮换与重置均复用 `create_monitoring_session()`（带 `expected_active_session_id` 锁内乐观核验防多 worker 与手动换片并发重复），关闭旧会话、旧贴片置 `REPLACED`、生成唯一编号模拟贴片 `PATCH-SIM-...`、新建 `ACTIVE` 会话（剩余 72h、累计 LACS 归零、清理旧会话 Kalman 状态）、写入注明模拟自动换片的 `PATCH_CHANGE` 事件，并广播 WebSocket `session_updated` 事件驱动五端同步刷新。长停机后启动恢复仅轮换 **1 次**，保留停机数据缺口，不伪造历史观测或中间贴片。
- **统一五端 4 态视觉规范**：服务端在 `MonitoringSessionResponse` 返回权威 `remaining_seconds` 与 `patch_lifecycle_status`（`>24h` 正常使用绿 / `6–24h` 即将到期橙 / `>0且<6h` 临近到期红 / `0h` 已到期红），`<1h` 展示分钟防提前显示 `0h`，贴片 72h 周期与医嘱换药计划保持独立。

---

## 5. 核心 API 契约清单

| 分组 | 方法与路径 | 角色权限 | 说明 |
| :--- | :--- | :--- | :--- |
| **认证** | `POST /api/v1/auth/register` | 公开 | 注册医护或患者账号 (Argon2id) |
| | `POST /api/v1/auth/login` | 公开 | 登录返回 JWT + 用户角色与绑定患者 ID |
| | `GET /api/v1/auth/me` | 登录用户 | 获取当前登录态与角色信息 |
| **患者与创面** | `GET /api/v1/patients` | `DOCTOR` (全部) / `PATIENT` (仅本人) | 获取授权患者列表及其下属创面与活跃监测会话摘要 |
| | `POST /api/v1/patients` | `DOCTOR` | 新增患者档案 |
| | `POST /api/v1/patients/{id}/wounds` | `DOCTOR` | 为患者新增创面记录 (`t_wound`) |
| | `GET /api/v1/wounds/{wound_id}/measurements` | 授权用户 | 查询指定创面的宏观测量随访序列 |
| | `POST /api/v1/wounds/{wound_id}/measurements` | `DOCTOR` | 录入换药/随访创面测量数据 |
| | `GET /api/v1/wounds/{wound_id}/care-events` | 授权用户 | 查询创面护理与干预事件（叠加至 ECharts 时间轴） |
| | `POST /api/v1/wounds/{wound_id}/care-events` | `DOCTOR` / `PATIENT` (自报症状) | 记录清创、换药、医嘱或患者自报症状 |
| **设备/贴片/会话** | `GET /api/v1/devices` & `GET /api/v1/patches` | `DOCTOR` | 查看主控板状态与贴片库存/批次追溯 |
| | `POST /api/v1/monitoring-sessions` | `DOCTOR` | 开启新监测会话（绑定 `wound_id + device_id + patch_id`，自动结束旧会话、记 `PATCH_CHANGE` 事件并回传权威贴片生命周期字段） |
| **演示生命周期（第十三阶段）** | `GET /api/v1/demo/patch-lifecycle` | `DOCTOR` | 获取全局自动换片开关与 4 名模拟患者贴片实时生命周期概览（`PATIENT` 403） |
| | `PATCH /api/v1/demo/patch-lifecycle/settings` & `/patients/{wound_id}` | `DOCTOR` | 持久化更新全局或单名模拟患者自动换片开关 |
| | `POST /api/v1/demo/patch-lifecycle/patients/{wound_id}/rotate` & `/progress` | `DOCTOR` | 立即模拟换片或按独立演示时间偏移调整进度（`0–72h`，支持 `hold_expired` 停留到期态） |
| | `POST /api/v1/demo/patch-lifecycle/reset` | `DOCTOR` | 重置单名或全部预置模拟患者至错峰默认演示场景（保留历史记录、不影响真实患者与知识库） |
| **遥测与仿真** | `POST /api/v1/telemetry/ingest` | `DOCTOR` / 设备 Token | 按 `device_uid` + 可选 `session_id` / `captured_at` 核验归属会话 -> 解析 JSON/20B Hex CRC-16 帧 -> 会话级候选 Kalman 滤波 -> 落库/动力学/告警事务提交后发布滤波态 -> WS 广播 |
| | `GET /api/v1/wounds/{wound_id}/sessions` | 授权用户 | 列出指定创面的全部监测会话（`ACTIVE` + `CLOSED`，附 `patch_sn`、`device_uid` 与累计释药率），支撑只读历史会话切换与会话级数据隔离（第十六阶段） |
| | `GET /api/v1/wounds/{wound_id}/readings` | 授权用户 | 获取指定创面（或指定 `session_id`）五维历史曲线与 LACS/ZFMs 动力学序列（默认按 `resolve_telemetry_context` 隔离真实会话中的模拟帧） |
| | `POST /api/v1/simulator/inject` | `DOCTOR` | 一键注入 4 种答辩场景或自定义五维滑块数据 |
| | `POST /api/v1/simulator/stream` | `DOCTOR` | 开启/关闭后台 3 秒自动流式仿真推送 |
| | `POST /api/v1/wounds/{wound_id}/sos` | `PATIENT` (本人) / `DOCTOR` | 患者端一键呼救 -> 写入活跃会话 CRITICAL 告警 & `SOS_RESPONSE` 事件 -> 实时 WS 推送医护大屏 |
| | `WS /api/v1/ws/telemetry?token=...` | 登录用户 | 实时订阅授权创面的遥测帧、告警与 SOS 事件 |
| **告警** | `GET /api/v1/alerts` | 授权用户 | 查询活跃/历史告警列表 |
| | `PATCH /api/v1/alerts/{id}` | `DOCTOR` | 确认 (`ACKNOWLEDGED`) 或解除 (`RESOLVED`) 告警 |
| **PubMed** | `POST /api/v1/rag/pubmed/translate-query` | DOCTOR | 预览检索式（15s 独立超时 + 4 类 `fallback_reason` + 隐私防火墙） |
| | `POST /api/v1/rag/pubmed/search` | DOCTOR | 远程检索、统一 PMCID 补全、权威类型优先分类建议及本地匹配（含 `UPGRADABLE_ABSTRACT`/`UPGRADABLE_METADATA`） |
| | `POST /api/v1/rag/pubmed/verify-fulltext` | DOCTOR | 异步核验开放全文可用性（每批最多 20 篇，支持 `PMC_ONLY` / `ALL_CHANNELS` 策略） |
| | `POST /api/v1/rag/pubmed/import` | DOCTOR | 复核后导入（支持 `PREFER_FULLTEXT` / `FULLTEXT_ONLY` / `ABSTRACT_ONLY` 三模式），每批最多 50 篇 |
| | `GET /api/v1/rag/pubmed/import-jobs/{job_id}` | DOCTOR | 批次进度、实际入库范围、成功渠道与降级/失败原因 |
| | `POST /api/v1/rag/pubmed/import-jobs/{job_id}/retry` | DOCTOR | 重试失败或可重试跳过项 |
| **本地批量导入（第十五/十八阶段）** | `POST /api/v1/rag/batch-imports/sessions` & `GET` | DOCTOR | 创建/列出 MedCite ZIP / 多 PDF / Excel 清单批导入会话（幂等键与限额保护） |
| | `PUT /api/v1/rag/batch-imports/sessions/{uid}/chunks/{index}` & `POST .../finalize` | DOCTOR | 2MB 分片断点续传（SHA-256 校验）与流式解压解析、身份核验、预览生成 |
| | `PATCH /api/v1/rag/batch-imports/sessions/{uid}/items/{item_id}` | DOCTOR | 预览态纠偏文献身份、采用附件身份、解除错附件或改绑包内附件并实时重验去重 |
| | `POST /api/v1/rag/batch-imports/sessions/{uid}/{submit,cancel,retry}` | DOCTOR | 提交后台批导入（强制阻断硬冲突项且不阻塞同批其他条目）、取消或失败重试 |
| **知识库 (RAG)** | `GET /api/v1/rag/documents` | 登录用户 | 查看医学文献与实验报告知识库列表及文本/向量双维度索引状态 (`status` / `vector_status`) |
| | `GET /api/v1/rag/documents/trash` | DOCTOR | 回收站分页。两个列表支持 q、source_origin、content_scope、import_batch_id、page、page_size，在库列表省略 page 返回数组 |
| | `DELETE /api/v1/rag/documents/{doc_id}` | DOCTOR | 移入回收站 |
| | `POST /api/v1/rag/documents/batch-delete` | DOCTOR | 每批最多 200 篇 |
| | `POST /api/v1/rag/documents/{doc_id}/restore` | DOCTOR | 恢复并补建向量 |
| | `DELETE /api/v1/rag/documents/{doc_id}/permanent` | DOCTOR | 仅回收站可永久删除，否则 409 |
| | `POST /api/v1/rag/vectors/cleanup` | DOCTOR | 重试向量清理 |
| | `POST /api/v1/rag/documents` | `DOCTOR` | 上传 PDF/MD/DOCX 文献 -> 多键去重（可升级但未授权时返回 `upgradable=true` 供确认，携带 `allow_content_upgrade=true` 执行严格单调升级并保留人工元数据）-> Parent-Child 分块与混合索引入库。默认同步返回 201，表单或查询参数 `async_mode=true` 返回 202，文件超限返回 413 |
| | `GET /api/v1/rag/jobs/{job_id}` | `DOCTOR` | 上传或向量修复指定 async_mode=true 时返回 202 和 job_id，可按 ID 查询阶段及脱敏进度 |
| | `GET /api/v1/rag/documents/{doc_id}/progress` | `DOCTOR` | 查询文本与向量索引状态和分块进度 |
| | `POST /api/v1/rag/search` | `DOCTOR` | 独立调试中英文跨语言混合检索效果（返回真实 `mode`、`original_query`、`translated_query`、`translation_source`、`cross_lingual`、`recall_sources`、原文片段与绝对相关性分数） |
| | `POST /api/v1/rag/vectors/reindex` | `DOCTOR` | 幂等补建 `vector_status != 'INDEXED'` 文献的缺失向量索引（离线未配置 Embedding 时安全跳过）。请求体支持 `doc_id`、`force`、`async_mode` |
| **AI 决策** | `GET /api/v1/ai/status` | 登录用户 | 返回 LLM 与 RAG 检索模式状态（在线混合 / 本地离线降级） |
| | `GET /api/v1/ai/sessions` | 登录用户 | 获取当前用户的历史 AI 会话列表 (`t_ai_session`)；支持可选 `wound_id` 参数（经 `authorize_wound_access` 鉴权后按创面严格过滤） |
| | `DELETE /api/v1/ai/sessions/{ai_session_id}` | 登录用户（仅会话所有者） | 永久删除本人指定 AI 会话及其全部消息（单事务，缺失或非本人统一 404）；不影响其他会话及正式 AI 报告 |
| | `POST /api/v1/ai/chat/stream` | 授权用户 | **Verify-Before-Emit SSE 接口**（携带 `wound_id` 与可选 `ai_session_id > 0`），SSE 启动前强制核验 `(user_id, wound_id, ai_session_id)` 三元归属（不存在/非本人 404，跨创面或历史空创面 409），流入口与持久化阶段再次双保险校验；LLM 等待期每 3s 发送 `: keepalive` 心跳防断流，严格按序推送：`stage` → `verification` → `verified_chunk` → `charts` → `citations` → `done`；任一环节失败发送 `error` 终止事件并回收后台任务，严禁伪装完成 |
| | `POST /api/v1/ai/reports/{wound_id}` | `DOCTOR` | 常规完整在线生成并持久化经过五层校验的结构化 AI 临床诊断与愈合预测报告 |
| | `POST /api/v1/ai/reports/{wound_id}/archive` | `DOCTOR`（仅源会话所有者） | 快速归档：优先复用该回答落库时预准备并通过五层校验的完整正式报告快照；专项回答由同次运行 GroundTruth 本地确定性合成完整报告并独立校验，不直接把专项文本冒充正式报告；无快照旧消息以完整确定性意图 + 本地 BM25 + 本地确定性草稿快速生成并五层校验，不调用在线意图/草稿 LLM。会话归属、创面、角色、核验状态全部校验，缺失/越权 404、不可归档 409，同一源消息重复归档幂等 |
| | `GET /api/v1/ai/reports/{wound_id}` | 授权用户 | 查看指定创面的历史 AI 诊断报告列表 |
| | `DELETE /api/v1/ai/reports/{wound_id}/{report_id}` | `DOCTOR` | 永久删除指定创面下一份已归档 AI 报告；校验路径创面与报告归属，缺失/跨创面统一 404；仅删除 `t_ai_report`，不改动源会话消息及其他报告 |

**演示管理概览加载边界**：公共 `GET /api/v1/demo/patch-lifecycle` 的 `ai_readiness` 只汇总判定所需字段（遥测有效/近 24h 计数、最新有效时间、允许来源的随访测量、最新有效动力学与证据可用性），通过 `app/services/demo_readiness.py` 轻量 SQL 查询构造摘要后仍交给共享 `evaluate_wound_readiness()` 判定，不再加载图表序列与完整动力学历史；`test_demo_readiness_parity.py` 对完整分析器与轻量路径逐字段差分。后台自动换片监控与仅需生命周期的内部目标查询必须调用 `include_readiness=False`，不得每 30 秒重算 AI 就绪度。前端弹窗仅在打开/账号变化时加载一次，不依赖会话数组；变更接口已返回最新概览，操作后直接采用响应，仅显式“刷新核对”再发起 GET。

---

## 6. 前端视觉设计与信息架构 (`web/`)

前端基于 **React 19 + Vite + TypeScript + Tailwind CSS + shadcn/ui + ECharts 5 + Framer Motion + React Bits (精选微交互) + Lucide + Zustand** 打造，详细像素级视觉与交互规范见独立文档 **[FRONTEND_DESIGN.md](FRONTEND_DESIGN.md)**；生产环境通过 `npm run build` 输出至 `web/dist/` 由 FastAPI 统一托管。

### 6.1 四大板块信息架构

```mermaid
flowchart TD
    ROOT["微酶智护可视化平台\n(JWT + RBAC 路由守卫)"] --> M1["1. 医护工作台 (DOCTOR)"]
    ROOT --> M2["2. 患者移动端 (PATIENT / 医护可预览)"]
    ROOT --> M3["3. 智能贴片数字孪生 (DOCTOR)"]
    ROOT --> M4["4. 可视化大屏 (DOCTOR / 全屏路演)"]

    M1 --> M1A["多患者监测\n(卡片/列表双视图 / 排序冻结防误点 / 实时分诊队列)"]
    M1 --> M1B["创面详情\n(主图优先 / 侧栏设备·模型·AI切换 / 底部4-Tab按需展开)"]
    M1 --> M1C["AI 分析中心\n(Verify-Before-Emit 进度条 / 六态校验 / 文献抽屉 / RAG管理)"]

    M2 --> M2A["健康概览\n(今日监测覆盖率环 / 面积较基线变化 / 独立换药安排 / SOS全状态闭环)"]
    M2 --> M2B["护理记录\n(换药/医嘱时间轴 / 患者自报症状)"]
    M2 --> M2C["AI 护理助手\n(RBAC本人隔离 / 第5层患者安全红线)"]

    M3 --> M3A["贴片结构展示\n(科研级5层材质2.5D SVG / 连续分解 / 标签开关 / 6步讲解)"]
    M3 --> M3B["传感器信号链路\n(J3电极 -> TMUX1108/OPA377 -> AD5940 -> 20B Hex -> Kalman)"]
    M3 --> M3C["硬件仿真控制\n(4大答辩场景 / 五维滑块 / 3s自动流 / 十六进制帧终端)"]

    M4 --> M4A["左侧 25% · 微环境监测\n(六项独立单位与质控 / 设备与电池状态)"]
    M4 --> M4B["中央 50% · 贴片主角\n(五层数字孪生 + 硬件信号链路光带)"]
    M4 --> M4C["右侧 25% & 底部 5-Tab 舞台\n(AI六态流程 / 趋势·实验·对比·AI·信号链路切换)"]
```

### 6.2 视觉设计系统（Design Tokens）

- **主平台（医护工作台 / 患者移动端 / 智能贴片数字孪生）—— 明亮「生物绿白」医疗临床风**：
  - 临床画布：`#F4F9F7`（微润浅薄荷白） / 纯白卡片 `#FFFFFF`（`1px solid #E2EFEA` + 柔和扩散阴影 `0 6px 24px rgba(15, 41, 34, 0.05)`）
  - 主品牌翡翠绿：`#059669`（主交互）/ `#10B981`（生物活性高亮）/ `#ECFDF5`（柔光底色）
  - 临床青蓝：`#0EA5A4`（传感器数据与图表辅色）
  - 语义告警色：正常 `#059669` / 预警 `#D97706` / 高危红警 `#DC2626`
  - 深墨文字：`#0F2922`（标题）/ `#47635B`（次级说明）；所有传感器与风险数值强制启用 `font-variant-numeric: tabular-nums` 防跳动。
- **「可视化大屏」专属双主题切换（16:9 零滚动条 + 一键全屏）**：
  - **明亮学术屏**：延续生物绿白高对比排版，适合明亮教室/白墙投影。
  - **深翠路演屏**：暗夜翡翠基底 (`#071A16` / `#0D2822` 玻璃卡片 + `#34D399` / `#2DD4BF` 霓虹生物光效)，适合大礼堂 LED 屏路演。

### 6.3 标志性核心组件与交互细节

1. **科研插图级 2.5D 分层贴片数字孪生 (`PatchExplodedView.tsx`)**：
   - 采用科研期刊插图级定制轴测矢量 SVG + Framer Motion，赋予 5 层独立物理材质表达（`Parylene` 薄膜反光 / `PCB` 深绿沉金与真实元器件轮廓 / `MXene` 柔性电极纹理 / `LACS` 青色网状凝胶 / `ZFMs` 多孔纳米颗粒与局部放大示意），配备 **连续分解滑块、4 项结构标签开关与 6 步方向键技术讲解模式**。
2. **传感器信号全链路动画 (`SignalChainView.tsx`)**：
   - 直观呈现 `J3 电极 → TMUX1108/OPA377 → AD5940 原始电化学量 (mV / nA / Ω) → 20B 十六进制 CRC-16 帧 → Kalman 滤波前后对比曲线 → 五维物理量 & quality_status 质控徽章`。
3. **AI 管线实时点亮条 & 校验溯源 (`AiPipelineTracker.tsx` + `CitationDrawer.tsx`)**：
   - 严格匹配 Verify-Before-Emit SSE：等待期实时点亮 `意图理解 → 三路并行(监测趋势 / 愈合预测 / 独立RAG) → 证据汇总 → 结构化草稿 → 五层校验 → 裁决输出`。
   - 每条 AI 回复携带 **六态 `VerificationStatus` 徽章**（点击展开五层校验逐项明细）、**内嵌交互式 ECharts 图表**、以及点击 `[1][2]` 角标滑出的 **RAG 文献原文高亮溯源抽屉**。
4. **患者移动端微信小程序风视图 (`PatientMobileShell.tsx`)**：
   - 患者账号登录后全屏响应式展示，医护视角支持桌面端手机仿真边框预览；提供今日有效监测覆盖率圆环、创面面积较基线变化（注明测量日期）、今日监测摘要、贴片使用时长与医护换药安排独立卡片、护理记录时间轴、以及含失败重试与医护已确认回执的 **一键 SOS 全状态闭环**。

### 6.4 前端工程目录规划（按业务域划分：`web/src/`）

```text
web/src/
├── main.tsx & App.tsx              # 路由与 RBAC 守卫 (DOCTOR / PATIENT)
├── styles/tokens.css               # Medora OS 生物绿白 & 深翠路演双主题 CSS Variables
├── config/metrics.ts               # 全局统一指标注册表 (名称/单位/固定色/精度/阈值/坐标轴组，零硬编码)
├── lib/telemetrySelectors.ts       # 会话级遥测与 data_provenance 选择器 (实时会话 vs 历史会话隔离，全站 6 视图共享)
├── stores/                         # Zustand 状态管理 (authStore, telemetryStore 含 readingsBySession/kineticsBySession, uiStore)
├── api/                            # 强类型 REST / SSE / WebSocket 客户端 (与 Pydantic 1:1 对齐)
├── components/                     # 跨业务域通用基础层
│   ├── ui/                         # shadcn/ui 基础无障碍组件原语
│   ├── brand/                      # 三大品牌视觉元素 (NanozymeLatticeBg, PatchLogoMark/Loader, BiosignalWave)
│   ├── shared/                     # DataProvenanceBadge (8态), EChartCard, WoundRoute (URL强绑定), ClinicalDataStatus (fail-closed)
│   └── layout/                     # 侧边栏、顶部患者/创面切换器、WS 状态呼吸灯
├── features/                       # 按业务域划分的核心功能模块
│   ├── patients/                   # 患者列表、创面档案、创面测量(保零校验)与护理事件弹窗、useClinicalSave (服务端确认写入)
│   ├── monitoring/                 # 多患者卡片/列表+排序冻结、五维 KPI、主图优先趋势与独立事件轨道
│   ├── alerts/                     # 实时分诊队列、告警确认/解除、患者 7 态 SOS 闭环组件
│   ├── ai/                         # AiPipelineTracker (完成后自动收起)、useWoundAiStream (按woundId+generationRef隔离)、创面级历史会话、6态校验徽章、CitationDrawer、PubMed 三态开放全文导入、MedCite 批量导入与冲突核验、统一本地上传与升级确认
│   ├── digital-twin/               # 科研级5层2.5D SVG、连续分解/标签开关/6步讲解、信号链路、Hex终端
│   └── showcase/                   # 16:9 25/50/25 路演大屏与底部 5-Tab 切换舞台
└── pages/                          # 轻量路由入口页 (组合 features/ 模块)
```

---

## 7. 代码审核标准（Code Review Gate）与上线清单

### 7.1 代码审核检查项
- **安全与 RBAC**：所有涉及 `patient_id` / `wound_id` 的路由与 AI 管线分支必须通过 `authorize_wound_access()` 校验，禁止患者越权查询其他患者数据或调用医护仿真/向量重建接口；密码强制 Argon2id，密钥严禁硬编码。
- **AI 防幻觉、会话隔离与韧性**：LLM 调用必须设超时与异常捕获；无 `AI_API_KEY` 或网络中断时必须无感降级本地引擎；所有输出必须经过 `verifier.py` 五层校验（含中英文相邻指标、中文单位规范化、裸数值、空白拒绝、正文时间窗双向核验与修正后二次只读复核）；AI 会话强制校验 `(user_id, wound_id, ai_session_id)` 三元归属（SSE 启动前 `404`/`409` + 流入口 + 持久化双保险）；无动力学依据时 `infection_risk_score` 保持 `NULL`；SSE 异常分支必须发送 `error` 终止事件并清理异步任务，绝不输出未校验正文或伪装 `done`。
- **硬件协议、分流隔离、时间契约与遥测一致性**：CRC-16/MODBUS 校验失败或 JSON 缺字段/类型错误统一返回 HTTP 422（禁止缺失值虚构填充）；全链路时间统一 `UTC+08:00` Naive（超前 >5s 拒绝，统计窗口上界 `<= now`）；离线补传按 `session_id` + `captured_at` 归属核验且 fail-closed，乱序帧不覆盖最新设备/分期状态；Kalman 滤波状态与去重索引均按 `source_stream`（`CLINICAL`/`SIMULATOR`）彻底隔离（`(session_id, source_stream, metric_key)` 与 `uk_session_stream_epoch_seq`）、整帧 `INVALID` 零污染、DB `commit` 后发布候选态；LACS 累计释药采用 $O(1)$ 持久化游标增量梯形积分（乱序/切源精准重算，断采封顶 4h）且与换贴片保持一致的 `FOR UPDATE` 锁顺序。
- **数据库约束与双环境验证**：Alembic 迁移链 `0001`–`0013` 严格与 ORM（21 张业务表）一致（严禁修改已执行迁移），无冗余单列唯一索引；SQLite 测试与离线运行强制开启 `PRAGMA foreign_keys=ON`；明确区分 SQLite 可验证约束与 MySQL 8.4 专属特性（strict mode 长度截断、跨连接 InnoDB 行锁）。
- **前端临床上下文、会话隔离与写入安全**：创面上下文由 URL 强绑定（`WoundRoute`，刷新禁止静默回退至首个病例）；全站遥测与动力学展示统一通过 `telemetrySelectors.ts` 绑定当前活跃会话或只读历史会话；AI 对话/流式请求与 `aiSessionId` 按 `(userId, woundId)` 强隔离并配单调 `generationRef` + `AbortController` 防切页竞态覆盖；后端拉取失败严格 fail-closed（禁止自动回退内置 Mock 假数据）；测量/护理/换片/告警/仿真等所有临床写入须经服务端确认后更新状态并显式反馈失败，且合法零值（`0 cm² / 0 mm / 0%`）不得被默认值覆盖。
- **前后端契约一致**：TypeScript 接口与后端 Pydantic Schema 严格一一对应，`tsc --noEmit`、`ruff check`、`mypy --config-file pyproject.toml app`、`pytest` 全绿。

### 7.2 上线部署架构
1. **单服务统一托管（生产云端与比赛演示）**：
   - 前端执行 `npm run build` 生成 `web/dist/`；
   - FastAPI 挂载 `/assets` 并对非 `/api` 路由回退返回 `web/dist/index.html`（SPA History 路由支持）；
   - 云端执行 `uv run alembic upgrade head` 同步 `weimei_db` 最新迁移（当前最新迁移头 `0013_telemetry_isolation_lacs`）→ 由 `systemd` 托管 `uvicorn app.main:app --host 127.0.0.1 --port 8003`；
   - 宿主机 **Caddy**（`/etc/caddy/Caddyfile`）统一提供 HTTPS 反向代理，并对 `/api/v1/ai/chat/stream` 排除 gzip/zstd 压缩并设置 `flush_interval -1`（或等效 Nginx `proxy_buffering off;`）保障 SSE 与 WebSocket 零缓冲。
2. **比赛答辩断网容灾**：
   - 若现场 WiFi 无法连接云端 MySQL 或外网 LLM，仅需将 `.env` 中 `DB_BACKEND=sqlite` 并清空 `AI_API_KEY`，10 秒内即可以完整本地模式无损演示全部功能。
