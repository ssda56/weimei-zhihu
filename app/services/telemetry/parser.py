"""Schematic V1.0 protocol parser: 20-byte 0xAA55 CRC16-MODBUS binary frame & JSON payloads."""

import math
import struct
from datetime import datetime
from typing import Any, Literal, cast

from app.models.base import to_mysql_naive
from app.services.telemetry.schemas import ParsedFrame, RawTelemetryEnvelope

FRAME_HEADER = 0xAA55
FRAME_STRUCT = struct.Struct(">HHhhhHhBHBH")  # 20 bytes exact
FRAME_SIZE = FRAME_STRUCT.size  # 20

CHARGING_DECODE: dict[int, Literal["CHARGING", "FULL", "DISCHARGING"]] = {
    0: "DISCHARGING",
    1: "CHARGING",
    2: "FULL",
}
CHARGING_ENCODE: dict[str, int] = {
    "DISCHARGING": 0,
    "CHARGING": 1,
    "FULL": 2,
}


class TelemetryParseError(ValueError):
    """Raised when a binary 20B frame fails framing/CRC-16 checks or JSON payload is malformed."""


def crc16_modbus(data: bytes) -> int:
    """Compute standard CRC-16/MODBUS (poly=0xA001, init=0xFFFF)."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x0001:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def encode_chrg_mux_flags(
    charging_state: str = "DISCHARGING",
    mux_channel_health: dict[str, str] | None = None,
) -> int:
    """Pack TP4056 charging bits (0..1) and dual-TMUX1108 health flags (2..6) into 1 byte."""
    flags = CHARGING_ENCODE.get(charging_state.upper(), 0) & 0x03
    health = mux_channel_health or {}
    channels = ("glucose", "ros", "ph", "ide")
    has_open = False
    for idx, ch in enumerate(channels):
        state = str(health.get(ch, "OK")).upper()
        if state in {"HIGH_Z", "OPEN"}:
            flags |= 1 << (2 + idx)
        if state == "OPEN":
            has_open = True
    if has_open:
        flags |= 1 << 6
    return flags & 0xFF


def decode_chrg_mux_flags(
    flags: int,
) -> tuple[Literal["CHARGING", "FULL", "DISCHARGING"], dict[str, str]]:
    """Unpack 1-byte TP4056 + dual-TMUX1108 status flags."""
    charging = CHARGING_DECODE.get(flags & 0x03, "DISCHARGING")
    is_open = bool(flags & (1 << 6))
    channels = ("glucose", "ros", "ph", "ide")
    health: dict[str, str] = {}
    for idx, ch in enumerate(channels):
        faulted = bool(flags & (1 << (2 + idx)))
        if faulted:
            health[ch] = "OPEN" if is_open else "HIGH_Z"
        else:
            health[ch] = "OK"
    return charging, health


def _finite_number(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"'{name}' must be a finite number")
    return float(value)


def _conductivity_impedance(conductivity_ms: float) -> float:
    if _finite_number("conductivity_ms", conductivity_ms) <= 0:
        raise ValueError("'conductivity_ms' must be positive")
    return _finite_number("IDE impedance", 6500.0 / conductivity_ms)


def conductivity_to_humidity(conductivity_ms: float) -> float:
    imp = _conductivity_impedance(conductivity_ms)
    return max(5.0, min(100.0, 160.0 - 31.0 * math.log10(imp)))


def _humidity_impedance(humidity_pct: float) -> float:
    _finite_number("humidity_pct", humidity_pct)
    imp = 10.0 ** ((160.0 - humidity_pct) / 31.0)
    if imp == 0:
        raise ValueError("Humidity outside convertible range")
    return _finite_number("IDE impedance", imp)


def humidity_to_conductivity(humidity_pct: float) -> float:
    return _finite_number("conductivity_ms", 6500.0 / _humidity_impedance(humidity_pct))


def physical_to_raw_signals(
    *,
    ph_value: float,
    ros_umol: float,
    glucose_mmol: float,
    conductivity_ms: float | None = None,
    humidity_pct: float | None = None,
    ide_control: Literal["conductivity", "humidity"] = "conductivity",
) -> tuple[float, float, float, float]:
    """Inverse-calibrate physical biomarkers to AD5940/OPA377 raw signals (cal-mxene-v1.0)."""
    raw_ph_ocp_mv = round((7.0 - ph_value) * 59.16, 1)
    raw_glucose_na = round(glucose_mmol * 12.5, 1)
    raw_ros_dpv_na = round(ros_umol * 2.0, 1)
    if humidity_pct is not None:
        _finite_number("humidity_pct", humidity_pct)
    if conductivity_ms is not None:
        raw_ide_ohm = _conductivity_impedance(conductivity_ms)
    elif humidity_pct is None:
        raise ValueError("Either 'conductivity_ms' or 'humidity_pct' must be provided")
    if humidity_pct is not None and (conductivity_ms is None or ide_control == "humidity"):
        raw_ide_ohm = _humidity_impedance(humidity_pct)
    return raw_ph_ocp_mv, raw_glucose_na, raw_ros_dpv_na, raw_ide_ohm


def encode_hex20_frame(
    *,
    seq_no: int,
    raw_ph_ocp_mv: float,
    raw_glucose_na: float,
    raw_ros_dpv_na: float,
    raw_ide_impedance_ohm: float,
    temp_c: float,
    battery_pct: int = 92,
    battery_mv: int = 4080,
    charging_state: str = "DISCHARGING",
    mux_channel_health: dict[str, str] | None = None,
    corrupt_crc: bool = False,
) -> str:
    """Encode a 20-byte big-endian Schematic V1.0 hex frame with CRC16-MODBUS."""
    ph_i16 = max(-32768, min(32767, round(raw_ph_ocp_mv)))
    glu_i16 = max(-32768, min(32767, round(raw_glucose_na)))
    ros_i16 = max(-32768, min(32767, round(raw_ros_dpv_na)))
    ide_u16 = max(0, min(65535, round(raw_ide_impedance_ohm)))
    temp_i16 = max(-32768, min(32767, round(temp_c * 100.0)))
    soc_u8 = max(0, min(100, int(battery_pct)))
    mv_u16 = max(0, min(65535, int(battery_mv)))
    flags_u8 = encode_chrg_mux_flags(charging_state, mux_channel_health)

    body = struct.pack(
        ">HHhhhHhBHB",
        FRAME_HEADER,
        seq_no & 0xFFFF,
        ph_i16,
        glu_i16,
        ros_i16,
        ide_u16,
        temp_i16,
        soc_u8,
        mv_u16,
        flags_u8,
    )
    crc = crc16_modbus(body)
    if corrupt_crc:
        crc ^= 0x00FF
    frame = body + struct.pack(">H", crc)
    return frame.hex().upper()


def parse_hex20_frame(device_uid: str, raw_hex: str) -> ParsedFrame:
    """Decode and strictly verify a 20-byte 0xAA55 CRC16-MODBUS hex frame."""
    cleaned = raw_hex.strip().replace(" ", "").replace("0x", "").replace("0X", "")
    try:
        raw_bytes = bytes.fromhex(cleaned)
    except ValueError as exc:
        raise TelemetryParseError("Invalid hexadecimal telemetry frame") from exc

    if len(raw_bytes) != FRAME_SIZE:
        raise TelemetryParseError(
            f"Telemetry hex frame must be exactly {FRAME_SIZE} bytes, got {len(raw_bytes)}"
        )

    (
        header,
        seq_no,
        ph_mv,
        glu_na,
        ros_na,
        ide_ohm,
        temp_centi,
        battery_pct,
        battery_mv,
        flags,
        received_crc,
    ) = FRAME_STRUCT.unpack(raw_bytes)

    if header != FRAME_HEADER:
        raise TelemetryParseError(
            f"Invalid frame header 0x{header:04X}; expected 0x{FRAME_HEADER:04X}"
        )

    expected_crc = crc16_modbus(raw_bytes[:-2])
    if received_crc != expected_crc:
        raise TelemetryParseError(
            f"CRC16-MODBUS verification failed (received=0x{received_crc:04X}, "
            f"expected=0x{expected_crc:04X})"
        )

    charging_state, mux_health = decode_chrg_mux_flags(flags)
    return ParsedFrame(
        device_uid=device_uid,
        seq_no=int(seq_no),
        raw_ph_ocp_mv=float(ph_mv),
        raw_glucose_na=float(glu_na),
        raw_ros_dpv_na=float(ros_na),
        raw_ide_impedance_ohm=float(ide_ohm),
        temp_c=round(temp_centi / 100.0, 2),
        battery_pct=int(battery_pct),
        battery_mv=int(battery_mv),
        charging_state=charging_state,
        mux_channel_health=mux_health,
        raw_hex_frame=raw_bytes.hex().upper(),
        crc_verified=True,
    )


def _integer(name: str, value: object, minimum: int = 0, maximum: int = 65535) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"'{name}' must be an integer between {minimum} and {maximum}")
    return value


def _parse_json_payload(device_uid: str, payload: dict[str, Any]) -> ParsedFrame:
    try:
        return _decode_json(device_uid, payload)
    except (ValueError, ArithmeticError, TypeError) as exc:
        raise TelemetryParseError(str(exc)) from exc


def _decode_json(device_uid: str, payload: dict[str, Any]) -> ParsedFrame:
    seq_no = _integer("seq_no", payload.get("seq_no"))
    battery_pct = _integer("battery_pct", payload.get("battery_pct", 90), maximum=100)
    battery_mv = _integer("battery_mv", payload.get("battery_mv", 4060))
    boot_epoch = payload.get("boot_epoch")
    if boot_epoch is not None:
        _integer("boot_epoch", boot_epoch, maximum=2147483647)
    parsed_session_id = payload.get("session_id")
    if parsed_session_id is not None:
        _integer("session_id", parsed_session_id, 1, 2**63 - 1)

    charging = payload.get("charging_state", "DISCHARGING")
    if not isinstance(charging, str) or charging.upper() not in CHARGING_ENCODE:
        raise ValueError("Invalid charging_state")
    charging_state = cast(Literal["CHARGING", "FULL", "DISCHARGING"], charging.upper())
    mux_health = dict.fromkeys(("glucose", "ros", "ph", "ide"), "OK")
    health = payload.get("mux_channel_health", {})
    if not isinstance(health, dict):
        raise ValueError("mux_channel_health must be an object")
    for key, value in health.items():
        if (
            key not in mux_health
            or not isinstance(value, str)
            or value.upper() not in {"OK", "HIGH_Z", "OPEN"}
        ):
            raise ValueError("Invalid mux_channel_health channel or state")
        mux_health[key] = value.upper()

    def number(key: str) -> float:
        return _finite_number(key, payload.get(key))

    temp_c = number("temp_c")
    raw_keys = ("raw_ph_ocp_mv", "raw_glucose_na", "raw_ros_dpv_na", "raw_ide_impedance_ohm")
    if any(key in payload for key in raw_keys):
        raw_ph, raw_glu, raw_ros, raw_ide = map(number, raw_keys)
    else:
        raw_ph, raw_glu, raw_ros, raw_ide = physical_to_raw_signals(
            ph_value=number("ph_value"),
            ros_umol=number("ros_umol"),
            glucose_mmol=number("glucose_mmol"),
            conductivity_ms=number("conductivity_ms")
            if payload.get("conductivity_ms") is not None
            else None,
            humidity_pct=number("humidity_pct")
            if payload.get("humidity_pct") is not None
            else None,
        )

    hex_frame = encode_hex20_frame(
        seq_no=seq_no,
        raw_ph_ocp_mv=raw_ph,
        raw_glucose_na=raw_glu,
        raw_ros_dpv_na=raw_ros,
        raw_ide_impedance_ohm=raw_ide,
        temp_c=temp_c,
        battery_pct=battery_pct,
        battery_mv=battery_mv,
        charging_state=charging_state,
        mux_channel_health=mux_health,
    )
    parsed_captured_at: datetime | None = None
    raw_captured = payload.get("captured_at")
    if isinstance(raw_captured, datetime):
        parsed_captured_at = to_mysql_naive(raw_captured)
    elif isinstance(raw_captured, str) and raw_captured.strip():
        try:
            iso_str = raw_captured.strip()
            if iso_str.endswith("Z"):
                iso_str = iso_str[:-1] + "+00:00"
            parsed_captured_at = to_mysql_naive(datetime.fromisoformat(iso_str))
        except ValueError as exc:
            raise ValueError("'captured_at' must be a valid ISO-8601 datetime") from exc
    elif raw_captured is not None:
        raise ValueError("'captured_at' must be a valid ISO-8601 datetime")

    return ParsedFrame(
        device_uid=device_uid,
        seq_no=seq_no,
        raw_ph_ocp_mv=raw_ph,
        raw_glucose_na=raw_glu,
        raw_ros_dpv_na=raw_ros,
        raw_ide_impedance_ohm=raw_ide,
        temp_c=round(temp_c, 2),
        battery_pct=battery_pct,
        battery_mv=battery_mv,
        charging_state=charging_state,
        mux_channel_health=mux_health,
        raw_hex_frame=hex_frame,
        crc_verified=True,
        boot_epoch=boot_epoch,
        session_id=parsed_session_id,
        captured_at=parsed_captured_at,
    )


def parse_envelope(envelope: RawTelemetryEnvelope) -> ParsedFrame:
    """Dispatch RawTelemetryEnvelope to binary 20B Hex parser or JSON parser."""
    if envelope.payload_format == "hex20":
        if not envelope.raw_hex:
            raise TelemetryParseError("payload_format='hex20' requires 'raw_hex'")
        frame = parse_hex20_frame(envelope.device_uid, envelope.raw_hex)
        return frame.model_copy(
            update={
                "boot_epoch": envelope.boot_epoch,
                "session_id": envelope.session_id,
                "captured_at": envelope.captured_at,
            }
        )
    if envelope.raw_json is None:
        raise TelemetryParseError("payload_format='json' requires 'raw_json'")
    frame = _parse_json_payload(envelope.device_uid, envelope.raw_json)
    return frame.model_copy(
        update={
            "boot_epoch": envelope.boot_epoch
            if envelope.boot_epoch is not None
            else frame.boot_epoch,
            "session_id": envelope.session_id
            if envelope.session_id is not None
            else frame.session_id,
            "captured_at": envelope.captured_at
            if envelope.captured_at is not None
            else frame.captured_at,
        }
    )
