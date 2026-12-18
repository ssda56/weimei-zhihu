import { useState, type FormEvent } from "react";
import { CARE_EVENT_LABELS, WOUND_STAGE_LABELS, type CareEventType, type WoundStage } from "@/api/types";
import { Button, Dialog } from "@/components/ui/Primitives";
import { useAuthStore } from "@/stores/authStore";
import { useTelemetryStore } from "@/stores/telemetryStore";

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

  const [areaCm2, setAreaCm2] = useState("3.8");
  const [depthMm, setDepthMm] = useState("2.1");
  const [granulationPct, setGranulationPct] = useState("72");
  const [exudateLevel, setExudateLevel] = useState<"LOW" | "MODERATE" | "HIGH">("MODERATE");
  const [stageLabel, setStageLabel] = useState<WoundStage>("PROLIFERATION");
  const [notes, setNotes] = useState("");

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    addWoundMeasurement(woundId, {
      measuredAt: new Date().toISOString(),
      areaCm2: Number(areaCm2) || 3.5,
      depthMm: Number(depthMm) || 2.0,
      granulationPct: Math.min(100, Math.max(0, Number(granulationPct) || 60)),
      exudateLevel,
      stageLabel,
      dataSource: "CLINICIAN_ENTRY",
      recordedByName: user?.fullName ?? "林舒言 副主任医师",
      notes: notes.trim() || "常规床旁换药随访人工测量记录。",
    });
    setNotes("");
    onClose();
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="录入创面宏观测量随访 (t_wound_measurement)"
      description="所有人工测量记录将自动标注 [人工测量] 并进入 Swift Medical 纵向面积追踪曲线"
    >
      <form onSubmit={handleSubmit} className="space-y-3.5 text-xs">
        <div className="grid grid-cols-3 gap-3">
          <div className="space-y-1">
            <label className="font-medium text-ink-primary">创面面积 (cm²)</label>
            <input
              type="number"
              step="0.1"
              min="0.1"
              required
              value={areaCm2}
              onChange={(e) => setAreaCm2(e.target.value)}
              className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline tabular-nums"
            />
          </div>
          <div className="space-y-1">
            <label className="font-medium text-ink-primary">深度 (mm)</label>
            <input
              type="number"
              step="0.1"
              min="0"
              required
              value={depthMm}
              onChange={(e) => setDepthMm(e.target.value)}
              className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline tabular-nums"
            />
          </div>
          <div className="space-y-1">
            <label className="font-medium text-ink-primary">肉芽占比 (%)</label>
            <input
              type="number"
              min="0"
              max="100"
              required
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
              value={exudateLevel}
              onChange={(e) =>
                setExudateLevel(e.target.value as "LOW" | "MODERATE" | "HIGH")
              }
              className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline"
            >
              <option value="LOW">少量 (LOW)</option>
              <option value="MODERATE">中等 (MODERATE)</option>
              <option value="HIGH">较多 (HIGH)</option>
            </select>
          </div>
          <div className="space-y-1">
            <label className="font-medium text-ink-primary">临床分期评估</label>
            <select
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
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            placeholder="描述创缘上皮化、渗出性状或清创所见..."
            className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline"
          />
        </div>

        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="outline" size="sm" onClick={onClose}>
            取消
          </Button>
          <Button type="submit" size="sm">
            保存测量记录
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

  const [eventType, setEventType] = useState<CareEventType>("DEBRIDEMENT");
  const [title, setTitle] = useState("");
  const [detail, setDetail] = useState("");

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    addCareEvent(woundId, {
      eventType,
      title: title.trim() || CARE_EVENT_LABELS[eventType],
      detail: detail.trim() || "已执行临床护理干预并写入时间轴轨道。",
      operatorName: user?.fullName ?? "林舒言 副主任医师",
      operatorRole: user?.role ?? "DOCTOR",
    });
    setTitle("");
    setDetail("");
    onClose();
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="记录临床护理与干预事件 (t_care_event)"
      description="写入后将自动叠加至主趋势图下方的独立时间轴轨道，便于观察干预前后时间关联"
    >
      <form onSubmit={handleSubmit} className="space-y-3.5 text-xs">
        <div className="space-y-1">
          <label className="font-medium text-ink-primary">事件类型</label>
          <select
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
            value={detail}
            onChange={(e) => setDetail(e.target.value)}
            placeholder="记录具体临床措施与创面即时观察..."
            className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline"
          />
        </div>
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="outline" size="sm" onClick={onClose}>
            取消
          </Button>
          <Button type="submit" size="sm">
            记录事件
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
