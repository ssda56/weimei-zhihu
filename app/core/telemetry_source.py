"""Telemetry stream identity shared by ORM validators and the ingest pipeline."""

from typing import Literal

SIMULATOR_SOURCE: str = "SIMULATOR"
TelemetrySourceStream = Literal["SIMULATOR", "CLINICAL"]


def telemetry_source_stream(data_source: str) -> TelemetrySourceStream:
    """Map any telemetry provenance to its isolated Kalman / sequence stream.

    Every non-SIMULATOR source (HARDWARE_WIFI, HARDWARE_BLE, MANUAL and any future
    clinical source) belongs to the CLINICAL stream.  Kalman state, sequence epochs,
    deduplication and ordering are never shared between the two streams.
    """
    return "SIMULATOR" if str(data_source).upper() == SIMULATOR_SOURCE else "CLINICAL"
