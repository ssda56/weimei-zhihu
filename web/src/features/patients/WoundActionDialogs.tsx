import { useState, type FormEvent } from "react";
import {
  CARE_EVENT_LABELS,
  EXUDATE_LEVEL_LABELS,
  WOUND_STAGE_LABELS,
  type CareEventType,
  type WoundStage,
} from "@/api/types";
import { Button, Dialog } from "@/components/ui/Primitives";
import { useAuthStore } from "@/stores/authStore";
import { useTelemetryStore } from "@/stores/telemetryStore";
import { useClinicalSave } from "./useClinicalSave";

function parseMeasurement(raw: string, max: number): number | null {
  if (raw.trim() === "") return null;
  const value = Number(raw);
  return Number.isFinite(value) && value >= 0 && value <= max ? value : null;
}

export function AddMeasurementDialog({
  open,
  onClose,
  woundId,
}: {
  open: boolean;
  onClose: () => void;
  woundId: number;
}) {
  const user = useAuthStore((s) => s.user);
  const addWoundMeasurement = useTelemetryStore((s) => s.addWoundMeasurement);

  const { saving, error, setError, save } = useClinicalSave(
    "测量记录保存失败，请核对随访明细后重试。已保留本次输入。",
  );
  const [areaCm2, setAreaCm2] = useState("");
  const [depthMm, setDepthMm] = useState("");
  const [granulationPct, setGranulationPct] = useState("");
  const [exudateLevel, setExudateLevel] = useState<"LOW" | "MODERATE" | "HIGH">("MODERATE");
  const [stageLabel, setStageLabel] = useState<WoundStage>("PROLIFERATION");
  const [notes, setNotes] = useState("");

  const close = () => {
    if (saving) return;
    setAreaCm2("");
    setDepthMm("");
    setGranulationPct("");
    setNotes("");
    setError("");
    onClose();
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const area = parseMeasurement(areaCm2, 500);
    const depth = parseMeasurement(depthMm, 100);
    const granulation = parseMeasurement(granulationPct, 100);
    if (area === null) return setError("请输入创面面积，范围为 0 至 500 cm²。");
    if (depth === null) return setError("请输入创面深度，范围为 0 至 100 mm。");
    if (granulation === null) return setError("请输入肉芽占比，范围为 0% 至 100%。");

    const saved = await save(() =>
      addWoundMeasurement(woundId, {
        measuredAt: new Date().toISOString(),
        areaCm2: area,
        depthMm: depth,
        granulationPct: granulation,
        exudateLevel,
        stageLabel,
        dataSource: "CLINICIAN_ENTRY",
        recordedByName: user?.fullName ?? "",
        notes: notes.trim(),
      }),
    );
    if (saved) close();
  };

  return (
    <Dialog
      open={open}
      onClose={close}
      title="录入创面测量随访"
      description="所有人工测量记录将自动标注「人工测量」并同步至纵向面积追踪曲线"
    >
      <form
        noValidate
        onSubmit={handleSubmit}
        onInput={() => setError("")}
        className="space-y-3.5 text-xs"
      >
        <div className="grid grid-cols-3 gap-3">
          <div className="space-y-1">
            <label htmlFor="areaCm2" className="font-medium text-ink-primary">创面面积 (cm²)</label>
            <input
              id="areaCm2"
              type="number"
              step="any"
              min="0"
              max="500"
              required
              disabled={saving}
              value={areaCm2}
              onChange={(e) => setAreaCm2(e.target.value)}
              className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline tabular-nums"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="depthMm" className="font-medium text-ink-primary">深度 (mm)</label>
            <input
              id="depthMm"
              type="number"
              step="any"
              min="0"
              max="100"
              required
              disabled={saving}
              value={depthMm}
              onChange={(e) => setDepthMm(e.target.value)}
              className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline tabular-nums"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor="granulationPct" className="font-medium text-ink-primary">肉芽占比 (%)</label>
            <input
              id="granulationPct"
              type="number"
              step="any"
              min="0"
              max="100"
              required
              disabled={saving}
              value={granulationPct}
              onChange={(e) => setGranulationPct(e.target.value)}
              className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline tabular-nums"
            />
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div className="space-y-1">
            <label className="font-medium text-ink-primary">渗出液水平</label>
            <select
              disabled={saving}
              value={exudateLevel}
              onChange={(e) =>
                setExudateLevel(e.target.value as "LOW" | "MODERATE" | "HIGH")
              }
              className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline"
            >
              {Object.entries(EXUDATE_LEVEL_LABELS).map(([value, label]) => (
                <option key={value} value={value}>{label}</option>
              ))}
            </select>
          </div>
          <div className="space-y-1">
            <label className="font-medium text-ink-primary">临床分期评估</label>
            <select
              disabled={saving}
              value={stageLabel}
              onChange={(e) => setStageLabel(e.target.value as WoundStage)}
              className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline"
            >
              {(Object.keys(WOUND_STAGE_LABELS) as WoundStage[]).map((k) => (
                <option key={k} value={k}>
                  {WOUND_STAGE_LABELS[k]}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="space-y-1">
          <label className="font-medium text-ink-primary">随访备注</label>
          <textarea
            rows={2}
            disabled={saving}
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            placeholder="描述创缘上皮化、渗出性状或清创所见..."
            className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline"
          />
        </div>

        {error && <p role="alert" className="text-red-700">{error}</p>}
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="outline" size="sm" disabled={saving} onClick={close}>
            取消
          </Button>
          <Button type="submit" size="sm" disabled={saving}>
            {saving ? "正在保存…" : "保存测量记录"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

export function AddCareEventDialog({
  open,
  onClose,
  woundId,
}: {
  open: boolean;
  onClose: () => void;
  woundId: number;
}) {
  const user = useAuthStore((s) => s.user);
  const addCareEvent = useTelemetryStore((s) => s.addCareEvent);

  const { saving, error, setError, save } = useClinicalSave(
    "护理事件保存失败，请核对护理记录后重试。已保留本次输入。",
  );
  const [eventType, setEventType] = useState<CareEventType>("DEBRIDEMENT");
  const [title, setTitle] = useState("");
  const [detail, setDetail] = useState("");

  const close = () => {
    if (saving) return;
    setTitle("");
    setDetail("");
    setError("");
    onClose();
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return setError("请输入护理事件标题。");
    const saved = await save(() =>
      addCareEvent(woundId, {
        eventType,
        title: title.trim(),
        detail: detail.trim(),
        operatorName: user?.fullName ?? "",
        operatorRole: user?.role ?? "DOCTOR",
      }),
    );
    if (saved) close();
  };

  return (
    <Dialog
      open={open}
      onClose={close}
      title="记录临床护理与干预事件"
      description="写入后将自动叠加至主趋势图下方的独立时间轴轨道，便于观察干预前后时间关联"
    >
      <form
        noValidate
        onSubmit={handleSubmit}
        onInput={() => setError("")}
        className="space-y-3.5 text-xs"
      >
        <div className="space-y-1">
          <label className="font-medium text-ink-primary">事件类型</label>
          <select
            disabled={saving}
            value={eventType}
            onChange={(e) => setEventType(e.target.value as CareEventType)}
            className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline"
          >
            {(Object.keys(CARE_EVENT_LABELS) as CareEventType[]).map((k) => (
              <option key={k} value={k}>
                {CARE_EVENT_LABELS[k]}
              </option>
            ))}
          </select>
        </div>
        <div className="space-y-1">
          <label className="font-medium text-ink-primary">事件标题</label>
          <input
            type="text"
            required
            maxLength={128}
            disabled={saving}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="如：生理盐水冲洗清创 / 局部血糖干预"
            className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline"
          />
        </div>
        <div className="space-y-1">
          <label className="font-medium text-ink-primary">详细记录</label>
          <textarea
            rows={3}
            disabled={saving}
            value={detail}
            onChange={(e) => setDetail(e.target.value)}
            placeholder="记录具体临床措施与创面即时观察..."
            className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline"
          />
        </div>
        {error && <p role="alert" className="text-red-700">{error}</p>}
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="outline" size="sm" disabled={saving} onClick={close}>
            取消
          </Button>
          <Button type="submit" size="sm" disabled={saving}>
            {saving ? "正在保存…" : "记录事件"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

export function ReplacePatchDialog({
  open,
  onClose,
  woundId,
}: {
  open: boolean;
  onClose: () => void;
  woundId: number;
}) {
  const user = useAuthStore((s) => s.user);
  const replacePatchSession = useTelemetryStore((s) => s.replacePatchSession);

  const [patchSn, setPatchSn] = useState(`PATCH-2612-${Math.floor(100 + Math.random() * 899)}`);
  const [batchNo, setBatchNo] = useState("ISO13485-B2612D");

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    replacePatchSession(
      woundId,
      patchSn.trim(),
      batchNo.trim(),
      user?.fullName ?? "林舒言 副主任医师",
    );
    onClose();
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="更换智能贴片 · 原子开启新监测会话"
      description="遵循单一活跃会话不变量：自动关闭旧会话、标记旧贴片为 REPLACED、启用新贴片并写入 PATCH_CHANGE 事件"
    >
      <form onSubmit={handleSubmit} className="space-y-3.5 text-xs">
        <div className="space-y-1">
          <label className="font-medium text-ink-primary">新贴片序列号 (patch_sn)</label>
          <input
            type="text"
            required
            value={patchSn}
            onChange={(e) => setPatchSn(e.target.value)}
            className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline font-mono"
          />
        </div>
        <div className="space-y-1">
          <label className="font-medium text-ink-primary">ISO13485 追溯批次 (batch_no)</label>
          <input
            type="text"
            required
            value={batchNo}
            onChange={(e) => setBatchNo(e.target.value)}
            className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline font-mono"
          />
        </div>
        <div className="rounded-xl bg-brand-soft/60 border border-brand/20 p-3 text-[11px] text-ink-secondary">
          新贴片规格：4.0% 接枝率 LACS 动态共价水凝胶 · 150 μg/mL ZFMs 纳米酶 · 参考佩戴上限 72h。
        </div>
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="outline" size="sm" onClick={onClose}>
            取消
          </Button>
          <Button type="submit" size="sm">
            确认更换并开启新会话
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
