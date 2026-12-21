"""Offline SQLite contract tests on migrated databases.

SQLite verifies relational constraints and rollback. VARCHAR(64) metadata and SOS
truncation protect metric_value, but strict-mode overlength rejection and InnoDB
SELECT ... FOR UPDATE across connections require separate live MySQL 8.4 tests.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from alembic import command
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.models import Base
from app.services.alert_service import ALERT_METRIC_VALUE_MAX_LEN, _build_sos_metric_value

V5 = "0005_schema_cleanup_rag_metadata"
V6 = "0006_session_flag_check"
V12 = "0012_batch_import_and_title_zh"
V13 = "0013_telemetry_isolation_lacs"
V14 = "0014_batch_upload_lease"
HEAD = "0015_demo_telemetry_maintenance"
V11 = "0011_pubmed_fulltext_source"
V10 = "0010_demo_patch_lifecycle"
V9 = "0009_pubmed_academic_metadata"
V8 = "0008_rag_doc_lifecycle"
V7 = "0007_rag_index_scalability"
# Exercise pre-0010 inserts without applying new Python-side column defaults.
_fixture_metadata = sa.MetaData()
for table in Base.metadata.tables.values():
    copy = table.to_metadata(_fixture_metadata)
    if "is_simulated" in copy.c:
        copy.c.is_simulated.default = None
    for key in (
        "source_stream",
        "lacs_integral_source_mode",
        "lacs_last_assessed_at",
        "lacs_last_assessment_id",
        "lacs_last_release_rate_pct",
    ):
        if key in copy.c:
            copy.c[key].default = None
TABLES = _fixture_metadata.tables
sessions = TABLES["t_monitoring_session"]
readings = TABLES["t_sensor_reading"]
patients = TABLES["t_patient"]
wounds = TABLES["t_wound"]
devices = TABLES["t_device"]
reports = TABLES["t_ai_report"]


@pytest.fixture
def migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Config, sa.Engine]]:
    path = tmp_path / "migrated.db"
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("SQLITE_PATH", str(path))
    get_settings.cache_clear()
    root = Path(__file__).resolve().parents[2]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    cfg.set_main_option("path_separator", "os")
    engine = sa.create_engine(f"sqlite:///{path.as_posix()}")
    try:
        yield cfg, engine
    finally:
        engine.dispose()
        get_settings.cache_clear()


@pytest.fixture
def migrated(migration: tuple[Config, sa.Engine]) -> sa.Engine:
    cfg, engine = migration
    command.upgrade(cfg, "head")
    return engine


@pytest.fixture
def db(migrated: sa.Engine) -> Iterator[sa.Connection]:
    with migrated.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        yield conn


async def test_foreign_keys_per_connection(
    sqlite_engine: AsyncEngine, test_settings: Settings, tmp_path: Path
) -> None:
    async with sqlite_engine.connect() as conn:
        assert (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar_one() == 1
    runtime = DatabaseManager(
        test_settings.model_copy(update={"sqlite_path": tmp_path / "runtime.db"})
    )
    try:
        async with runtime.engine.connect() as first, runtime.engine.connect() as second:
            for conn in (first, second):
                assert (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar_one() == 1
    finally:
        await runtime.close()


def _foreign_keys(i: sa.Inspector, table: str) -> set[tuple]:
    return {
        (
            tuple(k["constrained_columns"]),
            k["referred_table"],
            tuple(k["referred_columns"]),
            k["options"].get("ondelete", "NO ACTION").upper(),
        )
        for k in i.get_foreign_keys(table)
    }


def _unique(i: sa.Inspector, table: str) -> set[tuple]:
    keys = [tuple(k["column_names"]) for k in i.get_unique_constraints(table)]
    keys.extend(tuple(k["column_names"]) for k in i.get_indexes(table) if k["unique"])
    assert len(keys) == len(set(keys)), (table, keys)
    return set(keys)


def _compare_schema(engine: sa.Engine, orm: sa.Engine, revision: str) -> None:
    with engine.connect() as conn:
        assert (
            conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == revision
        )
    actual, expected = sa.inspect(engine), sa.inspect(orm)
    tables = set(actual.get_table_names()) - {"alembic_version"}
    legacy = (
        set() if revision in (HEAD, V14, V13, V12, V11, V10, V9, V8) else {"t_knowledge_audit_log"}
    )
    if revision not in (HEAD, V14, V13, V12, V11, V10):
        legacy.update({"t_demo_runtime_config", "t_demo_patch_policy"})
    if revision not in (HEAD, V14, V13, V12):
        legacy.update({"t_rag_import_session", "t_rag_import_item"})
    if revision not in (HEAD, V14):
        legacy.add("t_rag_import_chunk")
    assert len(tables) == (
        22
        if revision in (HEAD, V14)
        else 21
        if revision in (HEAD, V14, V13, V12)
        else 19
        if revision in (HEAD, V14, V13, V12, V11, V10)
        else 17
        if revision in (V9, V8)
        else 16
    )
    assert tables | legacy == set(expected.get_table_names()) == set(TABLES)
    for name in tables:
        columns = {c["name"]: c["nullable"] for c in expected.get_columns(name)}
        if revision not in (HEAD, V14, V13) and name in {
            "t_sensor_reading",
            "t_monitoring_session",
        }:
            new_columns = {
                "t_sensor_reading": {"source_stream": False},
                "t_monitoring_session": {
                    "lacs_integral_source_mode": False,
                    "lacs_last_assessed_at": True,
                    "lacs_last_assessment_id": True,
                    "lacs_last_release_rate_pct": True,
                },
            }[name]
            for key, nullable in new_columns.items():
                assert columns.pop(key) is nullable
        if name == "t_knowledge_doc" and revision not in (HEAD, V14, V13, V12):
            assert columns.pop("title_zh") is False
            assert columns.pop("collection_name") is False
        if revision not in (HEAD, V14) and name == "t_rag_import_session":
            assert columns.pop("lease_owner") is True
            assert columns.pop("lease_expires_at") is True
        if revision != HEAD and name == "t_demo_patch_policy":
            for key in (
                "auto_telemetry_enabled",
                "last_sampled_at",
                "last_sample_error",
                "sample_lease_owner",
                "sample_lease_expires_at",
                "demo_scenario_mode",
            ):
                columns.pop(key)
        if revision not in (HEAD, V14, V13, V12, V11, V10) and name in {
            "t_patient",
            "t_patch",
            "t_device",
            "t_monitoring_session",
        }:
            assert columns.pop("is_simulated") is False
        if name == "t_knowledge_doc":
            for key, length in (("fulltext_source_channel", 32), ("fulltext_source_url", 512)):
                if revision not in (HEAD, V14, V13, V12, V11):
                    assert columns.pop(key) is False
                else:
                    assert (
                        next(c["type"].length for c in actual.get_columns(name) if c["name"] == key)
                        == length
                    )
            assert next(
                c["type"].length for c in actual.get_columns(name) if c["name"] == "title"
            ) == (512 if revision in (HEAD, V14, V13, V12, V11, V10, V9) else 200)
            if revision not in (HEAD, V14, V13, V12, V11, V10, V9):
                for key in (
                    "authors_json",
                    "journal",
                    "publication_types_json",
                    "mesh_terms_json",
                    "fulltext_license",
                ):
                    columns.pop(key)
        if revision not in (HEAD, V14, V13, V12, V11, V10, V9, V8) and name == "t_knowledge_doc":
            for key in [
                "is_deleted",
                "deleted_at",
                "deleted_by_user_id",
                "deleted_by_name",
                "vector_cleanup_pending",
                "source_origin",
                "external_id",
                "pmid",
                "pmcid",
                "doi_normalized",
                "content_scope",
                "import_batch_id",
            ]:
                columns.pop(key)
        additions = {"t_knowledge_doc": "assertions_version", "t_knowledge_chunk": "updated_at"}
        if revision in (V5, V6) and name in additions:
            assert columns.pop(additions[name]) is False
        assert {c["name"]: c["nullable"] for c in actual.get_columns(name)} == columns, name
        if revision in (HEAD, V14, V13, V12, V11, V10, V9, V8) and name in additions:
            for inspector in (actual, expected):
                indexes = {
                    idx["name"]: idx["column_names"]
                    for idx in inspector.get_indexes(name)
                    if not idx["unique"]
                }
                if name == "t_knowledge_doc":
                    assert indexes["idx_knowledge_doc_status_ver"] == [
                        "status",
                        "content_version",
                        "updated_at",
                    ]
                    assert indexes["idx_doc_assertions_version"] == ["assertions_version", "id"]
                else:
                    assert indexes["idx_knowledge_chunk_role_updated"] == [
                        "chunk_role",
                        "updated_at",
                    ]
        fk, uq = _foreign_keys(expected, name), _unique(expected, name)
        if revision not in (HEAD, V14, V13) and name == "t_sensor_reading":
            uq.discard(("session_id", "source_stream", "seq_epoch", "seq_no"))
            uq.add(("session_id", "seq_epoch", "seq_no"))
        if name == "t_knowledge_doc" and revision not in (HEAD, V14, V13, V12, V11, V10, V9, V8):
            fk.remove((("deleted_by_user_id",), "t_user", ("id",), "SET NULL"))
            uq.remove(("pmid",))
            uq.remove(("source_origin", "external_id"))
        assert _foreign_keys(actual, name) == fk, name
        assert _unique(actual, name) == uq, name
    if revision in (HEAD, V14, V13):
        reading_indexes = {
            i["name"]: i["column_names"] for i in actual.get_indexes("t_sensor_reading")
        }
        assert reading_indexes["idx_reading_session_stream_time"] == [
            "session_id",
            "source_stream",
            "recorded_at",
        ]
    for table, col in {
        "t_user": "username",
        "t_patient": "patient_code",
        "t_wound": "wound_code",
        "t_patch": "patch_sn",
        "t_device": "device_uid",
        "t_knowledge_doc": "file_sha256",
    }.items():
        assert (col,) in _unique(actual, table)
        assert all(idx["column_names"] != [col] for idx in actual.get_indexes(table))
    for inspector in (actual, expected):
        fields = {c["name"]: c["type"] for c in inspector.get_columns("t_alert")}
        assert fields["metric_value"].length == ALERT_METRIC_VALUE_MAX_LEN == 64
    assert len(_build_sos_metric_value(["症状" * 100])) <= 64


def test_full_chain_and_orm(migration: tuple[Config, sa.Engine], tmp_path: Path) -> None:
    cfg, engine = migration
    scripts = ScriptDirectory.from_config(cfg)
    chain = list(reversed(list(scripts.walk_revisions())))
    assert [s.revision for s in chain] == [
        "0001_initial_schema",
        "0002_session_active_uniqueness",
        "0003_nullable_report_risk_score",
        "0004_sensor_reading_seq_epoch",
        V5,
        V6,
        V7,
        V8,
        V9,
        V10,
        V11,
        V12,
        V13,
        V14,
        HEAD,
    ]
    assert Path(chain[4].path).name == "0005_schema_cleanup_and_rag_metadata.py"
    orm = sa.create_engine(f"sqlite:///{tmp_path.as_posix()}/orm.db")
    try:
        Base.metadata.create_all(orm)
        command.upgrade(cfg, "head")
        _compare_schema(engine, orm, HEAD)
        for source in (engine, orm):
            assert "ck_session_active_flag" in {
                c["name"] for c in sa.inspect(source).get_check_constraints(sessions.name)
            }
            with source.connect() as conn:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                _seed(conn)
                _check_flags(conn)
        command.downgrade(cfg, V14)
        _compare_schema(engine, orm, V14)
        command.downgrade(cfg, V13)
        _compare_schema(engine, orm, V13)
        command.downgrade(cfg, V12)
        _compare_schema(engine, orm, V12)
        command.downgrade(cfg, V11)
        _compare_schema(engine, orm, V11)
        command.downgrade(cfg, V10)
        _compare_schema(engine, orm, V10)
        command.downgrade(cfg, V9)
        _compare_schema(engine, orm, V9)
        command.downgrade(cfg, V8)
        _compare_schema(engine, orm, V8)
        command.downgrade(cfg, V6)
        _compare_schema(engine, orm, V6)
        command.downgrade(cfg, V5)
        _compare_schema(engine, orm, V5)
    finally:
        orm.dispose()


def _patient(code: str) -> sa.Insert:
    return patients.insert().values(
        patient_code=code, name="测试", age=55, gender="男", ward="A", attending_doctor="医生"
    )


def _wound(patient: int, code: str) -> sa.Insert:
    return wounds.insert().values(
        patient_id=patient, wound_code=code, wound_type="DIABETIC_FOOT", wound_site="足"
    )


def _seed(conn: sa.Connection) -> None:
    conn.execute(_patient("P"))
    for i in (1, 2):
        conn.execute(_wound(1, f"W{i}"))
        conn.execute(devices.insert().values(device_uid=f"D{i}"))
        conn.execute(TABLES["t_patch"].insert().values(patch_sn=f"S{i}", batch_no="B"))


def _session(wound: int, device: int, status: str = "ACTIVE", flag: int | None = 1) -> sa.Insert:
    return sessions.insert().values(
        wound_id=wound, device_id=device, patch_id=device, status=status, active_flag=flag
    )


def _reading(epoch: int) -> sa.Insert:
    return readings.insert().values(
        session_id=1,
        seq_epoch=epoch,
        seq_no=0,
        ph_value=7,
        ros_umol=0,
        glucose_mmol=5,
        temp_c=36,
        humidity_pct=65,
        conductivity_ms=5.8,
    )


def _check_flags(conn: sa.Connection) -> None:
    for status, flag in [("ACTIVE", None), ("CLOSED", 1)]:
        with pytest.raises(IntegrityError, match="CHECK constraint failed: ck_session_active_flag"):
            conn.execute(_session(1, 1, status, flag))


def test_foreign_keys_and_delete_rules(db: sa.Connection) -> None:
    for attempted in (
        _wound(1, "missing"),
        _reading(0),
        TABLES["t_knowledge_chunk"].insert().values(doc_id=1, content="测试"),
    ):
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            db.execute(attempted)
    _seed(db)
    db.execute(_session(1, 1))
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        db.execute(devices.delete().where(devices.c.id == 1))
    assert db.scalar(sa.select(sa.func.count()).select_from(wounds)) == 2
    db.execute(patients.delete())
    assert db.scalar(sa.select(wounds.c.id)) is None
    assert db.scalar(sa.select(sessions.c.id)) is None


def test_active_uniqueness(db: sa.Connection) -> None:
    _seed(db)
    _check_flags(db)
    db.execute(_session(1, 1))
    for wound, device, key in [(1, 2, "wound_id"), (2, 1, "device_id")]:
        with pytest.raises(
            IntegrityError, match=f"UNIQUE constraint failed: t_monitoring_session.{key}"
        ):
            db.execute(_session(wound, device))
    for _ in range(2):
        db.execute(_session(1, 1, "CLOSED", None))


def test_scores_and_sequence_epochs(db: sa.Connection) -> None:
    _seed(db)
    db.execute(_session(1, 1))
    for score in (None, 0, 15):
        db.execute(
            reports.insert().values(
                wound_id=1,
                wound_stage="INFECTION",
                infection_risk_score=score,
                lacs_release_advice="观察",
                summary_md="报告",
                model_used="test",
            )
        )
    assert db.scalars(sa.select(reports.c.infection_risk_score).order_by(reports.c.id)).all() == [
        None,
        0,
        15,
    ]
    db.execute(_reading(0))
    with pytest.raises(
        IntegrityError, match="UNIQUE constraint failed: t_sensor_reading.session_id"
    ):
        db.execute(_reading(0))
    db.execute(_reading(1))
    assert db.execute(
        sa.select(readings.c.seq_epoch, readings.c.seq_no).order_by(readings.c.id)
    ).all() == [(0, 0), (1, 0)]


def test_rollback(db: sa.Connection) -> None:
    db.commit()
    with pytest.raises(RuntimeError, match="abort"), db.begin():
        db.execute(_patient("rollback"))
        assert db.scalar(sa.select(patients.c.id)) == 1
        raise RuntimeError("abort")
    with db.engine.connect() as other:
        assert other.scalar(sa.select(sa.func.count()).select_from(patients)) == 0


def test_upgrade_from_populated_0005(migration: tuple[Config, sa.Engine], tmp_path: Path) -> None:
    cfg, engine = migration
    command.upgrade(cfg, V5)
    orm = sa.create_engine(f"sqlite:///{tmp_path.as_posix()}/reference.db")
    try:
        Base.metadata.create_all(orm)
        _compare_schema(engine, orm, V5)
    finally:
        orm.dispose()
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        _seed(conn)
        conn.execute(_session(1, 1, "ACTIVE", None))
        conn.execute(_session(1, 1, "CLOSED", 1))
        conn.execute(_reading(0))
    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        assert conn.scalar(sa.select(readings.c.session_id)) == 1
        assert conn.scalars(sa.select(sessions.c.active_flag).order_by(sessions.c.id)).all() == [
            1,
            None,
        ]
        _check_flags(conn)


@pytest.mark.parametrize(("wound", "device", "key"), [(1, 2, "wound_id"), (2, 1, "device_id")])
def test_ambiguous_active_history_stops_upgrade(
    migration: tuple[Config, sa.Engine], wound: int, device: int, key: str
) -> None:
    cfg, engine = migration
    command.upgrade(cfg, V5)
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        _seed(conn)
        conn.execute(_session(1, 1))
        conn.execute(_session(wound, device, "ACTIVE", None))
    with pytest.raises(RuntimeError, match=f"duplicate ACTIVE sessions for {key}"):
        command.upgrade(cfg, "head")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == V5
        assert conn.execute(
            sa.select(sessions.c.status, sessions.c.active_flag).order_by(sessions.c.id)
        ).all() == [("ACTIVE", 1), ("ACTIVE", None)]


def test_rag_upgrade_preserves_parent_child(migration: tuple[Config, sa.Engine]) -> None:
    cfg, engine = migration
    command.upgrade(cfg, V6)
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.exec_driver_sql("""INSERT INTO t_knowledge_doc
            (file_sha256,title,source_type,evidence_level,wound_tags_json,year,
             doi_or_ref,status,created_at) VALUES ('sha','title','SOP','LEVEL_2','[]',
             2025,'','INDEXED',CURRENT_TIMESTAMP)""")
        conn.exec_driver_sql("""INSERT INTO t_knowledge_chunk
            (id,doc_id,parent_chunk_id,chunk_role,section_title,page_ref,content,
             supported_assertions_json,token_count) VALUES
             (1,1,NULL,'PARENT','','','root','[]',1),(2,1,1,'CHILD','','','text','[]',1)""")
    for target in (HEAD, V6, HEAD):
        if target == V6:
            command.downgrade(cfg, target)
        else:
            command.upgrade(cfg, target)
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
            assert (
                conn.exec_driver_sql(
                    "SELECT parent_chunk_id FROM t_knowledge_chunk WHERE id=2"
                ).scalar_one()
                == 1
            )
            if target == HEAD:
                assert conn.exec_driver_sql(
                    "SELECT fulltext_source_channel,fulltext_source_url FROM t_knowledge_doc"
                ).one() == ("", "")
                version, old = conn.exec_driver_sql(
                    "SELECT assertions_version, content_version FROM t_knowledge_doc"
                ).one()
                assert version == 0
                conn.exec_driver_sql(
                    "UPDATE t_knowledge_chunk SET content=content || 'x' WHERE id=2"
                )
                assert (
                    conn.exec_driver_sql("SELECT content_version FROM t_knowledge_doc").scalar_one()
                    > old
                )


def test_nullable_external_identity(db: sa.Connection) -> None:
    doc = TABLES["t_knowledge_doc"]

    def add(
        sha: str, pmid: str | None = None, external: str | None = None, origin: str = "LOCAL_UPLOAD"
    ) -> None:
        db.execute(
            doc.insert().values(
                title="test", file_sha256=sha, pmid=pmid, external_id=external, source_origin=origin
            )
        )

    add("1")
    add("2")
    add("3", "123", "ext")
    add("4", None, "ext", "EXTERNAL_IMPORT")
    with pytest.raises(sa.exc.IntegrityError, match="pmid"):
        add("5", "123")
    with pytest.raises(sa.exc.IntegrityError, match="external_id"):
        add("6", None, "ext")
    for table in ("t_knowledge_doc", "t_knowledge_chunk"):
        ddl = db.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE name=?", (table,)
        ).scalar_one()
        assert "AUTOINCREMENT" in ddl
    for name in (doc.name, "t_knowledge_audit_log"):
        actual = {i["name"]: i["column_names"] for i in sa.inspect(db).get_indexes(name)}
        for idx in TABLES[name].indexes:
            assert actual[idx.name] == list(idx.columns.keys())


def test_lifecycle_migration_with_enforced_foreign_keys(migration):
    """Exercise 0008 and 0009 on the actual Alembic connection with FKs enabled."""
    cfg, engine = migration
    command.upgrade(cfg, V7)
    with engine.begin() as conn:
        conn.exec_driver_sql("""INSERT INTO t_knowledge_doc
        (file_sha256,title,source_type,evidence_level,wound_tags_json,year,
        doi_or_ref,status,created_at) VALUES ('s','t','SOP','LEVEL_2','[]',
        2026,'','INDEXED',CURRENT_TIMESTAMP)""")
        conn.exec_driver_sql("""INSERT INTO t_knowledge_chunk
            (id,doc_id,parent_chunk_id,chunk_role,section_title,page_ref,content,
            supported_assertions_json,token_count) VALUES
            (1,1,NULL,'PARENT','','','root','[]',1),(2,1,1,'CHILD','','','text','[]',1)""")

    def enforce(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")

    sa.event.listen(sa.Engine, "connect", enforce)
    try:
        for target in (HEAD, V8, V7, HEAD):
            if target in (V7, V8):
                command.downgrade(cfg, target)
            else:
                command.upgrade(cfg, target)
            with engine.connect() as conn:
                assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
                assert conn.exec_driver_sql(
                    "SELECT id,parent_chunk_id FROM t_knowledge_chunk ORDER BY id"
                ).all() == [(1, None), (2, 1)]
    finally:
        sa.event.remove(sa.Engine, "connect", enforce)


def test_lifecycle_mysql_offline_sql():
    from io import StringIO
    from runpy import run_path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    output = StringIO()
    ctx = MigrationContext.configure(
        dialect_name="mysql", opts={"as_sql": True, "output_buffer": output}
    )
    migration = run_path(
        str(Path(__file__).resolve().parents[2] / "alembic/versions/0008_rag_doc_lifecycle.py")
    )
    with Operations.context(ctx):
        migration["upgrade"]()
        migration["downgrade"]()
    sql = output.getvalue()
    assert "CREATE TRIGGER" not in sql and "TEXT NOT NULL DEFAULT" not in sql
    assert "UNIQUE (pmid)" in sql and "UNIQUE (source_origin, external_id)" in sql
    assert "DROP FOREIGN KEY fk_doc_deleted_by" in sql


def test_academic_mysql_offline_sql():
    from io import StringIO
    from runpy import run_path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    output = StringIO()
    ctx = MigrationContext.configure(
        dialect_name="mysql", opts={"as_sql": True, "output_buffer": output}
    )
    script = run_path(
        str(
            Path(__file__).resolve().parents[2]
            / "alembic/versions/0009_pubmed_academic_metadata.py"
        )
    )
    with Operations.context(ctx):
        script["upgrade"]()
        script["downgrade"]()
    sql = output.getvalue()
    assert "VARCHAR(512)" in sql and "VARCHAR(200)" in sql
    assert "CREATE TRIGGER" not in sql and "TEXT NOT NULL DEFAULT" not in sql
    assert "CREATE INDEX" not in sql and "UNIQUE" not in sql


def test_demo_upgrade_backfill_and_rollback(migration):
    cfg, engine = migration
    command.upgrade(cfg, V9)
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        for n, kind in enumerate(
            ["DIABETIC_FOOT", "POST_OP_SSI", "PRESSURE_ULCER", "DRUG_RESISTANT", "DIABETIC_FOOT"], 1
        ):
            conn.execute(_patient(f"PT-2026-10{n}"))
            conn.execute(_wound(n, f"W{n}").values(wound_type=kind))
            conn.execute(devices.insert().values(device_uid=f"ESP32-WM-10{n}"))
            conn.execute(
                TABLES["t_patch"]
                .insert()
                .values(patch_sn=f"PATCH-WM-10{n}", batch_no="B", status="IN_USE")
            )
            conn.execute(_session(n, n))
        conn.execute(_reading(0))
    command.upgrade(cfg, HEAD)
    policy = TABLES["t_demo_patch_policy"]
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        for table in (patients, devices, TABLES["t_patch"], sessions):
            assert conn.scalars(sa.select(table.c.is_simulated).order_by(table.c.id)).all() == [
                True
            ] * 4 + [False]
        assert conn.scalars(
            sa.select(policy.c.demo_time_offset_seconds).order_by(policy.c.wound_id)
        ).all() == [0, 64800, -122400, -57600]
        assert conn.scalar(sa.select(TABLES["t_demo_runtime_config"].c.config_value)) == "true"
        for wid in (1, 9999):
            with pytest.raises(sa.exc.IntegrityError):
                conn.execute(
                    policy.insert().values(
                        patient_id=1,
                        wound_id=wid,
                        preset_key="test",
                        default_used_hours=0,
                        default_scenario="NORMAL_HEALING",
                    )
                )
    command.downgrade(cfg, V9)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        assert conn.scalar(sa.select(readings.c.session_id)) == 1
        assert policy.name not in sa.inspect(conn).get_table_names()


def test_demo_upgrade_after_manual_spare_patch(migration):
    cfg, engine = migration
    command.upgrade(cfg, V9)
    patches = TABLES["t_patch"]
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.execute(_patient("PT-2026-103"))
        conn.execute(_wound(1, "WD-PU-103").values(wound_type="PRESSURE_ULCER"))
        conn.execute(devices.insert().values(device_uid="ESP32-WM-103"))
        for suffix, status in (("103", "REPLACED"), ("201", "IN_USE"), ("202", "UNUSED")):
            conn.execute(
                patches.insert().values(patch_sn=f"PATCH-WM-{suffix}", batch_no="B", status=status)
            )
        conn.execute(_session(1, 1, "CLOSED", None))
        conn.execute(_session(1, 1).values(patch_id=2))
        started = conn.scalar(sa.select(sessions.c.started_at).where(sessions.c.patch_id == 2))

    command.upgrade(cfg, HEAD)
    policy = TABLES["t_demo_patch_policy"]
    with engine.connect() as conn:
        assert conn.scalar(sa.select(patients.c.is_simulated))
        assert conn.scalar(sa.select(devices.c.is_simulated))
        assert conn.scalars(sa.select(patches.c.is_simulated).order_by(patches.c.id)).all() == [
            False,
            True,
            False,
        ]
        assert conn.execute(
            sa.select(sessions.c.is_simulated, sessions.c.started_at).where(
                sessions.c.patch_id == 2
            )
        ).one() == (True, started)
        assert conn.execute(
            sa.select(policy.c.patient_id, policy.c.wound_id, policy.c.demo_time_offset_seconds)
        ).one() == (1, 1, 0)


def test_telemetry_isolation_lacs_0013_backfill_constraints_and_roundtrip(migration):
    """Upgrade 0012 -> 0013 backfills the stream, swaps uniqueness and reverses cleanly."""
    cfg, engine = migration
    command.upgrade(cfg, V12)
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        _seed(conn)
        conn.execute(_session(1, 1))
        conn.execute(_reading(0).values(data_source="SIMULATOR"))
        conn.execute(_reading(0).values(data_source="HARDWARE_WIFI", seq_no=1))
        reading_ids = list(conn.scalars(sa.select(readings.c.id).order_by(readings.c.id)))
        assert len(reading_ids) == 2
        conn.execute(
            TABLES["t_kinetics_assessment"]
            .insert()
            .values(
                reading_id=reading_ids[0],
                session_id=1,
                lacs_release_rate_pct=26.5,
                zfms_pod_activity=20.0,
                zfms_sod_activity=80.0,
                wound_stage="PROLIFERATION",
                risk_score=10,
            )
        )
        conn.execute(
            TABLES["t_alert"]
            .insert()
            .values(
                session_id=1,
                reading_id=reading_ids[0],
                severity="WARNING",
                metric_name="ph",
                metric_value="8.0 pH",
                threshold_desc="test",
                title="test",
                recommendation="test",
            )
        )

    def enforce_fk(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")

    sa.event.listen(sa.Engine, "connect", enforce_fk)
    try:
        command.upgrade(cfg, HEAD)
    finally:
        sa.event.remove(sa.Engine, "connect", enforce_fk)

    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == HEAD
        inspector = sa.inspect(conn)
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        assert conn.execute(
            sa.select(readings.c.data_source, readings.c.source_stream).order_by(readings.c.id)
        ).all() == [("SIMULATOR", "SIMULATOR"), ("HARDWARE_WIFI", "CLINICAL")]
        assert conn.scalar(sa.select(sa.func.count()).select_from(TABLES["t_alert"])) == 1
        assert (
            conn.scalar(sa.select(sa.func.count()).select_from(TABLES["t_kinetics_assessment"]))
            == 1
        )
        assert conn.execute(
            sa.select(
                sessions.c.lacs_integral_source_mode,
                sessions.c.lacs_last_assessed_at,
                sessions.c.lacs_last_assessment_id,
                sessions.c.lacs_last_release_rate_pct,
            )
        ).one() == ("", None, None, None)
        unique_keys = _unique(inspector, "t_sensor_reading")
        assert ("session_id", "source_stream", "seq_epoch", "seq_no") in unique_keys
        assert ("session_id", "seq_epoch", "seq_no") not in unique_keys
        indexes = {
            idx["name"]: idx["column_names"] for idx in inspector.get_indexes("t_sensor_reading")
        }
        assert indexes["idx_reading_session_stream_time"] == [
            "session_id",
            "source_stream",
            "recorded_at",
        ]

    # The new key permits the same seq within two streams, but never within one stream.
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.execute(
            _reading(0).values(
                data_source="HARDWARE_WIFI",
                source_stream="CLINICAL",
            )
        )
    with pytest.raises(sa.exc.IntegrityError, match="source_stream"), engine.begin() as conn:
        conn.execute(
            _reading(0).values(
                data_source="HARDWARE_WIFI",
                source_stream="CLINICAL",
            )
        )

    # Downgrade must refuse to collapse cross-stream duplicate sequence numbers.
    with engine.connect() as conn:
        assert (
            conn.exec_driver_sql(
                "SELECT COUNT(*) FROM (SELECT 1 FROM t_sensor_reading "
                "GROUP BY session_id, seq_epoch, seq_no HAVING COUNT(*) > 1)"
            ).scalar_one()
            > 0
        )
    with pytest.raises(RuntimeError, match="Cannot downgrade 0013"):
        command.downgrade(cfg, V12)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "DELETE FROM t_sensor_reading WHERE session_id = 1 "
                "AND source_stream = 'CLINICAL' AND seq_no = 0"
            )
        )

    command.downgrade(cfg, V12)
    with engine.connect() as conn:
        inspector = sa.inspect(conn)
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        assert "source_stream" not in {c["name"] for c in inspector.get_columns("t_sensor_reading")}
        assert {
            "lacs_integral_source_mode",
            "lacs_last_assessed_at",
            "lacs_last_assessment_id",
            "lacs_last_release_rate_pct",
        }.isdisjoint({c["name"] for c in inspector.get_columns("t_monitoring_session")})
        assert ("session_id", "seq_epoch", "seq_no") in _unique(inspector, "t_sensor_reading")
        assert conn.scalar(sa.select(sa.func.count()).select_from(readings)) == 2

    command.upgrade(cfg, HEAD)
    with engine.connect() as conn:
        assert conn.execute(
            sa.select(readings.c.data_source, readings.c.source_stream).order_by(readings.c.id)
        ).all() == [("SIMULATOR", "SIMULATOR"), ("HARDWARE_WIFI", "CLINICAL")]


def test_telemetry_isolation_lacs_0013_mysql_offline_sql():
    from io import StringIO
    from runpy import run_path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    output = StringIO()
    ctx = MigrationContext.configure(
        dialect_name="mysql", opts={"as_sql": True, "output_buffer": output}
    )
    script = run_path(
        str(
            Path(__file__).resolve().parents[2]
            / "alembic/versions/0013_telemetry_isolation_lacs.py"
        )
    )
    with Operations.context(ctx):
        script["upgrade"]()
        script["downgrade"]()
    sql = output.getvalue()
    assert "source_stream VARCHAR(16) NOT NULL DEFAULT 'CLINICAL'" in sql
    assert "UPDATE t_sensor_reading SET source_stream = 'SIMULATOR'" in sql
    assert sql.index("ADD CONSTRAINT uk_session_stream_epoch_seq") < sql.index(
        "DROP INDEX uk_session_epoch_seq"
    )
    assert sql.index("ADD CONSTRAINT uk_session_epoch_seq") < sql.index(
        "DROP INDEX uk_session_stream_epoch_seq"
    )
    assert "CREATE INDEX idx_reading_session_stream_time" in sql
    assert "lacs_last_assessment_id BIGINT" in sql
    assert "lacs_last_assessed_at DATETIME" in sql
    assert "lacs_last_release_rate_pct FLOAT" in sql
    assert "TEXT NOT NULL DEFAULT" not in sql
    assert "CREATE TRIGGER" not in sql


def test_batch_upload_lease_0014_upgrade_roundtrip(migration: tuple[Config, sa.Engine]) -> None:
    cfg, engine = migration
    command.upgrade(cfg, HEAD)
    inspector = sa.inspect(engine)
    columns = {c["name"] for c in inspector.get_columns("t_rag_import_session")}
    assert {"lease_owner", "lease_expires_at"} <= columns
    assert "t_rag_import_chunk" in inspector.get_table_names()
    indexes = {i["name"]: i["column_names"] for i in inspector.get_indexes("t_rag_import_session")}
    assert indexes["ix_t_rag_import_session_lease_owner"] == ["lease_owner"]
    assert indexes["ix_t_rag_import_session_lease_expires_at"] == ["lease_expires_at"]
    chunk_columns = {c["name"] for c in inspector.get_columns("t_rag_import_chunk")}
    assert chunk_columns == {
        "session_uid",
        "file_index",
        "chunk_index",
        "size_bytes",
        "sha256",
        "received_at",
    }
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        conn.exec_driver_sql(
            "INSERT INTO t_rag_import_session "
            "(uid, owner, status, expires_at, data) "
            "VALUES ('migration-lease', 1, 'PARSING', '2030-01-01 00:00:00', '{}')"
        )
        conn.exec_driver_sql(
            "INSERT INTO t_rag_import_chunk "
            "(session_uid, file_index, chunk_index, size_bytes, sha256, received_at) "
            "VALUES ('migration-lease', 0, 0, 3, 'abc', '2030-01-01 00:00:00')"
        )
        conn.exec_driver_sql("DELETE FROM t_rag_import_session WHERE uid = 'migration-lease'")
        assert conn.exec_driver_sql("SELECT count(*) FROM t_rag_import_chunk").scalar_one() == 0
    command.downgrade(cfg, V13)
    inspector = sa.inspect(engine)
    columns = {c["name"] for c in inspector.get_columns("t_rag_import_session")}
    assert "lease_owner" not in columns and "lease_expires_at" not in columns
    assert "t_rag_import_chunk" not in inspector.get_table_names()
    command.upgrade(cfg, HEAD)
    assert "t_rag_import_chunk" in sa.inspect(engine).get_table_names()


def test_demo_telemetry_maintenance_0015_upgrade_roundtrip(
    migration: tuple[Config, sa.Engine],
) -> None:
    cfg, engine = migration
    command.upgrade(cfg, HEAD)
    inspector = sa.inspect(engine)
    columns = {c["name"]: c for c in inspector.get_columns("t_demo_patch_policy")}
    assert {
        "auto_telemetry_enabled",
        "last_sampled_at",
        "last_sample_error",
        "sample_lease_owner",
        "sample_lease_expires_at",
        "demo_scenario_mode",
    } <= columns.keys()
    assert columns["auto_telemetry_enabled"]["nullable"] is False
    assert "1" in str(columns["auto_telemetry_enabled"].get("default"))
    assert columns["last_sampled_at"]["nullable"] is True
    assert columns["last_sample_error"]["nullable"] is True
    assert columns["sample_lease_owner"]["nullable"] is True
    assert columns["sample_lease_expires_at"]["nullable"] is True
    assert columns["demo_scenario_mode"]["nullable"] is False
    assert "STANDARD" in str(columns["demo_scenario_mode"].get("default"))
    indexes = {i["name"]: i["column_names"] for i in inspector.get_indexes("t_demo_patch_policy")}
    assert indexes["ix_t_demo_patch_policy_sample_lease_expires_at"] == ["sample_lease_expires_at"]
    command.downgrade(cfg, V14)
    inspector = sa.inspect(engine)
    assert "sample_lease_expires_at" not in {
        c["name"] for c in inspector.get_columns("t_demo_patch_policy")
    }
    assert "ix_t_demo_patch_policy_sample_lease_expires_at" not in {
        i["name"] for i in inspector.get_indexes("t_demo_patch_policy")
    }
    assert "t_rag_import_chunk" in inspector.get_table_names()
    command.upgrade(cfg, HEAD)
    assert "demo_scenario_mode" in {
        c["name"] for c in sa.inspect(engine).get_columns("t_demo_patch_policy")
    }


def test_demo_telemetry_maintenance_0015_mysql_offline_sql() -> None:
    from io import StringIO
    from runpy import run_path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    output = StringIO()
    ctx = MigrationContext.configure(
        dialect_name="mysql", opts={"as_sql": True, "output_buffer": output}
    )
    script = run_path(
        str(
            Path(__file__).resolve().parents[2]
            / "alembic/versions/0015_demo_telemetry_maintenance.py"
        )
    )
    with Operations.context(ctx):
        script["upgrade"]()
        script["downgrade"]()
    sql = output.getvalue()
    assert "auto_telemetry_enabled BOOL NOT NULL DEFAULT 1" in sql
    assert "sample_lease_expires_at DATETIME" in sql
    assert "sample_lease_owner VARCHAR(64)" in sql
    assert "last_sample_error VARCHAR(255)" in sql
    assert "demo_scenario_mode VARCHAR(24) NOT NULL DEFAULT 'STANDARD'" in sql
    assert "CREATE INDEX ix_t_demo_patch_policy_sample_lease_expires_at" in sql
    assert "DROP COLUMN demo_scenario_mode" in sql
    assert "DROP INDEX ix_t_demo_patch_policy_sample_lease_expires_at" in sql
    assert "CREATE TRIGGER" not in sql
    assert "TEXT NOT NULL DEFAULT" not in sql
