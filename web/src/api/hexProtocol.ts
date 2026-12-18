/**
 * Real V1.0 PCB Schematic 20-byte binary telemetry protocol encoder/verifier:
 * [Header 0xAA 0x55 (2B)] [SeqNo (2B)] [pH_OCP_mV (int16, 2B)] [Glucose_nA (int16, 2B)]
 * [ROS_DPV_nA (int16, 2B)] [IDE_Impedance_Ohm (uint16, 2B)] [NTC_Temp_0.01C (int16, 2B)]
 * [Battery_SOC_Pct (uint8, 1B)] [Battery_mV (uint16, 2B)] [Chrg_Mux_Flags (uint8, 1B)]
 * [CRC16-MODBUS (uint16, 2B)] => 20 Bytes
 */

export function crc16Modbus(bytes: Uint8Array): number {
  let crc = 0xffff;
  for (let i = 0; i < bytes.length; i += 1) {
    crc ^= bytes[i];
    for (let j = 0; j < 8; j += 1) {
      if ((crc & 0x0001) !== 0) {
        crc = (crc >>> 1) ^ 0xa001;
      } else {
        crc >>>= 1;
      }
    }
  }
  return crc & 0xffff;
}

export interface FrameEncodeInput {
  seqNo: number;
  phOcpMv: number;
  glucoseNa: number;
  rosDpvNa: number;
  ideImpedanceOhm: number;
  tempC: number;
  batteryPct: number;
  batteryMv: number;
  chrgMuxFlags: number;
  corruptCrc?: boolean;
}

export function encodeTelemetryHexFrame(input: FrameEncodeInput): string {
  const buf = new ArrayBuffer(20);
  const view = new DataView(buf);
  const bytes = new Uint8Array(buf);

  view.setUint8(0, 0xaa);
  view.setUint8(1, 0x55);
  view.setUint16(2, input.seqNo & 0xffff, false);
  view.setInt16(4, Math.max(-32768, Math.min(32767, Math.round(input.phOcpMv))), false);
  view.setInt16(6, Math.max(-32768, Math.min(32767, Math.round(input.glucoseNa))), false);
  view.setInt16(8, Math.max(-32768, Math.min(32767, Math.round(input.rosDpvNa))), false);
  view.setUint16(
    10,
    Math.max(0, Math.min(65535, Math.round(input.ideImpedanceOhm))),
    false,
  );
  view.setInt16(12, Math.round(input.tempC * 100), false);
  view.setUint8(14, Math.max(0, Math.min(100, Math.round(input.batteryPct))));
  view.setUint16(15, Math.max(0, Math.min(65535, Math.round(input.batteryMv))), false);
  view.setUint8(17, input.chrgMuxFlags & 0xff);

  const crc = crc16Modbus(bytes.subarray(0, 18));
  view.setUint16(18, input.corruptCrc ? (crc ^ 0x00ff) & 0xffff : crc, true);

  return Array.from(bytes)
    .map((b) => b.toString(16).toUpperCase().padStart(2, "0"))
    .join(" ");
}

export function verifyTelemetryHexFrame(hexStr: string): boolean {
  const parts = hexStr.trim().split(/\s+/);
  if (parts.length !== 20) return false;
  const bytes = new Uint8Array(parts.map((p) => Number.parseInt(p, 16)));
  if (bytes[0] !== 0xaa || bytes[1] !== 0x55) return false;
  const view = new DataView(bytes.buffer);
  const expected = crc16Modbus(bytes.subarray(0, 18));
  const actual = view.getUint16(18, true);
  return expected === actual;
}

/** Derive realistic AD5940 raw electrochemical values from physical microenvironment parameters */
export function physicalToRawElectrochemical(params: {
  ph: number;
  ros: number;
  glucose: number;
  conductivity: number;
}): {
  rawPhOcpMv: number;
  rawGlucoseNa: number;
  rawRosDpvNa: number;
  rawIdeImpedanceOhm: number;
} {
  // Nernstian ~ -58.5 mV/pH around pH 7.0
  const rawPhOcpMv = Number(((7.0 - params.ph) * 58.5).toFixed(1));
  // Amperometric sensitivity ~ 18.4 nA per mmol/L
  const rawGlucoseNa = Number((params.glucose * 18.4 + 12).toFixed(1));
  // DPV peak current ~ 1.65 nA per umol/L
  const rawRosDpvNa = Number((params.ros * 1.65 + 8).toFixed(1));
  // IDE impedance inversely proportional to conductivity
  const rawIdeImpedanceOhm = Math.round(11500 / Math.max(0.8, params.conductivity));
  return { rawPhOcpMv, rawGlucoseNa, rawRosDpvNa, rawIdeImpedanceOhm };
}

/** LACS 4% grafting 3-stimulus kinetics & ZFMs dual-enzyme model (`lacs-zfms-v1.0`) */
export function computeKineticsModel(params: {
  ph: number;
  ros: number;
  glucose: number;
  temp: number;
  humidity: number;
  conductivity: number;
}): {
  lacsReleaseRatePct: number;
  zfmsPodActivity: number;
  zfmsSodActivity: number;
  woundStage: "INFECTION" | "INFLAMMATION" | "PROLIFERATION" | "REMODELING";
  riskScore: number;
} {
  const phDeviation =
    params.ph > 7.0 ? Math.max(0, (params.ph - 7.0) / 1.5) : Math.max(0, (6.5 - params.ph) / 1.2);
  const rosFactor = Math.min(1, Math.max(0, (params.ros - 45) / 360));
  const glucoseFactor = Math.min(1, Math.max(0, (params.glucose - 7.0) / 13.0));
  const tempFactor = Math.min(1, Math.max(0, (params.temp - 37.2) / 1.6));
  const condFactor = Math.min(1, Math.max(0, (params.conductivity - 8.5) / 7.5));

  // Baseline ~26.2%, peaks up to 86.3% under triple stimulus (pH + ROS + Glucose)
  const coupledStimulus = Math.min(
    1,
    phDeviation * 0.36 + rosFactor * 0.42 + glucoseFactor * 0.22,
  );
  const lacsReleaseRatePct = Number((26.2 + coupledStimulus * 60.1).toFixed(1));

  // High ROS / alkaline infection activates POD (antibacterial ·OH); low ROS shifts to SOD (pro-healing)
  const zfmsPodActivity = Number(
    Math.min(98.5, Math.max(18, 22 + rosFactor * 54 + phDeviation * 24)).toFixed(1),
  );
  const zfmsSodActivity = Number(
    Math.min(94.0, Math.max(24, 88 - rosFactor * 46 - phDeviation * 18)).toFixed(1),
  );

  const riskRaw =
    phDeviation * 26 +
    rosFactor * 34 +
    glucoseFactor * 16 +
    tempFactor * 14 +
    condFactor * 10;
  const riskScore = Math.round(Math.min(99, Math.max(8, 12 + riskRaw * 0.92)));

  let woundStage: "INFECTION" | "INFLAMMATION" | "PROLIFERATION" | "REMODELING";
  if (riskScore >= 72 || params.ros >= 260) {
    woundStage = "INFECTION";
  } else if (riskScore >= 46) {
    woundStage = "INFLAMMATION";
  } else if (riskScore >= 24) {
    woundStage = "PROLIFERATION";
  } else {
    woundStage = "REMODELING";
  }

  return {
    lacsReleaseRatePct,
    zfmsPodActivity,
    zfmsSodActivity,
    woundStage,
    riskScore,
  };
}
