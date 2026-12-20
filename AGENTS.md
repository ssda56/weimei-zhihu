# AGENTS.md

Standing operating orders and code-review gates for AI coding assistants and contributors working on `weimei-zhihu` (微酶智护). Keep changes scoped, preserve unrelated work, and align strictly with:

- [README.md](README.md): project overview, setup, offline fallback mode, and verification commands.
- [ARCHITECTURE.md](ARCHITECTURE.md): authoritative blueprint covering the `weimei_db` ER model (17 live clinical/RAG tables + 2 Phase 13 demo lifecycle tables = 19 tables, Alembic `0001`–`0010`), real PCB schematic hardware protocol, decoupled telemetry pipeline, independent cross-lingual RAG + PubMed module, Verify-Before-Emit 5-layer AI verifier, simulated patch lifecycle management, API contracts, and deployment runbook.
- [FRONTEND_DESIGN.md](FRONTEND_DESIGN.md): pixel-level frontend design spec covering Medora OS design tokens, 3 brand visual motifs, 8-state global `DataProvenanceBadge`, anti-overload RPM dual views + sort freezing, full SOS state machine, 2.5D Digital Twin, and 16:9 Roadshow Big Screen.

## Before Editing

1. Run `git status --short` and preserve unrelated working-tree changes.
2. Read the owning module and the relevant section of [ARCHITECTURE.md](ARCHITECTURE.md) before modifying code.
3. Never introduce schema, API, or AI-pipeline changes that contradict `ARCHITECTURE.md` without updating `ARCHITECTURE.md` first.

## Local Environment Baseline

- **Host OS & Shell**: Windows with PowerShell 7 (`pwsh.exe`) as primary shell and Windows PowerShell 5.1 as fallback. Write verification commands as standalone lines without POSIX-only syntax (`export`, `rm -rf`, `cat <<'EOF'`).
- **Python & `uv`**: Target Python `3.12` (`requires-python = ">=3.12,<3.13"`). Always invoke Python tools via `uv run ...` rather than bare `python`, `py`, or `pip`.
- **Frontend (`web/`)**: React 19 + Vite + TypeScript + Tailwind CSS + ECharts 5 + Framer Motion + Lucide + Zustand. Production builds (`web/dist/`) are served directly by FastAPI for single-service deployment.
- **Database Policy**: Primary runtime targets Cloud MySQL 8.4 LTS (`weimei_db` via `asyncmy` + Alembic migrations `0001`–`0010`, `UTC+08:00` naive datetimes). Keep `DB_BACKEND=sqlite` (`aiosqlite` with per-connection `PRAGMA foreign_keys=ON` via `enable_sqlite_foreign_keys()`) working as a first-class competition offline fallback and for in-memory `pytest` unit tests. Keep Alembic revision IDs `<= 32` chars (`alembic_version.version_num VARCHAR(32)`) and avoid MySQL-unsupported defaults (e.g., `TEXT NOT NULL DEFAULT ''`) or MySQL `CREATE TRIGGER` (prefer `ON UPDATE CURRENT_TIMESTAMP(6)`).

## Core Rules

- **Database isolation**: ONLY target `weimei_db` when `DB_BACKEND=mysql` (enforced by `ALLOWED_DATABASES` in `app/core/config.py`). Never touch `shop_db`, `coupon_db_*`, or `rag_hub_*`.
- **Secrets & config hygiene**: Never hardcode DB passwords, JWT secrets, or LLM/Embedding API keys in tracked files, tests, or docs. Load all config through `app/core/config.py` using split `DB_*` fields + `URL.create()`, and keep `.env.example` synchronized.
- **No bare `print()` in `app/`**: Enforced by `ruff` rule `T20`; always use `structlog` (`app/core/logging.py`).
- **Real-SQL offline tests**: Write backend unit tests against an in-memory `aiosqlite` database with `PRAGMA foreign_keys=ON` (real SQLAlchemy ORM queries, FK/unique/CHECK constraints, Alembic migration chain parity tests, and transactions) plus `httpx.MockTransport` for external LLM/Embedding calls. Explicitly document SQLite vs MySQL 8.4 verification boundaries (e.g., strict-mode VARCHAR rejection and multi-connection InnoDB `FOR UPDATE` locking).

## Subsystem Constraints (Code Review Gates)

### 1. Auth & RBAC (`app/core/security.py`, `app/services/auth_service.py`, `app/api/deps.py`)
- Hash passwords strictly with **Argon2id** (`argon2-cffi`); sign JWTs with `PyJWT`.
- Enforce strict `DOCTOR` vs `PATIENT` RBAC on every route and AI pipeline branch via `authorize_wound_access()`: a `PATIENT` may ONLY access wounds where `wound.patient_id == user.linked_patient_id` and may NEVER call doctor-only endpoints (simulator, demo patch lifecycle management, device/patch provisioning, alert resolution, RAG upload/trash/PubMed/debug search).

### 2. Clinical & Demo Lifecycle Data Invariants (`app/models/entities.py`, `app/services/clinical_service.py`, `app/services/demo_lifecycle_service.py`)
- **Immutable Observations vs Versioned Inference**: `t_sensor_reading` is strictly an **immutable hardware fact table** (never overwrite historical rows on algorithm upgrades). All computed LACS/ZFMs/risk outputs MUST be written to `t_kinetics_assessment` with an explicit `model_version`.
- **Single Active Session & Consumable Expiry**: At most 1 `ACTIVE` `t_monitoring_session` per `DEVICE` and per `WOUND`, enforced both by deterministic `FOR UPDATE` row locking (`t_wound → t_device → t_monitoring_session`) + atomic conditional `t_patch` claim (`WHERE status='UNUSED'` AND `expires_at > now`) in `clinical_service.py` and by DB-level unique constraints (`uq_active_session_wound`, `uq_active_session_device`) plus 3-valued-logic-safe `ck_session_active_flag` (`active_flag IS NOT NULL AND active_flag = 1`, migrations `0002` + `0006`). Replacing a patch closes the old session, marks the old `t_patch` as `REPLACED`, activates the new `t_patch`, opens a new session, records a `t_care_event(event_type='PATCH_CHANGE')` atomically, and clears closed-session Kalman state post-commit.
- **Idempotent Telemetry Deduplication, Epoch Rollover & Backfill Attribution**: Enforce `UNIQUE KEY uk_session_epoch_seq(session_id, seq_epoch, seq_no)` (migration `0004`) on `t_sensor_reading` so 16-bit counter wraparound/reboots proceed across epochs while ESP32-S3 retries and BLE offline-cache replays never duplicate points. Normalize all timestamps to `UTC+08:00` naive (`to_mysql_naive`), reject future clock skew (`> 5s`), bound all observation windows by `<= now`, attribute optional `session_id` + `captured_at` offline backfills fail-closed to their original session window, and never let out-of-order frames overwrite latest `t_device` state or wound stage.
- **Data Provenance, Quality Gate & Clinical State Guards**: Every `t_sensor_reading` must record `data_source`, `calibration_version`, `quality_status` (`VALID`/`SUSPECT`/`INVALID`), `metric_quality_json`, and `quality_flags_json`. Enforce `app/services/data_provenance.py` so `SIMULATOR` telemetry/measurements never contaminate real clinical Kalman state, LACS cumulative integration, alerts, trends, or healing forecasts while preserving pure demo/showcase mode. `INVALID` readings must NEVER initialize/update any Kalman state, trigger alerts, advance LACS integration, or enter AI trend analysis. Enforce monotonic alert transitions (`OPEN → ACKNOWLEDGED → RESOLVED`, terminal `RESOLVED`, preserving first ack), SOS `metric_value <= 64` chars, and UTC+08:00 natural-day 24-hour-bucket `today_valid_coverage_pct` across all sessions of a wound.
- **Schema Parity, Migration Hygiene & Simulated Lifecycle Isolation**: Never modify executed migrations (`0001`–`0009`). Avoid duplicate single-column unique indexes alongside `UniqueConstraint` (cleaned in migration `0005`), keep `t_ai_report.infection_risk_score` nullable (migration `0003`), and preserve `sqlite_autoincrement=True` on `t_knowledge_doc` / `t_knowledge_chunk` (migration `0008`). For Phase 13 (`0010_demo_patch_lifecycle`), strictly gate auto-rotation, demo progress overrides (`demo_time_offset_seconds` without mutating `started_at` or historical readings/kinetics), and demo resets behind explicit `is_simulated=True` markers; NEVER auto-rotate or reset real patients/devices/patches, guard concurrent/multi-worker rotations with `FOR UPDATE` + `expected_active_session_id`, and perform at most 1 recovery rotation after extended downtime without fabricating historical readings.

### 3. Decoupled Hardware Telemetry (`app/services/telemetry/`)
- Keep transport adapters (`adapters/http_adapter.py`, `ble_adapter.py`, `mqtt_adapter.py`, `sim_adapter.py`) thin and business-logic-free; all sources enter through `pipeline.py`.
- Align binary parsing (`parser.py`) to the real V1.0 schematic (20-byte `0xAA55` + `CRC16-MODBUS` frame covering `AD5940`, dual `TMUX1108`, `OPA377` pH buffer, `10k NTC`, `MAX17048`, and `TP4056`). Validate JSON telemetry strictly (never fabricate normal default IDE/temp values when missing) and map all malformed/missing/out-of-range inputs uniformly to HTTP 422. Keep simulator humidity/conductivity coupled via `cal-mxene-v1.0` (`ide_control`).
- Isolate Kalman filter state per `(session_id, metric_key)` (LRU bounded), compute side-effect-free candidates under per-`session_id` async locks + MySQL `FOR UPDATE` row locking aligned with the patch-swap lock order (`t_wound → t_device → t_monitoring_session`), integrate LACS cumulative release by elapsed time (`delta_hours / 24`, capped at `4.0h` per gap, shared with `seed_service.py`), publish official Kalman state strictly after DB `commit()` (discarding candidates on rollback/cancellation), and clear closed sessions post-commit. Fan out post-persistence to independent consumers (`consumers/alert_engine.py`, `consumers/analytics.py`, and post-commit/out-of-lock `consumers/broker.py`).

### 4. Independent RAG, PubMed & Cross-Lingual Module (`app/services/rag/`)
- Expose ONLY clean module boundaries (`ingest_document`, `retrieve_evidence`, `retrieve_evidence_detailed`, `reindex_missing_vectors`, lifecycle helpers) so RAG remains decoupled from `app/services/ai/`.
- Deduplicate uploads via `file_sha256` and academic identifiers (`pmid`, `(source_origin, external_id)`, `pmcid`, `doi_normalized`), supporting in-place `ABSTRACT_ONLY -> FULL_TEXT` upgrade while preserving `doc_id`; use Parent-Child chunking on `t_knowledge_chunk` with medical sentence splitting that preserves decimals, percentages, ranges, and units (auto-healed idempotently at startup via `assertions_version`).
- Persist BM25 in local WAL SQLite FTS5 v2 (`rag_bm25.sqlite3`) synced incrementally via `content_version` + 1-row DB probe; return `[]` on zero positive BM25 hits with absolute monotonic relevance scoring.
- Enforce document lifecycle (`is_deleted` soft-delete, batch delete, trash, restore, trash-only permanent delete with `t_knowledge_audit_log` pending-vector cleanup retry) and MySQL `READ COMMITTED` retrieval transactions; preserve historical AI report/message citation snapshots and flag removed sources (`source_removed`) dynamically on read.
- Integrate NCBI PubMed strictly via official APIs (`ESearch`/`ESummary`/`EFetch`/`ELink`/`ID Converter`/`PMC OAI-PMH`) with POST-body `api_key`, XXE protection, strict JATS open-license allowlist (`FULL_TEXT`/`ABSTRACT_ONLY`/`METADATA_ONLY`), PII firewall (422), 15s `pubmed_ai_translate_timeout_seconds` with 1 retry + 4-way `fallback_reason` + success-only LRU cache (never modifying `_TERMS`), and context-aware clinical tag classification (`DRUG_RESISTANT` must never match `insulin resistance`).
- Support Phase 12 cross-lingual bilingual retrieval: translate Chinese/mixed queries into plain natural-language English keywords (never passing `[Mesh]`/`[tiab]`/Boolean syntax to local BM25/Dense; zero AI call for pure English; PII firewall blocks all external AI/Embedding/Rerank calls), deduplicate dual-language BM25 and single-batch `search_many()` Dense channels by `chunk_id` (`max` score) before standard RRF and single bilingual Rerank, and return truthful `mode` / `recall_sources` / `translated_query` diagnostics.
- Share Qdrant clients per process with batched resumable indexing, 2-thread worker isolation, bounded 202 async jobs, and automatic zero-error degradation to offline `BM25-Only` when `EMBEDDING_API_KEY` is unset or unreachable.

### 5. Verify-Before-Emit AI Pipeline & 5-Layer Verifier (`app/services/ai/`)
- **Never stream unverified LLM text to the user.** During evidence gathering, draft synthesis, and verification, stream only `stage` events (plus periodic `: keepalive` heartbeats during LLM waits) via SSE.
- Require Node 5 to generate a typed Pydantic `StructuredClinicalDraft` (`claims[]`, `metric_refs[]`, `citation_ids[]`, `claim_type`) and bind rendered markdown facts to verified structured claims.
- Compute 24h sufficiency counts in a fixed 24h window independent of the chart query range, gate healing forecasts on unrounded `>= 86400s` measurement spans with explicit `ForecastStatus` (`ELIGIBLE` / `INSUFFICIENT_DATA` / `ZERO_AREA_PENDING_CONFIRMATION` / `NON_DECREASING_AREA`), and keep `t_ai_report.infection_risk_score` `NULL` when kinetics evidence is absent.
- Run all **5 verification layers** in `verifier.py`: (1) Metric-context-scoped numeric/unit/window binding with post-render correction verification, (2) Citation existence, (3) Evidence entailment with bilingual `topics_align` concept matching (supporting valid English PubMed citations while still blocking off-topic ones) and `ABSTRACT_ONLY`/`METADATA_ONLY` scope gates, (4) Data sufficiency (preserving L4 limitation notes and cited scope disclosures independently of `CORRECTED`), (5) Clause-scoped clinical output scope & safety guardrails (recognizing negated disclaimers while keeping strict `PATIENT` guardrails).
- Classify every response into one of the 6 `VerificationStatus` states (`passed`, `partial`, `corrected`, `failed`, `insufficient_evidence`, `unverified`). On `failed`, allow at most 1 silent Repair Retry before falling back to a deterministic GroundTruth-based restricted summary. Never mask verifier errors as `passed`.
- Enforce SSE emission order: `stage` → `verification` → `verified_chunk` → `charts` → `citations` → `done`, and emit an explicit `error` termination event (cleaning up background tasks, never faking `done`) on any pipeline or persistence failure.

### 6. Frontend 4-Pillar UI & Clinical-Rigor Standards (`web/src/`)
- Follow [FRONTEND_DESIGN.md](FRONTEND_DESIGN.md) strictly across all 4 pillars: **医护工作台** (`/clinician/*`), **患者移动端** (`/patient/*`), **智能贴片数字孪生** (`/digital-twin/*`), and **可视化大屏** (`/showcase`).
- Enforce URL-bound wound context (`WoundRoute`, never silently fallback to `wounds[0]` on refresh), per-`woundId` isolated AI chat/streams (`useWoundAiStream`), fail-closed API bootstrap (`ClinicalDataStatus`, never fallback to built-in Mock patients on network error), server-confirmed clinical mutations (`useClinicalSave`, no empty `.catch(() => {})`), and zero-preserving numeric parsing (`0 cm² / 0 mm / 0%`).
- Enforce RBAC route guards in the router (`PATIENT` users only access `/patient/*`; `DOCTOR` users access all 4 pillars and may preview the patient mobile shell).
- Use Medora OS bright emerald-white clinical tokens (`#F4F9F7` / `#FFFFFF` / `#059669` / `#0EA5A4`) with `tabular-nums` on all live readings, built on `shadcn/ui` + restrained `React Bits` micro-interactions + the 3 brand motifs (`NanozymeLatticeBg`, `PatchLogoMark/Loader`, `BiosignalWave`). `/showcase` must remain a 16:9 zero-scroll roadshow screen with fullscreen and **明亮学术屏 / 深翠路演屏** switching.
- Render the unified 8-state `DataProvenanceBadge` across all 5 surfaces (clinician, patient, digital twin, big screen, AI reports) to separate measured data, simulated data, model inference (`model_version`), manual measurements, and data quality/offline states.
- **Clinical & UX Rigor Gates**:
  - Never compute patient health score as `100 - risk_score`; display today's valid monitoring coverage (%) in the ring, measured area change vs baseline (with date), objective daily summary, and separate 72h patch usage from doctor dressing schedule.
  - Freeze multi-patient card/table ordering during active user browsing on live WebSocket updates (show a "有 N 条监测状态更新" reorder pill + manual reorder + opt-in auto-sort toggle) and route high-priority alerts to the independent triage queue.
  - Keep Wound Detail clutter-free: primary multi-parameter chart first + right `设备 | 模型 | AI` tabbed rail + bottom `监测历史 | 创面测量 | 护理事件 | AI 报告` on-demand tabs; the merged humidity/conductivity KPI card must display independent units (`%`, `mS/cm`) and separate `DataProvenanceBadge` quality statuses for both values.
  - Build the Smart Patch Digital Twin as a scientific-illustration-grade 5-layer isometric SVG with distinct material rendering per layer (`Parylene`, `PCB`, `MXene`, `LACS`, `ZFMs`) plus the 3 interactive controls (continuous explode slider, 4 overlay toggles, 6-step keyboard `←/→` guided tour).
  - Keep `/showcase` at `25% Telemetry | 50% Smart Patch Hero | 25% AI Pipeline` + full-width 5-tab bottom stage (`1–5` shortcuts) with zero vertical scroll; avoid repeating provenance badges on every small tile and avoid continuous `CountUp` noise on secondary metrics so the 50% Digital Twin remains the clear visual hero.
  - Eliminate hardcoded biomarker metadata: drive all metric labels, units, colors, precisions, thresholds, and chart axes from `app/core/metrics.py` (backend) and `web/src/config/metrics.ts` (frontend).
  - Organize frontend code by business domain (`web/src/features/{patients,monitoring,alerts,ai,digital-twin,showcase}/`) while keeping `components/{ui,brand,shared,layout}/` strictly for cross-domain primitives.
  - Auto-collapse AI pipeline progress steps and detailed verification/citation panels into a compact expandable pill once an answer completes (`done`).
  - Enforce medical-grade ECharts rules: incremental updates preserving `dataZoom`, historical replay auto-pause with incoming buffer, `echarts.connect()` linked crosshairs, `connectNulls: false` for missing/`INVALID` data, default `smooth: false` (optional smoothing), subtle gradient on single-metric primary curve only (solid polylines for multi-metric), extrema-preserving downsampling, dedicated care-event track with dense clustering, dashed forecast + confidence band + `model_version`, fixed platform-wide metric colors strictly separated from green/amber/red alert semantics, watermarked PNG export, and pause rendering when hidden.
  - Implement the complete patient SOS feedback loop (`发起求助 → 二次确认 → 正在提交 → 已提交 → 等待医护确认 → 医护已确认`, plus `发送失败 → 一键重试/应急联系方式`).
  - Never hardcode AI `PASSED` on the big screen or chat; render all 6 `VerificationStatus` states dynamically ("已通过五项内容一致性检查", etc.) and never stream unverified AI text.
  - Never claim causal proof from care-event timelines alone (state temporal association), never apply fixed study-level `-40%` healing curves as individual patient forecasts, and never display unverified math multiples (note: `72h / 1min = 4320x`, not `8640x`).
  - Keep RAG debugger truthful (display backend actual `mode`, cross-lingual translation diagnostics, and per-document grouped passages), validate PubMed query translations before overwriting existing/manual expressions, and unify patch remaining-time display across all 5 surfaces using server-confirmed snapshots (`>24h` green / `6–24h` amber / `<6h` red / `0h` expired red, `<1h` displayed in minutes, never faking client-only 72h resets, with DOCTOR-only Demo Data Manager and WS `session_updated` sync).

## Verification Gates

Run the narrowest relevant check during development, and run the full gate before handoff or deployment:

```powershell
# Backend
uv sync
uv run ruff check .
uv run ruff format --check .
uv run mypy --config-file pyproject.toml app
uv run pytest tests/unit -q

# Frontend (when web/ is present)
cd web
npx tsc --noEmit
npm run build
```

Report explicitly if any check cannot run; never silently skip it.
