"""Idempotent demo dataset and 5-corpus medical knowledge seeder for 微酶智护."""

import json
import math
from datetime import datetime, timedelta

from sqlalchemy import func, select

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.logging import get_logger
from app.core.security import UserRole, hash_password
from app.models import (
    Alert,
    CareEvent,
    Device,
    KineticsAssessment,
    MonitoringSession,
    Patch,
    Patient,
    SensorReading,
    User,
    Wound,
    WoundMeasurement,
)
from app.models.base import now_mysql_naive
from app.services.demo_lifecycle_service import ensure_demo_policies_initialized
from app.services.rag import DocumentMetadata, ingest_document
from app.services.rag.bm25_index import get_bm25_index
from app.services.telemetry.consumers.analytics import (
    compute_lacs_zfms_kinetics,
    integrate_cumulative_lacs_release,
)
from app.services.telemetry.parser import encode_hex20_frame, physical_to_raw_signals

logger = get_logger(__name__)

# Preloaded 5 authoritative medical guidelines & project experimental corpora
SEED_KNOWLEDGE_DOCS: tuple[dict[str, object], ...] = (
    {
        "filename": "zfms_nanozyme_stability_and_dual_enzyme.md",
        "title": "ZFMs 纳米酶高稳定性与 POD/SOD 双酶抗菌促愈实验报告",
        "source_type": "PROJECT_EXP",
        "evidence_level": "PRECLINICAL",
        "wound_tags": ["DRUG_RESISTANT", "DIABETIC_FOOT", "MRSA", "ZFMs"],
        "year": 2026,
        "doi_or_ref": "WEIMEI-EXP-2026-01",
        "content": (
            "# ZFMs 纳米酶稳定性实验\n"
            "传统二氧化锰等纳米酶在生理缓冲液中约 1 分钟内即易团聚失活；本项目构建的 ZFMs 纳米酶"
            "通过金属-有机限域与表面配位稳定化，在生理微环境下可持续保持催化活性达 72 小时，"
            "按时间比折算稳定性提升达 72h / 1min = 4320 倍。\n\n"
            "# POD/SOD 双酶级联抗菌与抗氧化促愈机制\n"
            "在感染或高活性氧微环境中，ZFMs 优先激活类过氧化物酶 (POD) 活性，"
            "催化产生羟基自由基 (·OH)，"
            "体外实验对耐甲氧西林金黄色葡萄球菌 (MRSA) 及产 ESBL 大肠杆菌杀菌率均达到 98% 以上。\n"
            "进入增殖修复期后，ZFMs 发挥类超氧化物歧化酶 (SOD) 活性，实验参考 ROS 清除率达 63.9%，"
            "可下调过量炎症因子、促进 VEGF-α 表达上调及成纤维细胞迁移 (+50%)。"
            "需注意：动物与体外实验报告的愈合周期缩短比例仅供科研参考，个体患者预后须结合真实随访测量序列评估。\n"
        ),
    },
    {
        "filename": "lacs_4pct_tri_responsive_kinetics.md",
        "title": "4% 接枝率 LACS 水凝胶 pH/ROS/血糖三响应释药动力学研究",
        "source_type": "PROJECT_EXP",
        "evidence_level": "PRECLINICAL",
        "wound_tags": ["DIABETIC_FOOT", "POST_OP_SSI", "LACS", "三响应"],
        "year": 2026,
        "doi_or_ref": "WEIMEI-EXP-2026-02",
        "content": (
            "# 4% 接枝率 LACS 基准生理缓释\n"
            "4% 接枝率硫辛酸-壳聚糖 (LACS) 智能水凝胶在正常生理创面微环境"
            "（pH 6.5–7.0、ROS < 50 μmol/L、局部血糖约 5.5 mmol/L）下保持紧密交联网络，"
            "24 小时累计释药率维持在 25%–28% 的温和缓释水平，有效避免健康修复期药物过早耗竭。\n\n"
            "# 三因子耦合爆发释药动力学\n"
            "当创面出现慢性感染碱化 (pH 7.5–8.5) 或急性酸化 (pH < 6.0)、"
            "ROS 升高 (100–500 μmol/L) 及高糖应激 (10–22.2 mmol/L) 时，"
            "4% LACS 凝胶网络发生响应性解离，"
            "24 小时累计释药率最高可达 86.3%（约为生理缓释态的 3 倍），"
            "按需释放负载的 ZFMs 纳米酶以应对感染与氧化应激高峰。\n"
        ),
    },
    {
        "filename": "iwgdf_diabetic_foot_ulcer_guideline.md",
        "title": "IWGDF 糖尿病足溃疡诊疗与感染监测国际指南要点",
        "source_type": "GUIDELINE",
        "evidence_level": "LEVEL_1A",
        "wound_tags": ["DIABETIC_FOOT", "IWGDF", "血糖", "感染"],
        "year": 2024,
        "doi_or_ref": "IWGDF-2023/2024-DFU",
        "content": (
            "# 糖尿病足创面微环境与感染识别\n"
            "糖尿病足溃疡 (DFU) 常因持续高血糖导致局部氧化应激 (ROS) 累积、"
            "微循环灌注障碍及创面碱化 (pH > 7.5)。"
            "当局部创面温度持续升高超过 37.8 °C 且伴随渗出液电导率增加、"
            "pH 升至 8.0 以上时，提示局部感染风险显著升高，"
            "应及时由专科医师进行床旁评估、清创与病原学采样。\n\n"
            "# 规范化随访与面积评估\n"
            "指南强调糖尿病足管理需综合全身血糖控制、有效减压、规范清创及定期纵向测量创面面积与深度。"
            "个体愈合预测必须依赖至少两次间隔 24 小时以上的"
            "标准化面积随访测量与连续微环境监测数据。\n"
        ),
    },
    {
        "filename": "postop_ssi_prevention_consensus.md",
        "title": "外科手术部位感染 (SSI) 预防、微环境监测与换药共识",
        "source_type": "GUIDELINE",
        "evidence_level": "LEVEL_1A",
        "wound_tags": ["POST_OP_SSI", "SSI", "术后切口", "换药"],
        "year": 2025,
        "doi_or_ref": "CN-SSI-CONSENSUS-2025",
        "content": (
            "# 术后切口早期预警信号\n"
            "术后切口感染 (SSI) 早期常先于肉眼化脓出现局部温度升高 (>37.8 °C)、"
            "渗出液湿润度异常升高 (>85%) 及电导率攀升 (>12 mS/cm)。连续监测上述物理与电化学指标"
            "有助于缩短临床识别延迟，并在清创或更换敷料前后记录客观变化以观察时间关联。\n\n"
            "# 换药周期与防水封装护理\n"
            "术后切口应严格遵循主管外科医师制定的换药计划；外层 Parylene 等防水透湿封装膜"
            "可减少日常轻微飞溅污染，但不可替代医嘱换药或进行长时间浸水洗浴。\n"
        ),
    },
    {
        "filename": "pressure_ulcer_nursing_sop.md",
        "title": "慢性压疮（压力性损伤）分期护理与渗出液管理规范",
        "source_type": "SOP",
        "evidence_level": "LEVEL_2",
        "wound_tags": ["PRESSURE_ULCER", "压疮", "渗出液", "湿润度"],
        "year": 2025,
        "doi_or_ref": "NPUAP-EPUAP-SOP-2025",
        "content": (
            "# 湿性愈合平衡与渗出液管理\n"
            "慢性压疮增殖期理想渗出液湿润度应维持在 55%–75% 区间，电导率处于 3.0–8.5 mS/cm。"
            "渗出液过少 (<40%) 易致创面干涸阻碍上皮爬行，过多 (>85%) 则易引发浸渍与继发感染。\n\n"
            "# 居家与病房协同安全规范\n"
            "压疮护理需配合定时翻身减压、营养支持与规范换药。居家患者如自报疼痛加剧、渗液异味或突发发热，"
            "切勿自行揭除清创或更改处方用药，应立即通过一键 SOS 联系主管医护或尽快就医。\n"
        ),
    },
)


async def seed_demo_data_if_empty(
    db: DatabaseManager,
    settings: Settings,
) -> bool:
    """Idempotently seed demo users, 4 patients/wounds, 48h telemetry, and 5 RAG docs.

    Returns True if fresh demo data was inserted, False if skipped because `t_user` is non-empty.
    """
    async with db.sessionmaker() as session:
        existing_users = int((await session.scalar(select(func.count(User.id)))) or 0)
        if existing_users > 0:
            await get_bm25_index().sync_from_db(session)
            logger.info("demo_seed_skipped_existing_users", user_count=existing_users)
            return False

        now = now_mysql_naive()

        # 1. Patients (4 representative clinical & home-care cases)
        patients = [
            Patient(
                is_simulated=True,
                patient_code="PT-2026-101",
                name="陈建国",
                age=64,
                gender="男",
                ward="内分泌科 302床",
                baseline_glucose=11.4,
                attending_doctor="林舒言 副主任医师",
                care_mode="CLINICAL",
                status="ACTIVE",
                notes="2型糖尿病病史12年，左足底第一跖骨溃疡伴局部感染风险。",
            ),
            Patient(
                is_simulated=True,
                patient_code="PT-2026-102",
                name="张明远",
                age=58,
                gender="男",
                ward="普外科 512床",
                baseline_glucose=6.8,
                attending_doctor="林舒言 副主任医师",
                care_mode="CLINICAL",
                status="ACTIVE",
                notes="腹腔镜术后第4天，切口渗出略增，密切监测SSI早期预警信号。",
            ),
            Patient(
                is_simulated=True,
                patient_code="PT-2026-103",
                name="周秀兰",
                age=76,
                gender="女",
                ward="老年病科 208床",
                baseline_glucose=6.1,
                attending_doctor="林舒言 副主任医师",
                care_mode="CLINICAL",
                status="ACTIVE",
                notes="长期卧床骶尾部 III 期压疮，肉芽组织稳定生长。",
            ),
            Patient(
                is_simulated=True,
                patient_code="PT-2026-104",
                name="李婉清",
                age=49,
                gender="女",
                ward="居家随访",
                baseline_glucose=5.8,
                attending_doctor="林舒言 副主任医师",
                care_mode="HOME_CARE",
                status="ACTIVE",
                notes="右下肢耐药菌创面出院后居家贴片连续监测，恢复趋势良好。",
            ),
        ]
        session.add_all(patients)
        await session.flush()

        # 2. Demo accounts (matching web/src/api/service.ts DEMO_ACCOUNTS)
        doctor_user = User(
            username="dr.lin",
            password_hash=hash_password("WeimeiDoctor#2026"),
            full_name="林舒言 副主任医师",
            role=UserRole.DOCTOR.value,
            linked_patient_id=None,
            is_active=True,
        )
        patient_user = User(
            username="patient.li",
            password_hash=hash_password("WeimeiPatient#2026"),
            full_name="李婉清",
            role=UserRole.PATIENT.value,
            linked_patient_id=patients[3].id,
            is_active=True,
        )
        session.add_all([doctor_user, patient_user])
        await session.flush()

        # 3. Wounds (4 types: DIABETIC_FOOT, POST_OP_SSI, PRESSURE_ULCER, DRUG_RESISTANT)
        wounds = [
            Wound(
                patient_id=patients[0].id,
                wound_code="WD-DF-101",
                wound_type="DIABETIC_FOOT",
                wound_site="左足底第一跖骨",
                initial_area_cm2=8.6,
                current_stage="INFECTION",
                next_dressing_due_at=now + timedelta(hours=18),
                status="ACTIVE",
                onset_date=now - timedelta(days=14),
                notes="Wagner 2级，伴高糖与碱化趋势，已启用 4% LACS 慢性创面贴片。",
            ),
            Wound(
                patient_id=patients[1].id,
                wound_code="WD-SSI-102",
                wound_type="POST_OP_SSI",
                wound_site="右下腹手术切口",
                initial_area_cm2=4.2,
                current_stage="INFLAMMATION",
                next_dressing_due_at=now + timedelta(hours=24),
                status="ACTIVE",
                onset_date=now - timedelta(days=5),
                notes="术后切口重点监测温差与电导率波动。",
            ),
            Wound(
                patient_id=patients[2].id,
                wound_code="WD-PU-103",
                wound_type="PRESSURE_ULCER",
                wound_site="骶尾部 III 期压疮",
                initial_area_cm2=11.5,
                current_stage="PROLIFERATION",
                next_dressing_due_at=now + timedelta(hours=36),
                status="ACTIVE",
                onset_date=now - timedelta(days=21),
                notes="渗出液控制良好，肉芽覆盖率稳步提升。",
            ),
            Wound(
                patient_id=patients[3].id,
                wound_code="WD-DR-104",
                wound_type="DRUG_RESISTANT",
                wound_site="右下肢胫前创面",
                initial_area_cm2=6.4,
                current_stage="PROLIFERATION",
                next_dressing_due_at=now + timedelta(hours=42),
                status="ACTIVE",
                onset_date=now - timedelta(days=10),
                notes="前期 MRSA 阳性经 ZFMs 贴片联合规范清创后微环境趋于平稳。",
            ),
        ]
        session.add_all(wounds)
        await session.flush()

        # 4. Devices & Patches (4 active + 2 unused spare patches for replacement demos)
        devices = [
            Device(
                is_simulated=True,
                device_uid=f"ESP32-WM-10{i + 1}",
                firmware_version="v2.4.1-MXene",
                comm_mode="BLE_5_0" if i == 3 else "WIFI_MQTT",
                battery_pct=92 - i * 6,
                battery_mv=4110 - i * 55,
                charging_state="DISCHARGING",
                mux_channel_health_json='{"glucose":"OK","ros":"OK","ph":"OK","ide":"OK"}',
                sleep_duty_cycle="低功耗休眠 5μA",
                parylene_status="IP67 完好",
                last_seen_at=now,
                is_online=True,
            )
            for i in range(4)
        ]
        session.add_all(devices)

        patch_models = ("CHRONIC", "POST_OP", "CHRONIC", "CHRONIC")
        patches = [
            Patch(
                is_simulated=True,
                patch_sn=f"PATCH-WM-10{i + 1}",
                batch_no="ISO13485-2026B04",
                patch_model=patch_models[i],
                lacs_grafting_pct=4.0,
                zfms_loading_ug_ml=150.0,
                shelf_life_hours=72,
                status="IN_USE",
                manufactured_at=now - timedelta(days=20),
                expires_at=now + timedelta(days=345),
            )
            for i in range(4)
        ]
        patches.extend(
            [
                Patch(
                    patch_sn="PATCH-WM-201",
                    batch_no="ISO13485-2026B05",
                    patch_model="CHRONIC",
                    lacs_grafting_pct=4.0,
                    zfms_loading_ug_ml=150.0,
                    shelf_life_hours=72,
                    status="UNUSED",
                    manufactured_at=now - timedelta(days=10),
                    expires_at=now + timedelta(days=355),
                ),
                Patch(
                    patch_sn="PATCH-WM-202",
                    batch_no="ISO13485-2026B05",
                    patch_model="POST_OP",
                    lacs_grafting_pct=4.0,
                    zfms_loading_ug_ml=150.0,
                    shelf_life_hours=72,
                    status="UNUSED",
                    manufactured_at=now - timedelta(days=10),
                    expires_at=now + timedelta(days=355),
                ),
            ]
        )
        session.add_all(patches)
        await session.flush()

        # 5. Active Monitoring Sessions
        mon_sessions: list[MonitoringSession] = []
        for idx in range(4):
            ms = MonitoringSession(
                is_simulated=True,
                wound_id=wounds[idx].id,
                device_id=devices[idx].id,
                patch_id=patches[idx].id,
                status="ACTIVE",
                started_at=now - timedelta(hours=48),
                cumulative_lacs_release_pct=0.0,
            )
            session.add(ms)
            mon_sessions.append(ms)
        await session.flush()

        # 6. 48h Telemetry History (with VALID, SUSPECT, and INVALID samples) + Kinetics
        profiles = [
            # Patient 1 (DIABETIC_FOOT - infection stress)
            {"ph": 8.05, "ros": 335.0, "glu": 15.8, "temp": 38.05, "hum": 83.0, "cond": 13.8},
            # Patient 2 (POST_OP_SSI - mild inflammation)
            {"ph": 7.38, "ros": 148.0, "glu": 7.4, "temp": 37.35, "hum": 74.0, "cond": 9.2},
            # Patient 3 (PRESSURE_ULCER - steady proliferation)
            {"ph": 6.88, "ros": 58.0, "glu": 6.0, "temp": 36.62, "hum": 66.5, "cond": 6.4},
            # Patient 4 (DRUG_RESISTANT - Li Wanqing home-care improving)
            {"ph": 6.76, "ros": 42.0, "glu": 5.7, "temp": 36.48, "hum": 64.0, "cond": 5.6},
        ]

        first_critical_reading_id: int | None = None
        for idx, (ms, wound, prof) in enumerate(zip(mon_sessions, wounds, profiles, strict=True)):
            session_kinetics_points: list[tuple[datetime, int, float]] = []
            for step in range(24):
                ts = now - timedelta(hours=(23 - step) * 2)
                seq_no = step + 1
                wave = math.sin(step * 0.45)

                ph = round(prof["ph"] + 0.08 * wave, 2)
                ros = round(max(12.0, prof["ros"] + 18.0 * wave), 1)
                glu = round(max(3.5, prof["glu"] + 0.45 * wave), 2)
                temp = round(prof["temp"] + 0.12 * wave, 2)
                hum = round(prof["hum"] + 2.0 * wave, 1)
                cond = round(prof["cond"] + 0.35 * wave, 2)

                # Inject realistic SUSPECT (step 10) and INVALID (step 15) samples on session 0 & 1
                quality = "VALID"
                metric_q = {
                    "ph": "VALID",
                    "ros": "VALID",
                    "glucose": "VALID",
                    "temp": "VALID",
                    "humidity": "VALID",
                    "conductivity": "VALID",
                }
                flags: list[str] = []
                mux_health = {"glucose": "OK", "ros": "OK", "ph": "OK", "ide": "OK"}
                bat_pct = 90 - step // 2
                bat_mv = 4060 - step * 8

                if idx in {0, 1} and step == 10:
                    quality = "SUSPECT"
                    metric_q["ros"] = "SUSPECT"
                    mux_health["ros"] = "HIGH_Z"
                    flags = ["MUX_ROS_HIGH_IMPEDANCE"]
                elif idx == 0 and step == 15:
                    quality = "INVALID"
                    metric_q["ph"] = "INVALID"
                    mux_health["ph"] = "OPEN"
                    flags = ["MUX_PH_OPEN_CIRCUIT"]
                    ph = 12.4  # Out of physical bounds (must be excluded from alerts & AI)

                raw_ph, raw_glu, raw_ros, raw_ide = physical_to_raw_signals(
                    ph_value=min(10.5, ph),
                    ros_umol=ros,
                    glucose_mmol=glu,
                    conductivity_ms=cond,
                    humidity_pct=hum,
                )
                hex_frame = encode_hex20_frame(
                    seq_no=seq_no,
                    raw_ph_ocp_mv=raw_ph,
                    raw_glucose_na=raw_glu,
                    raw_ros_dpv_na=raw_ros,
                    raw_ide_impedance_ohm=raw_ide,
                    temp_c=temp,
                    battery_pct=bat_pct,
                    battery_mv=bat_mv,
                    charging_state="DISCHARGING",
                    mux_channel_health=mux_health,
                )

                reading = SensorReading(
                    session_id=ms.id,
                    seq_no=seq_no,
                    recorded_at=ts,
                    ph_value=ph,
                    ros_umol=ros,
                    glucose_mmol=glu,
                    temp_c=temp,
                    humidity_pct=hum,
                    conductivity_ms=cond,
                    raw_ph_ocp_mv=raw_ph,
                    raw_glucose_na=raw_glu,
                    raw_ros_dpv_na=raw_ros,
                    raw_ide_impedance_ohm=raw_ide,
                    raw_hex_frame=hex_frame,
                    data_source="SIMULATOR",
                    source_stream="SIMULATOR",
                    calibration_version="cal-mxene-v1.0",
                    quality_status=quality,
                    metric_quality_json=json.dumps(metric_q, ensure_ascii=False),
                    quality_flags_json=json.dumps(flags, ensure_ascii=False),
                )
                session.add(reading)
                await session.flush()

                if idx == 0 and step == 23:
                    first_critical_reading_id = reading.id

                if quality != "INVALID":
                    kin = compute_lacs_zfms_kinetics(
                        ph_value=ph,
                        ros_umol=ros,
                        glucose_mmol=glu,
                        temp_c=temp,
                        humidity_pct=hum,
                        conductivity_ms=cond,
                    )
                    assessment = KineticsAssessment(
                        reading_id=reading.id,
                        session_id=ms.id,
                        model_version=str(kin["model_version"]),
                        lacs_release_rate_pct=float(kin["lacs_release_rate_pct"]),
                        zfms_pod_activity=float(kin["zfms_pod_activity"]),
                        zfms_sod_activity=float(kin["zfms_sod_activity"]),
                        wound_stage=str(kin["wound_stage"]),
                        risk_score=int(kin["risk_score"]),
                        assessed_at=ts,
                    )
                    session.add(assessment)
                    await session.flush()
                    session_kinetics_points.append(
                        (assessment.assessed_at, assessment.id, assessment.lacs_release_rate_pct)
                    )

            ms.cumulative_lacs_release_pct = integrate_cumulative_lacs_release(
                session_kinetics_points,
                session_started_at=ms.started_at,
            )
            if session_kinetics_points:
                last_at, last_id, last_rate = max(
                    session_kinetics_points, key=lambda point: (point[0], point[1])
                )
                ms.lacs_integral_source_mode = "SIMULATOR"
                ms.lacs_last_assessed_at = last_at
                ms.lacs_last_assessment_id = last_id
                ms.lacs_last_release_rate_pct = last_rate
            wound.current_stage = (
                "INFECTION" if idx == 0 else ("INFLAMMATION" if idx == 1 else "PROLIFERATION")
            )

        # 7. Macroscopic Wound Measurements (longitudinal follow-up series)
        measurements = [
            # Wound 0 (Diabetic foot)
            WoundMeasurement(
                wound_id=wounds[0].id,
                measured_at=now - timedelta(days=6),
                area_cm2=8.6,
                depth_mm=4.2,
                exudate_level="HIGH",
                granulation_pct=18.0,
                stage_label="INFECTION",
                data_source="CLINICIAN_ENTRY",
                recorded_by_user_id=doctor_user.id,
                notes="基线清创前测量，渗液较多。",
            ),
            WoundMeasurement(
                wound_id=wounds[0].id,
                measured_at=now - timedelta(days=2),
                area_cm2=7.8,
                depth_mm=3.6,
                exudate_level="MODERATE",
                granulation_pct=32.0,
                stage_label="INFECTION",
                data_source="CLINICIAN_ENTRY",
                recorded_by_user_id=doctor_user.id,
                notes="清创后边缘红肿略退，持续高响应释药监测。",
            ),
            # Wound 1 (Post-op SSI - 1 measurement to show partial/insufficient forecast)
            WoundMeasurement(
                wound_id=wounds[1].id,
                measured_at=now - timedelta(days=1),
                area_cm2=4.2,
                depth_mm=1.8,
                exudate_level="MODERATE",
                granulation_pct=45.0,
                stage_label="INFLAMMATION",
                data_source="CLINICIAN_ENTRY",
                recorded_by_user_id=doctor_user.id,
                notes="术后首次换药测量。",
            ),
            # Wound 2 (Pressure ulcer)
            WoundMeasurement(
                wound_id=wounds[2].id,
                measured_at=now - timedelta(days=8),
                area_cm2=11.5,
                depth_mm=5.0,
                exudate_level="MODERATE",
                granulation_pct=35.0,
                stage_label="INFLAMMATION",
                data_source="CLINICIAN_ENTRY",
                recorded_by_user_id=doctor_user.id,
                notes="入院基线测量。",
            ),
            WoundMeasurement(
                wound_id=wounds[2].id,
                measured_at=now - timedelta(days=4),
                area_cm2=9.8,
                depth_mm=4.1,
                exudate_level="LOW",
                granulation_pct=55.0,
                stage_label="PROLIFERATION",
                data_source="CLINICIAN_ENTRY",
                recorded_by_user_id=doctor_user.id,
                notes="肉芽组织红润。",
            ),
            WoundMeasurement(
                wound_id=wounds[2].id,
                measured_at=now - timedelta(days=1),
                area_cm2=8.4,
                depth_mm=3.3,
                exudate_level="LOW",
                granulation_pct=70.0,
                stage_label="PROLIFERATION",
                data_source="CLINICIAN_ENTRY",
                recorded_by_user_id=doctor_user.id,
                notes="边缘上皮化明显。",
            ),
            # Wound 3 (Li Wanqing home care - 3 follow-up measurements)
            WoundMeasurement(
                wound_id=wounds[3].id,
                measured_at=now - timedelta(days=7),
                area_cm2=6.4,
                depth_mm=2.8,
                exudate_level="MODERATE",
                granulation_pct=40.0,
                stage_label="INFLAMMATION",
                data_source="CLINICIAN_ENTRY",
                recorded_by_user_id=doctor_user.id,
                notes="出院前贴片绑定基线测量。",
            ),
            WoundMeasurement(
                wound_id=wounds[3].id,
                measured_at=now - timedelta(days=4),
                area_cm2=5.1,
                depth_mm=2.1,
                exudate_level="LOW",
                granulation_pct=62.0,
                stage_label="PROLIFERATION",
                data_source="CLINICIAN_ENTRY",
                recorded_by_user_id=doctor_user.id,
                notes="门诊复诊换药测量，恢复平稳。",
            ),
            WoundMeasurement(
                wound_id=wounds[3].id,
                measured_at=now - timedelta(days=1),
                area_cm2=3.9,
                depth_mm=1.4,
                exudate_level="LOW",
                granulation_pct=78.0,
                stage_label="PROLIFERATION",
                data_source="CLINICIAN_ENTRY",
                recorded_by_user_id=doctor_user.id,
                notes="居家随访复核面积显著缩小。",
            ),
        ]
        session.add_all(measurements)

        # 8. Care Events
        care_events = [
            CareEvent(
                wound_id=wounds[0].id,
                session_id=mon_sessions[0].id,
                operator_user_id=doctor_user.id,
                event_type="DEBRIDEMENT",
                title="左足底溃疡常规清创与生理盐水冲洗",
                detail="清除表面坏死苔并贴敷 4% LACS/ZFMs 智能贴片 PATCH-WM-101。",
                occurred_at=now - timedelta(hours=24),
            ),
            CareEvent(
                wound_id=wounds[0].id,
                session_id=mon_sessions[0].id,
                operator_user_id=doctor_user.id,
                event_type="DOCTOR_ORDER",
                title="内分泌科会诊强化血糖控制医嘱",
                detail="建议餐前餐后血糖密切监测，48 小时后复核创面 pH 与 ROS 变化。",
                occurred_at=now - timedelta(hours=14),
            ),
            CareEvent(
                wound_id=wounds[3].id,
                session_id=mon_sessions[3].id,
                operator_user_id=doctor_user.id,
                event_type="PATCH_CHANGE",
                title="门诊更换智能贴片 (PATCH-WM-104)",
                detail="创面清洁干燥，肉芽组织生长良好，预约下次门诊换药。",
                occurred_at=now - timedelta(hours=28),
            ),
            CareEvent(
                wound_id=wounds[3].id,
                session_id=mon_sessions[3].id,
                operator_user_id=patient_user.id,
                event_type="PATIENT_SYMPTOM",
                title="居家自报：创面无明显跳痛，贴片边缘贴合良好",
                detail="昨晚睡眠平稳，无渗液渗出。",
                occurred_at=now - timedelta(hours=8),
            ),
        ]
        session.add_all(care_events)

        # 9. Initial Alerts
        initial_alerts = [
            Alert(
                session_id=mon_sessions[0].id,
                reading_id=first_critical_reading_id,
                alert_type="THRESHOLD",
                severity="CRITICAL",
                metric_name="ph",
                metric_value="8.05 pH",
                threshold_desc="≥ 8.0 pH",
                title="创面 pH高危告警 (8.05 pH)",
                recommendation="糖尿病足创面呈明显碱化趋势，建议结合 ROS 与局部温度复核感染风险。",
                status="OPEN",
                created_at=now - timedelta(hours=1),
            ),
            Alert(
                session_id=mon_sessions[0].id,
                reading_id=first_critical_reading_id,
                alert_type="THRESHOLD",
                severity="WARNING",
                metric_name="ros",
                metric_value="335.0 μmol/L",
                threshold_desc="≥ 150.0 μmol/L",
                title="活性氧 ROS阈值预警 (335.0 μmol/L)",
                recommendation="氧化应激处于高位，4% LACS 已自动进入高响应释药态，建议临床关注。",
                status="OPEN",
                created_at=now - timedelta(minutes=45),
            ),
        ]
        session.add_all(initial_alerts)
        await ensure_demo_policies_initialized(session)
        await session.commit()

        # 10. Seed 5 authoritative medical & nanozyme RAG documents + offline BM25 index
        for doc_spec in SEED_KNOWLEDGE_DOCS:
            await ingest_document(
                session,
                filename=str(doc_spec["filename"]),
                content_bytes=str(doc_spec["content"]).encode("utf-8"),
                metadata=DocumentMetadata(
                    source_origin="SEED_BUILTIN",
                    title=str(doc_spec["title"]),
                    source_type=str(doc_spec["source_type"]),
                    evidence_level=str(doc_spec["evidence_level"]),
                    wound_tags=[str(t) for t in doc_spec["wound_tags"]],  # type: ignore[attr-defined]
                    year=int(doc_spec["year"]),  # type: ignore[call-overload]
                    doi_or_ref=str(doc_spec["doi_or_ref"]),
                ),
                settings=settings,
            )

        logger.info(
            "demo_seed_completed",
            patients=len(patients),
            wounds=len(wounds),
            rag_docs=len(SEED_KNOWLEDGE_DOCS),
        )
        return True
