"""Unified data provenance & simulator isolation policy across telemetry, clinical, and AI."""

from collections.abc import Iterable
from typing import Literal

REAL_TELEMETRY_SOURCES: frozenset[str] = frozenset({"HARDWARE_WIFI", "HARDWARE_BLE", "MANUAL"})
SIMULATOR_SOURCE: str = "SIMULATOR"
REAL_MEASUREMENT_SOURCE: str = "CLINICIAN_ENTRY"

DataContextMode = Literal["CLINICAL", "DEMO_SIMULATION", "EMPTY"]
SourcePolicy = Literal["auto", "real_only", "demo_sim_only"]
TelemetrySourceStream = Literal["SIMULATOR", "CLINICAL"]

CLINICAL_SOURCE_STREAM: str = "CLINICAL"
SIMULATOR_SOURCE_STREAM: str = "SIMULATOR"


def telemetry_source_stream(data_source: str) -> TelemetrySourceStream:
    """Map any telemetry provenance to its isolated Kalman / sequence stream.

    Every non-SIMULATOR source (HARDWARE_WIFI, HARDWARE_BLE, MANUAL and any future
    clinical source) belongs to the CLINICAL stream.  Kalman state, sequence epochs,
    deduplication and ordering are never shared between the two streams.
    """
    return "SIMULATOR" if str(data_source).upper() == SIMULATOR_SOURCE else "CLINICAL"


def is_real_telemetry_source(source: str) -> bool:
    """Return True when `source` represents a real clinical telemetry source (non-SIMULATOR)."""
    return source.upper() in REAL_TELEMETRY_SOURCES


def resolve_telemetry_context(
    sources: Iterable[str],
    *,
    policy: SourcePolicy = "auto",
) -> tuple[DataContextMode, frozenset[str]]:
    """Resolve the active data context mode and permitted telemetry source set.

    - `policy="real_only"`: strictly `("CLINICAL", REAL_TELEMETRY_SOURCES)`.
    - `policy="demo_sim_only"`: strictly `("DEMO_SIMULATION", {SIMULATOR_SOURCE})`.
    - `policy="auto"`: if any real telemetry source exists, isolate to `CLINICAL`
      (`REAL_TELEMETRY_SOURCES`); else if `SIMULATOR` exists, allow `DEMO_SIMULATION`;
      else `EMPTY` (defaulting allowed sources to `REAL_TELEMETRY_SOURCES`).
    """
    if policy == "real_only":
        return "CLINICAL", REAL_TELEMETRY_SOURCES
    if policy == "demo_sim_only":
        return "DEMO_SIMULATION", frozenset({SIMULATOR_SOURCE})

    normalized = {s.upper() for s in sources if s}
    if normalized & REAL_TELEMETRY_SOURCES:
        return "CLINICAL", REAL_TELEMETRY_SOURCES
    if SIMULATOR_SOURCE in normalized:
        return "DEMO_SIMULATION", frozenset({SIMULATOR_SOURCE})
    return "EMPTY", REAL_TELEMETRY_SOURCES


def resolve_measurement_context(
    sources: Iterable[str],
    *,
    policy: SourcePolicy = "auto",
) -> tuple[DataContextMode, frozenset[str]]:
    """Resolve permitted wound measurement sources (`CLINICIAN_ENTRY` vs `SIMULATOR`)."""
    real_set = frozenset({REAL_MEASUREMENT_SOURCE})
    sim_set = frozenset({SIMULATOR_SOURCE})

    if policy == "real_only":
        return "CLINICAL", real_set
    if policy == "demo_sim_only":
        return "DEMO_SIMULATION", sim_set

    normalized = {s.upper() for s in sources if s}
    if REAL_MEASUREMENT_SOURCE in normalized:
        return "CLINICAL", real_set
    if SIMULATOR_SOURCE in normalized:
        return "DEMO_SIMULATION", sim_set
    return "EMPTY", real_set


def resolve_series_provenance(
    sources: Iterable[str],
    *,
    is_measurement: bool = False,
) -> str:
    """Resolve canonical chart provenance from ALL distinct sources present in a plotted series.

    Never mislabels mixed real + simulated (or mixed hardware + manual) series as pure
    `LIVE_DEVICE` or `MANUAL_ENTRY`.
    """
    normalized = {s.upper() for s in sources if s}
    if not normalized:
        return "MANUAL_ENTRY" if is_measurement else "SIMULATED"

    if is_measurement:
        if normalized == {REAL_MEASUREMENT_SOURCE}:
            return "MANUAL_ENTRY"
        if normalized == {SIMULATOR_SOURCE}:
            return "SIMULATED"
        return "MIXED"

    hardware_set = {"HARDWARE_WIFI", "HARDWARE_BLE"}
    if normalized.issubset(hardware_set):
        return "LIVE_DEVICE"
    if normalized == {"MANUAL"}:
        return "MANUAL_ENTRY"
    if normalized == {SIMULATOR_SOURCE}:
        return "SIMULATED"
    return "MIXED"
