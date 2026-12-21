# 微酶智护 (`weimei-zhihu`)

> **2026 国创赛高教主赛道 · 新医科**  
> **微酶智护——在生理微环境下能响应给药的可视化高稳定性 ZFMs 纳米酶智能促愈贴片**  
> 五维微环境实时可视化监测平台 + 可验证三路并行 AI 临床决策系统

---

## 核心架构亮点

1. **真实硬件原理图对齐 & 分流隔离解耦遥测流水线 (`app/services/telemetry/`)**
   - 严格对齐团队嘉立创 EDA 原理图（`ESP32-S3 + AD5940BCBZ-RL7 + 双 TMUX1108 + OPA377 + 10k NTC + MAX17048 + TP4056`）与 20 字节 `0xAA55` CRC-16 十六进制透传帧。
   - 采用「`HTTP / MQTT(预留) / BLE 网关 / 模拟器` → 统一接入层 → 协议解析 → `(session_id, source_stream, seq_epoch, seq_no)` 分流幂等去重 → 分流独立 Kalman 滤波质控 → 不可变落库 → 告警 / WebSocket 广播 / $O(1)$ 增量梯形 LACS 动力学推演三路扇出」解耦架构，彻底隔离真实硬件与仿真帧。
2. **临床科研级领域模型 (`weimei_db` — 21 张核心业务表，Alembic `0001`–`0013`)**
   - 采用 `患者 → 创面 → 监测会话（创面 + 可复用主控板 + 一次性贴片三元绑定）` 模型，完美契合主控板与 8 元/片 MXene/ZFMs/LACS 水凝胶贴片分离设计。
   - 严格遵循 **实测与推演物理分离**（不可变 `t_sensor_reading` vs 版本化 `t_kinetics_assessment`）、**全链路数据溯源和质控门禁**（`data_source`、`source_stream`、`calibration_version`、`quality_status`）以及 **真实临床与模拟演示上下文隔离**（`is_simulated`、独立演示时间偏移与 72h 自动轮换）。
3. **Verify-Before-Emit AI 临床决策管线 + 五层防幻觉校验 (`app/services/ai/`)**
   - 强制校验 `(user_id, wound_id, ai_session_id)` 三元会话归属，防止跨创面对话串会话；三路并行编排（授权监测趋势分析 / 创面测量与 LACS+ZFMs 愈合预测 / 独立跨语言医学 RAG 文献检索）→ 结构化结果汇总 → 服务端生成 `StructuredClinicalDraft` 草稿 → **五层校验**（中英文相邻指标/中文单位/裸数值/时间窗双向/空白拒绝与修正后只读二次核验 / 引用存在性 / 中英双语证据一致性与摘要/题录范围门禁 / 数据充分性 / 医疗输出范围红线）→ **六态 `VerificationStatus` 裁决**后才推送已校验正文与 ECharts 图表。
4. **独立跨语言医学知识 RAG、三渠道 PubMed 与 MedCite 批量导入 (`app/services/rag/`)**
   - 复用统一本地上传入口支持单篇 PDF/MD/DOCX、多篇 PDF、ZIP 文献包、MedCite 导出包（Excel+PDF）与 Excel 清单的 2MB 分片断点续传、流式安全解压、参考文献前 DOI 提取、五态身份冲突核验与人工纠偏重验；统一支持 `METADATA_ONLY < ABSTRACT_ONLY < FULL_TEXT` 严格单调升级与软删/回收站/恢复/永久删除全生命周期管理。
   - 集成 NCBI PubMed 官方检索、统一 PMCID 补全、权威出版类型优先分类建议、三渠道开放全文智能获取（PMC 4s / Europe PMC 8s / 出版商 OA 12s，总预算 20s，DNS 钉住防 SSRF + 子进程隔离 PDF 解析）、三入库模式与三态全文状态。
   - 采用本地 WAL **SQLite FTS5 v3**（含 `title_zh` 辅助列）持久化增量索引（已通过千篇完整论文压测）+ 可选 Qdrant 混合检索，支持 **中英文跨语言自然语言转换与双路去重融合**，断网或无 Embedding Key 时自动无缝降级为离线 `BM25-Only` 检索。
5. **四大板块高颜值医疗可视化前端 (`web/`)**
   - 基于 **React 19 + Vite + TypeScript + Tailwind CSS + shadcn/ui + ECharts 5 + Framer Motion + React Bits + Zustand**，融合 Medora OS 临床美学、三套专属品牌视觉元素（微酶晶格 / 五层贴片轮廓 / 生物信号曲线）与全局统一 8 态 `DataProvenanceBadge` 数据溯源标识，严格 RBAC 分权覆盖 4 大核心板块：
     - **医护工作台**：多患者监测（卡片/列表双视图 + 实时排序冻结防误点）/ 创面详情（主图优先 + 右侧 `设备/模型/AI` 切换栏 + 底部 4-Tab 按需展开 + 独立护理事件轨道）/ AI 分析中心（Verify-Before-Emit 实时进度条 + 六态一致性检查徽章 + Perplexity 风格来源卡片与原文抽屉 + RAG 管理）
     - **患者移动端**：OneWound 风格居家健康概览（今日有效监测覆盖率环 / 创面面积较基线变化 / 独立换药安排）/ 护理记录 / 受限安全 AI 护理助手 / 完整 7 态 **一键 SOS 紧急呼救闭环**
     - **智能贴片数字孪生**：Wyrelane + Oura 风格科研插图级 5 层材质 2.5D 轴测 SVG（配连续分解滑块 / 4 项结构标签开关 / 6 步方向键技术讲解模式）/ 真实 PCB 传感器信号链路动画 / ESP32-S3 四场景与质控故障仿真控制
     - **国创赛可视化大屏**：16:9 零滚动条 `25% 监测 | 50% 贴片 C 位主角 | 25% AI 流程 + 底部 5 态答辩切换舞台`，支持 **「明亮学术屏 / 深翠路演屏」** 一键切换，遵循医疗级 ECharts 规范（断点显式展示、原始折线默认不抹平尖峰、固定指标色表与红绿告警解耦）。
   - 生产构建 (`web/dist/`) 由 FastAPI 单服务统一托管上线。

---

## 文档导航

- [ARCHITECTURE.md](ARCHITECTURE.md)：完整后端、数据库（21 表 ER 模型与迁移链 `0001`–`0013`）、硬件分流协议、独立跨语言 RAG/PubMed/MedCite、模拟贴片生命周期与 AI 决策管线工程架构说明书
- [FRONTEND_DESIGN.md](FRONTEND_DESIGN.md)：前端视觉与交互设计方案（设计参考体系、Medora OS Design Tokens、三大品牌视觉元素、8 态 `DataProvenanceBadge`、四大板块逐页交互蓝图与审核门禁）
- [AGENTS.md](AGENTS.md)：项目工程规范、子系统硬约束与代码审核门禁（供团队成员与 AI 编程助手遵循）
- [docs/RAG_CAPACITY_BENCHMARK.md](docs/RAG_CAPACITY_BENCHMARK.md)：1,000 篇完整论文离线容量与资源压测报告

---

## 快速开始

### 1. 安装后端依赖

```powershell
cd d:\new\weimei-zhihu
uv sync
```

### 2. 配置环境变量并初始化数据库

复制 `.env.example` 为 `.env`：
- **云端 MySQL 8.4 模式（主用）**：设置 `DB_BACKEND=mysql` 并填入 `DB_HOST / DB_PORT / DB_USER / DB_PASSWORD`（目标库固定为 `weimei_db`）。
- **答辩现场离线容灾模式**：设置 `DB_BACKEND=sqlite` 并留空 `AI_API_KEY` / `EMBEDDING_API_KEY`，10 秒内零外网依赖启动完整功能。

执行 Alembic 迁移：

```powershell
uv run alembic upgrade head
```

### 3. 启动后端服务

```powershell
# 启动 FastAPI（默认端口 8003，Swagger 文档访问 http://127.0.0.1:8003/docs）
uv run uvicorn app.main:app --reload --port 8003
```

### 4. 开发与构建前端 (`web/`)

```powershell
cd d:\new\weimei-zhihu\web
npm install
# 开发模式（热更新）
npm run dev
# 生产构建（输出至 web/dist，由 FastAPI 统一托管上线）
npm run build
```

---

## 质量校验与审核门禁

```powershell
# 后端代码风格、格式化、类型检查与离线单元测试
uv run ruff check .
uv run ruff format --check .
uv run mypy --config-file pyproject.toml app
uv run pytest tests/unit -q

# 前端类型检查与生产构建验证
cd d:\new\weimei-zhihu\web
npx tsc --noEmit
npm run build
```
