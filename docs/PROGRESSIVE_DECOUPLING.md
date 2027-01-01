# 微酶智护渐进式解耦方案

**决策：保留单体部署，先消除前端反向依赖，再拆分高频变更的业务模块。** 不改数据库结构、接口协议或页面设计，不引入微服务、消息中间件或第二套状态管理框架。每个阶段都能独立合并、验证和回退。

第一步只做一件事：给账号切换补上回归验证，再让 HTTP 客户端不再直接读取 Zustand。不要在同一个改动里重写 WebSocket、调整页面或修改 AI 规则。

## 1. 现状与判断依据

基线：`ae6932b`，已包含 `2740029` 的共享契约下沉、遥测来源分类解耦及两次复杂度重构。以下为仓库根目录、默认配置、按语言分别执行 Archify 静态检查的结果。

| 范围 | 分析文件 | 错误 | 警告 | 提示 | 包级依赖环 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Python | 99 | 0 | 34 | 56 | 0 |
| TypeScript | 66 | 0 | 34 | 37 | 1 组 |

两端均无解析错误，但默认 `warning` 门禁因已有警告返回非零。静态分析使用两层目录分组，不覆盖跨语言调用，也不能证明运行时一定存在循环初始化。不要以移动目录或降低规则阈值代替解耦。

- **已完成，不重复改造**：后端 `models / schemas / services` 包级环已消除；`create_monitoring_session` 圈复杂度 65 → 13，`_check_layer1_numeric` 63 → 7。
- **前端主要风险**：`api / stores / lib / components / features` 五个目录形成一个强连通分量。既有运行时反向引用，也有仅类型引用。仅拆分大文件不会消除这个环。
- **后端主要风险**：普通报告和流式对话各自组织取证、生成和校验。改一条路径容易漏掉另一条。文件大小是排查线索，不是拆分的唯一理由。

约束以 [架构说明](../ARCHITECTURE.md)、[前端设计](../FRONTEND_DESIGN.md) 和 [项目检查规范](../AGENTS.md) 为准。本方案列出的新模块名是建议，不代表已经创建。

## 2. 目标依赖方向

| 模块 | 可以依赖 | 不应反向依赖 |
| --- | --- | --- |
| 前端应用入口、路由与布局 | 业务功能、状态、认证适配器 | 不作为底层工具的依赖 |
| 业务页面与 Hooks | 公共组件、选择器、状态动作 | 其他页面的内部实现 |
| 状态与领域 API | 状态动作调用 API；API 依赖传输接口和共享类型 | API 直接导入 Store、组件或路由 |
| 共享类型、纯函数 | 其他无副作用的基础定义 | 业务组件、浏览器会话、网络请求 |
| 后端路由与服务 | 路由调用服务；服务使用模型、契约和基础设施 | 模型和公共契约导入服务实现 |

## 3. 分阶段实施

按 A → B → C → D 推进前端。E 可以并行调查，但必须先于 F 完成。每个阶段允许拆成多个小 PR；同一 PR 不同时改拆分边界和业务规则。

### A · 先切断前端反向依赖（优先级最高）

1. **A1：隔离认证读取。** [HTTP 客户端](../web/src/api/client.ts) 在请求发出时保存账号快照，响应后校验账号是否变化。[API 服务](../web/src/api/service.ts) 还读取令牌和医护角色。由应用入口装配只读认证适配器，提供令牌、角色与会话标识。已有调用签名先保留，替换所有直接读取，含 SSE 和上传路径。
2. **A2：迁移纯类型。** 将 `AuthUser`、`UserRole` 从 [认证 Store](../web/src/stores/authStore.ts) 移到无运行时依赖的类型模块，将 `ProvenanceKind` 从 [来源徽章](../web/src/components/shared/DataProvenanceBadge.tsx) 移出。更新 [映射器](../web/src/api/mappers.ts)、[格式化函数](../web/src/lib/formatters.ts) 和 [遥测选择器](../web/src/lib/telemetrySelectors.ts)；旧路径按需仅重导出类型。
3. **A3：分开布局和通用组件。** [医护布局](../web/src/components/layout/ClinicianLayout.tsx) 组合了模拟流开关与实时分诊队列。由路由层组合这些业务组件，或通过插槽传入；不要让通用组件反向引用 `features`。

**验收**：`api` 不再导入 `stores`，`lib` 不再从 UI 获取业务类型，通用组件不导入业务功能；原五目录依赖环消失且未变成更小的环。退出、换账号以及同一账号重新登录后，旧请求和旧连接都不能写回数据。服务端 JWT、角色和创面授权仍是最终权限边界。

**回退**：分别回退 A1、A2、A3 对应的提交，保留账号隔离测试。若需恢复旧客户端，必须同时恢复原账号快照检查。

### B · 按领域拆分前端 API

[service.ts](../web/src/api/service.ts) 当前 1,560 行。保留其作为兼容导出入口，依次迁出认证、临床与监测、演示管理、AI 会话及报告、知识库与批量导入。每次只迁一个领域。

- 共享请求、错误解析和认证读取放在传输层；领域代码不得从兼容入口反向导入。
- 普通 JSON、文件上传、SSE 分开处理。保留请求头、取消信号、超时、流式事件顺序及原有错误语义。
- **验收与回退**：对照迁移前后的 URL、方法、参数、响应映射及失败行为。旧调用点无需同时修改；出现差异时只回退该领域的迁移及导出。

### C · 拆分创面详情页，先分数据再分视图

[WoundDetailView.tsx](../web/src/features/monitoring/WoundDetailView.tsx) 中 `WoundDetail` 当前 1,465 行、圈复杂度 138。先提取会话选择、数据筛选和图表配置，再分出实时指标、历史曲线、测量记录、护理事件、AI 报告及弹窗。页面只负责组合和交互协调。

**验收**：覆盖无读数、刚换片、查看已关闭会话、实时推送到达、切换创面五种情形。上方实时区只绑定当前活动会话，历史只读；保留数据来源标识、独立单位、异常提示和图表降采样。按相同数据与窗口尺寸对比前后页面。每次仅回退一个面板或 Hook。

### D · 拆分实时状态，保留一个一致性边界

[telemetryStore.ts](../web/src/stores/telemetryStore.ts) 当前 1,364 行。保留单一 Zustand Store 及 `useTelemetryStore` 对外接口，不直接拆成多个独立 Store。

1. 先提取纯函数：读数去重、会话合并、来源过滤、倒计时计算。用同一批事件按不同顺序重放，对比最终状态。
2. 再分离 WebSocket 连接、消息解码与状态更新。旧连接迟到的消息、重复帧、乱序快照不能覆盖新会话。
3. 最后按实时读数、历史会话、告警与 SOS、临床记录、AI 报告组织内部状态与动作。换片和账号切换仍由一个动作协调更新，不能逐块暴露混合状态。

**验收与回退**：验证 HTTP 与 WebSocket 先后到达、切换账号时历史请求未结束、换片后旧帧到达、SOS 重复送达及排序冻结。若出现串号、历史污染实时区或倒计时回退，立即回退当前拆分，不以刷新页面替代修复。

### E · 稳定 AI 行为基线（F 的前置条件）

此前全量测试中，[16 问矩阵用例](../tests/unit/test_phase21_demo_maintenance_matrix.py) 曾出现 13/16 可用，涉及 pH 最新值 7.06 与均值 7.05 的统计口径冲突；旧版也出现过，另一次独立运行通过。尚不能据此确定根因。

- 固定测试时钟、模拟输入及证据快照，分别保留生成草稿、结构化引用和校验明细，定位差异最早出现在哪一步。
- 建立最新值与均值相近、多指标同值、单位别名、时间窗冲突和摘要未登记数值的对照用例。
- **验收与回退**：同一输入重复执行结果一致，保留原有可用率断言和失败降级规则。如确认业务缺陷，单独修复并评审；不得在重构中放宽容差、跳过检查或靠重跑转绿。

### F · 收敛 AI 执行路径，再按职责拆服务

1. [AI 编排器](../app/services/ai/orchestrator.py) 当前 2,128 行。先提取两条路径共用的证据聚合、草稿生成和有界修复步骤，再分离会话持久化与报告归档。保留 `execute_verified_pipeline` 和 `stream_verified_chat_sse` 入口。普通报告的本地生成选项、SSE 的心跳与取消清理各自保留。
2. [校验器](../app/services/ai/verifier.py) 当前 2,352 行。先按遥测、创面测量、动力学等事实来源拆分 `_resolve_metric_fact`，再按五层职责迁出实现。保留统一入口、错误顺序、修正记录和最终只读二次核验。
3. **验收与回退**：固定相同的输入、证据和执行选项，对比状态、纠正内容、正文、引用及持久化结果。进度可以先发，未校验草稿不得外发；保存成功后才发送 `done`。每次仅切换一个入口的内部实现，出现差异即回退，不双写会话或报告。

### 暂不拆分的边界

- [监测会话事务](../app/services/clinical_service.py)：保留创面 → 设备 → 活动会话的加锁顺序，以及耗材认领、旧会话关闭、新会话建立和护理事件的原子性。患者、测量、护理查询可等实际变更需要再独立。
- [遥测流水线](../app/services/telemetry/pipeline.py)：保留真实与模拟分流、去重和提交后广播；不把事务内的写入改造成多个异步服务。
- 继续使用 FastAPI 单体、MySQL 主库与 SQLite 离线方案。若以后出现独立扩容或部署需求，再依据实测瓶颈评估进程拆分。

## 4. 每个 PR 怎么验收

### 4.1 先留证据，再改代码

在仓库根目录运行。按实际安装位置设置 `$archify`，前端使用 `ts`，后端使用 `py`；跨端变更分别运行。每次新建输出目录，避免覆盖上一份证据。

```powershell
$archify = Join-Path $HOME ".dsh/skills/archify/bin/archify.mjs"
$lang = "ts"
$run = Join-Path $env:TEMP ("weimei-" + $lang + "-" + [guid]::NewGuid().ToString("N"))
git status --short
git rev-parse HEAD
node $archify code-analysis check . --language $lang --out "$run/before" --json
```

在相同 PowerShell 会话中完成改动后运行：

```powershell
node $archify code-analysis check . --language $lang --compare "$run/before/findings.json" --out "$run/after" --json
git diff --check
git diff --stat
git status --short
```

先看 `review.comparison.comparable` 是否为 `true`，再核对目标发现、`new` 和解析错误。默认门禁会因存量警告退出 1，应检查具体发现，不把非零结果写成通过。若配置、分组或解析覆盖发生变化，先解释差异并恢复可比基线。函数或文件改名导致旧编号消失时，要核对新位置是否仍有同类问题。不要提交带源码摘录的原始诊断目录。

### 4.2 回归验证

```powershell
# 前端：在仓库根目录执行，依赖已安装
Push-Location web
npm run typecheck
npm run test:monitor-order
npm run build
Pop-Location

# 后端：在仓库根目录执行
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run mypy --config-file pyproject.toml app
uv run pytest tests/unit -q
```

- 开发时先执行受影响范围的验证，交付前执行全量检查。已有 [排序测试](../web/tests/monitorOrder.test.mjs) 只验证排序计数，不能代替账号隔离、历史切换或 WebSocket 重放测试。前端新增纯函数优先补自动化测试；暂不能自动化的场景记录操作、预期和实际结果。
- AI 优先运行 [数值精度](../tests/unit/test_ai_verifier_precision.py)、[声明绑定](../tests/unit/test_ai_claim_binding.py)、[SSE 与取消](../tests/unit/test_ai_windows_healing_and_sse.py) 及矩阵用例。会话变更优先运行 [并发锁顺序](../tests/unit/test_telemetry_concurrency_locking.py) 和 [模拟轮换](../tests/unit/test_demo_patch_lifecycle.py)。SQLite 和 MySQL 方言编译检查不能替代真实 InnoDB 多连接验证。
- 此前全仓格式检查有 3 个历史差异。以每个 PR 开始时的检查结果为准；任何未通过或未执行项都列出原因，不能顺手格式化无关文件。

### 4.3 合并清单

- [ ] 只改一个职责边界；列出调用方、兼容入口和明确不变的行为。
- [ ] 新旧对照可复现；授权、数据来源、实时与历史隔离及失败路径均按受影响范围验证。
- [ ] Archify 对比可比，无新增依赖环；改动范围无新增发现。新提取函数以圈复杂度小于 15、嵌套小于 5 为目标，不为降分拆出没有业务含义的函数。
- [ ] 记录各项命令、实际结果、遗留问题及责任范围；阻断项未解决时不进入依赖它的下一阶段。
- [ ] 可独立回退本次提交，无需回滚数据库或恢复旧数据。兼容导出只有在仓库内调用方完成迁移并确认外部依赖后才删除。
