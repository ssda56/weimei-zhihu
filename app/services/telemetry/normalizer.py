"""Calibration (cal-mxene-v1.0), per-session 1D Kalman filtering & 6-metric quality gate."""

import math
from collections import OrderedDict
from dataclasses import dataclass

from app.core.metrics import METRIC_REGISTRY
from app.schemas.common import QualityStatus
from app.services.data_provenance import telemetry_source_stream
from app.services.telemetry.schemas import NormalizedReading, ParsedFrame, RawTelemetryEnvelope

CALIBRATION_VERSION = "cal-mxene-v1.0"
DEFAULT_MAX_KALMAN_ENTRIES = 4096

# Physical plausibility bounds for each calibrated biomarker.
PHYSICAL_BOUNDS: dict[str, tuple[float, float]] = {
    "ph": (3.5, 11.0),
    "ros": (0.0, 1500.0),
    "glucose": (0.0, 40.0),
    "temp": (25.0, 45.0),
    "humidity": (5.0, 100.0),
    "conductivity": (0.1, 30.0),
}

# 1D Kalman noise parameters (Q: process variance, R: measurement variance) per biomarker.
KALMAN_PARAMS: dict[str, tuple[float, float]] = {
    "ph": (0.015, 0.04),
    "ros": (18.0, 35.0),
    "glucose": (0.08, 0.20),
    "temp": (0.02, 0.05),
    "humidity": (0.6, 1.8),
    "conductivity": (0.08, 0.22),
}


@dataclass(slots=True)
class ScalarKalmanState:
    """1D Kalman filter state for one (session_id, source_stream, metric_key) stream."""

    x_hat: float
    p_cov: float


class DeviceKalmanBank:
    """Maintains isolated 1D Kalman states keyed by `(session_id, source_stream, metric_key)`.

    Uses a bounded LRU cache (`max_entries`) so closed sessions cannot accumulate indefinitely
    in long-running processes, while preventing old-patch/old-patient states from skewing
    new monitoring sessions on the same reusable ESP32-S3 device.
    """

    def __init__(self, max_entries: int = DEFAULT_MAX_KALMAN_ENTRIES) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        self._max_entries = max_entries
        self._states: OrderedDict[tuple[int, str, str], ScalarKalmanState] = OrderedDict()

    @property
    def entry_count(self) -> int:
        """Return number of active `(session_id, metric_key)` states currently tracked."""
        return len(self._states)

    def compute_candidate(
        self,
        session_id: int,
        metric_key: str,
        measurement: float,
        source_stream: str = "CLINICAL",
    ) -> tuple[float, ScalarKalmanState]:
        """Compute a side-effect-free candidate for `(session_id, source_stream, metric_key)`.

        Reads the current committed state without modifying `self._states` or LRU ordering.
        """
        key = (session_id, telemetry_source_stream(source_stream), metric_key)
        state = self._states.get(key)
        q_var, r_var = KALMAN_PARAMS.get(metric_key, (0.05, 0.1))

        if state is None:
            return measurement, ScalarKalmanState(x_hat=measurement, p_cov=r_var)

        p_pred = state.p_cov + q_var
        gain = p_pred / (p_pred + r_var)
        x_new = state.x_hat + gain * (measurement - state.x_hat)
        p_new = (1.0 - gain) * p_pred
        return x_new, ScalarKalmanState(x_hat=x_new, p_cov=p_new)

    def commit_candidate(
        self,
        session_id: int,
        candidates: dict[str, ScalarKalmanState],
        source_stream: str = "CLINICAL",
    ) -> None:
        """Publish candidates only into this frame's source-stream Kalman partition."""
        if not candidates:
            return
        stream = telemetry_source_stream(source_stream)
        for metric_key, next_state in candidates.items():
            key = (session_id, stream, metric_key)
            self._states[key] = ScalarKalmanState(
                x_hat=next_state.x_hat,
                p_cov=next_state.p_cov,
            )
            self._states.move_to_end(key)
            while len(self._states) > self._max_entries:
                self._states.popitem(last=False)

    def filter_value(
        self,
        session_id: int,
        metric_key: str,
        measurement: float,
        source_stream: str = "CLINICAL",
    ) -> float:
        """Apply and immediately commit one step inside the selected source stream."""
        x_new, candidate = self.compute_candidate(
            session_id, metric_key, measurement, source_stream
        )
        self.commit_candidate(session_id, {metric_key: candidate}, source_stream)
        return x_new

    def reset_session(self, session_id: int) -> None:
        """Clear all metric filter states for a session across BOTH source streams."""
        stale_keys = [k for k in self._states if k[0] == session_id]
        for k in stale_keys:
            self._states.pop(k, None)

    def clear_all(self) -> None:
        """Clear all session Kalman states."""
        self._states.clear()

    def snapshot_session(
        self, session_id: int, source_stream: str = "CLINICAL"
    ) -> dict[str, float]:
        """Return current estimates for one session stream (diagnostics/tests)."""
        stream = telemetry_source_stream(source_stream)
        return {
            metric_key: state.x_hat
            for (sid, state_stream, metric_key), state in self._states.items()
            if sid == session_id and state_stream == stream
        }


def calibrate_frame(frame: ParsedFrame) -> dict[str, float]:
    """Map AD5940/OPA377/NTC raw signals to physical biomarkers using `cal-mxene-v1.0`."""
    ph_val = 7.0 - (frame.raw_ph_ocp_mv / 59.16)
    glucose_val = frame.raw_glucose_na / 12.5
    ros_val = frame.raw_ros_dpv_na * 0.5
    temp_val = frame.temp_c

    imp = frame.raw_ide_impedance_ohm
    if imp <= 10.0:
        conductivity_val = 99.0
        humidity_val = 120.0
    elif imp >= 55000.0:
        conductivity_val = 0.0
        humidity_val = 0.0
    else:
        conductivity_val = 6500.0 / imp
        humidity_val = max(5.0, min(100.0, 160.0 - 31.0 * math.log10(imp)))

    return {
        "ph": ph_val,
        "ros": ros_val,
        "glucose": glucose_val,
        "temp": temp_val,
        "humidity": humidity_val,
        "conductivity": conductivity_val,
    }


def evaluate_quality(
    frame: ParsedFrame,
    calibrated: dict[str, float],
) -> tuple[QualityStatus, dict[str, QualityStatus], list[str]]:
    """Compute overall quality_status, per-metric quality map, and diagnostic quality flags."""
    metric_quality: dict[str, QualityStatus] = {key: QualityStatus.VALID for key in METRIC_REGISTRY}
    flags: list[str] = []

    if not frame.crc_verified:
        flags.append("CRC_VERIFICATION_FAILED")
        for key in metric_quality:
            metric_quality[key] = QualityStatus.INVALID

    # Check dual-TMUX1108 electrode health channels
    mux_to_metrics: dict[str, tuple[str, ...]] = {
        "ph": ("ph",),
        "ros": ("ros",),
        "glucose": ("glucose",),
        "ide": ("humidity", "conductivity"),
    }
    for channel, targets in mux_to_metrics.items():
        ch_state = str(frame.mux_channel_health.get(channel, "OK")).upper()
        if ch_state == "OPEN":
            flags.append(f"MUX_{channel.upper()}_OPEN_CIRCUIT")
            for target in targets:
                metric_quality[target] = QualityStatus.INVALID
        elif ch_state == "HIGH_Z":
            flags.append(f"MUX_{channel.upper()}_HIGH_IMPEDANCE")
            for target in targets:
                if metric_quality[target] != QualityStatus.INVALID:
                    metric_quality[target] = QualityStatus.SUSPECT

    # Check IDE electrode impedance range
    if frame.raw_ide_impedance_ohm <= 20.0 or frame.raw_ide_impedance_ohm >= 50000.0:
        flags.append("IDE_ELECTRODE_FAULT")
        metric_quality["humidity"] = QualityStatus.INVALID
        metric_quality["conductivity"] = QualityStatus.INVALID

    # Check physical bounds per biomarker
    for key, (low, high) in PHYSICAL_BOUNDS.items():
        val = calibrated[key]
        if val < low or val > high:
            flags.append(f"{key.upper()}_OUT_OF_PHYSICAL_RANGE")
            metric_quality[key] = QualityStatus.INVALID

    # Low battery degrades measurement confidence to SUSPECT
    if frame.battery_pct < 15 or frame.battery_mv < 3450:
        flags.append("LOW_BATTERY_VOLTAGE")
        for key, q in metric_quality.items():
            if q == QualityStatus.VALID:
                metric_quality[key] = QualityStatus.SUSPECT

    # Overall status aggregation
    if any(q == QualityStatus.INVALID for q in metric_quality.values()):
        overall = QualityStatus.INVALID
    elif any(q == QualityStatus.SUSPECT for q in metric_quality.values()) or flags:
        overall = QualityStatus.SUSPECT
    else:
        overall = QualityStatus.VALID

    return overall, metric_quality, sorted(set(flags))


class TelemetryNormalizer:
    """Calibrates raw signals, runs session Kalman filter, and attaches 6-metric quality tags."""

    def __init__(self, kalman_bank: DeviceKalmanBank | None = None) -> None:
        self.kalman_bank = kalman_bank or DeviceKalmanBank()

    def normalize_with_candidate(
        self,
        *,
        session_id: int,
        frame: ParsedFrame,
        envelope: RawTelemetryEnvelope,
        device_id: int | None = None,
        allow_kalman_update: bool = True,
    ) -> tuple[NormalizedReading, dict[str, ScalarKalmanState]]:
        """Normalize a frame and return `(NormalizedReading, kalman_candidates)` without mutation.

        When `overall_quality == QualityStatus.INVALID` or `allow_kalman_update=False`
        (e.g., historical/out-of-order backfill), `kalman_candidates` is guaranteed empty,
        the online Kalman state is neither read nor modified, and all 6 biomarkers retain
        their calibrated raw values while preserving full 6-metric quality evaluation.
        """
        _ = device_id  # Retained as optional parameter for caller compatibility; keyed by session.
        source_stream = telemetry_source_stream(envelope.data_source)
        calibrated = calibrate_frame(frame)
        overall_quality, metric_quality, flags = evaluate_quality(frame, calibrated)

        filtered: dict[str, float] = {}
        candidates: dict[str, ScalarKalmanState] = {}
        if overall_quality == QualityStatus.INVALID or not allow_kalman_update:
            for key, spec in METRIC_REGISTRY.items():
                filtered[key] = round(calibrated[key], spec.precision)
        else:
            for key, spec in METRIC_REGISTRY.items():
                raw_phys = calibrated[key]
                if metric_quality[key] == QualityStatus.INVALID:
                    filtered[key] = round(raw_phys, spec.precision)
                else:
                    smoothed, candidate = self.kalman_bank.compute_candidate(
                        session_id, key, raw_phys, source_stream
                    )
                    filtered[key] = round(smoothed, spec.precision)
                    candidates[key] = candidate

        recorded_at = frame.captured_at or envelope.captured_at or envelope.received_at

        reading = NormalizedReading(
            session_id=session_id,
            seq_no=frame.seq_no,
            recorded_at=recorded_at,
            ph_value=filtered["ph"],
            ros_umol=filtered["ros"],
            glucose_mmol=filtered["glucose"],
            temp_c=filtered["temp"],
            humidity_pct=filtered["humidity"],
            conductivity_ms=filtered["conductivity"],
            raw_ph_ocp_mv=frame.raw_ph_ocp_mv,
            raw_glucose_na=frame.raw_glucose_na,
            raw_ros_dpv_na=frame.raw_ros_dpv_na,
            raw_ide_impedance_ohm=frame.raw_ide_impedance_ohm,
            raw_hex_frame=frame.raw_hex_frame,
            data_source=envelope.data_source,
            source_stream=source_stream,
            calibration_version=CALIBRATION_VERSION,
            quality_status=overall_quality,
            metric_quality=metric_quality,
            quality_flags=flags,
        )
        return reading, candidates

    def normalize(
        self,
        *,
        session_id: int,
        frame: ParsedFrame,
        envelope: RawTelemetryEnvelope,
        device_id: int | None = None,
    ) -> NormalizedReading:
        """Transform a ParsedFrame and immediately commit Kalman candidates (standalone helper)."""
        reading, candidates = self.normalize_with_candidate(
            session_id=session_id,
            frame=frame,
            envelope=envelope,
            device_id=device_id,
        )
        if candidates:
            self.kalman_bank.commit_candidate(
                session_id, candidates, telemetry_source_stream(envelope.data_source)
            )
        return reading
