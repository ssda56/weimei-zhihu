import { useState, type FormEvent } from "react";
import {
  CARE_EVENT_LABELS,
  EXUDATE_LEVEL_LABELS,
  WOUND_STAGE_LABELS,
  type CareEventType,
  type WoundStage,
} from "@/api/types";
import { Button, Dialog } from "@/components/ui/Primitives";
import { formatDateOnly } from "@/lib/formatters";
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
  const patches = useTelemetryStore((s) => s.patches);
  const session = useTelemetryStore((s) =>
    s.sessions.find((item) => item.woundId === woundId && item.status === "ACTIVE"),
  );
  const replace = useTelemetryStore((s) => s.replacePatchSession);
  const refreshEvents = useTelemetryStore((s) => s.refreshPatchEvents);
  const { saving, error, setError, save } = useClinicalSave(
    "未能确认贴片更换结果，请检查网络连接并核对库存及当前贴片后重试。",
  );
  const [patchId, setPatchId] = useState<number | null>(null);
  const [detail, setDetail] = useState("");
  const available = patches.filter((p) => p.status === "UNUSED");
  const selected = available.find((p) => p.id === patchId);
  const changed = session && session.patchId === patchId;

  const close = () => {
    if (saving) return;
    setPatchId(null);
    setDetail("");
    setError("");
    onClose();
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!session || saving) return;
    if (changed) {
      if (await save(() => refreshEvents(woundId, session.id))) close();
    } else if (selected && await save(() => replace(woundId, selected.id, detail.trim()))) {
      close();
    }
  };

  return (
    <Dialog
      open={open}
      onClose={close}
      title="更换智能贴片"
      description="请核对实物序列号和批次。确认后将结束原监测会话，启用所选贴片并记录更换事件。"
    >
      <form onSubmit={handleSubmit} className="space-y-3.5 text-xs">
        {changed ? (
          <p role={error ? "alert" : "status"}>
            贴片已更换。{error ? "护理记录加载失败，请重新加载，无需再次更换。" : "正在同步护理记录…"}
          </p>
        ) : !session ? (
          <p role="alert">当前创面没有进行中的监测会话，无法更换贴片。</p>
        ) : !available.length ? (
          <p role="alert">当前库存无未拆封可用贴片，请先完成耗材入库登记后再更换。</p>
        ) : (
          <>
            <fieldset disabled={saving} className="space-y-2">
              <legend className="font-semibold text-ink-primary">选择未使用的贴片</legend>
              {available.map((patch) => (
                <label
                  key={patch.id}
                  className="flex gap-2 rounded-xl border border-hairline p-3 cursor-pointer has-[:checked]:border-brand has-[:checked]:bg-brand-soft"
                >
                  <input
                    type="radio"
                    name="patch"
                    required
                    value={patch.id}
                    checked={patchId === patch.id}
                    onChange={() => { setPatchId(patch.id); setError(""); }}
                  />
                  <span className="space-y-1 tabular-nums">
                    <strong className="block">{patch.patchSn} · 批次 {patch.batchNo}</strong>
                    <span className="block">{patch.lacsGraftingPct}% LACS / {patch.zfmsLoadingUgMl} μg/mL ZFMs</span>
                    <span className="block">有效期至 {patch.expiresAt ? formatDateOnly(patch.expiresAt) : "未登记"}</span>
                  </span>
                </label>
              ))}
            </fieldset>
            <label className="block space-y-1">
              <span>更换说明（选填）</span>
              <textarea
                rows={2}
                value={detail}
                disabled={saving}
                onChange={(e) => setDetail(e.target.value)}
                className="w-full px-3 py-2 rounded-xl bg-subtle border border-hairline"
              />
            </label>
            {error && <p role="alert" className="text-red-700">{error}</p>}
          </>
        )}
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="outline" size="sm" disabled={saving} onClick={close}>
            {changed ? "关闭" : "取消"}
          </Button>
          <Button type="submit" size="sm" disabled={saving || !session || (!selected && !changed)}>
            {saving ? "正在保存…" : changed ? "重新加载护理记录" : "确认更换并开启新会话"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
