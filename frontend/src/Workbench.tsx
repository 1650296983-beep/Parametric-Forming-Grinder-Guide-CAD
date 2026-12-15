import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  History as HistoryIcon,
  Loader2,
  Plus,
  RotateCcw,
  Sparkles,
  Square,
  WifiOff,
} from "lucide-react";
import { api } from "./api";
import { ConfirmDialog } from "./ConfirmDialog";
import { DrawingCanvas } from "./DrawingCanvas";
import {
  areOffsetsEqual,
  commitDimensionEdit,
  createDimensionEditHistory,
  normalizeDimensionOffsets,
  reconcileDimensionEditHistory,
  resetDimensionEdit,
  undoDimensionEdit,
  type DimensionEditHistory,
} from "./dimensionEdit";
import { animateGateAuditDots, useStepperGlide } from "./motion";
import { useToast } from "./Toast";
import { CopyIconButton, CrossfadeIcon } from "./UiControls";
import { usePersistentState } from "./usePersistentState";
import {
  exampleSpec,
  expectedTokenLabels,
  formatFixedHalfUp,
  normalizeSpec,
  parseRelief,
  parseSpec,
  shapeLabel,
  specHint,
  splitTopLevel,
  validateReliefInput,
  validateShapeCombination,
  type ProductShape,
  type SpecKind,
  type SpecShape,
} from "./spec";
import type {
  AuditSummary,
  DerivedParameters,
  DesignInput,
  DimensionOffsetOverride,
  DrawingPrimitiveGroup,
  DrawingScene,
  DwgExportStatus,
  GeneratedFile,
  GenerationProgress,
  GenerationStage,
  Machine,
  ValidationResult,
} from "./types";
import type { useDesignJob } from "./useDesignJob";

type Job = ReturnType<typeof useDesignJob>;

export interface RecentSpecEntry {
  finished_spec: string;
  pre_grinding_spec: string;
  product_shape_after: DesignInput["product_shape_after"];
  product_shape_before: DesignInput["product_shape_before"];
  relief: string;
  wheel_radius: number;
  savedAt: string;
}

const mm = (value: number | undefined | null) =>
  typeof value === "number" && Number.isFinite(value)
    ? formatFixedHalfUp(value, 2)
    : "—";

const BASE_STAGES: Array<[GenerationStage, string]> = [
  ["queued", "任务排队"],
  ["preparing", "读取配置与规格"],
  ["outline", "绘制机台轮廓"],
  ["cavity", "重建型腔与避空"],
  ["dimensions", "绑定真实尺寸"],
  ["candidate", "保存候选图纸"],
  ["preview", "生成预览"],
  ["validation", "完整几何校验"],
  ["promotion", "晋级正式图纸"],
  ["complete", "完成"],
];

const STAGE_LABEL_MAP: Record<GenerationStage, string> = {
  queued: "任务排队",
  preparing: "读取配置与规格",
  outline: "绘制机台轮廓",
  cavity: "重建型腔与避空",
  dimensions: "绑定真实尺寸",
  candidate: "保存候选图纸",
  preview: "生成预览",
  validation: "完整几何校验",
  promotion: "晋级正式图纸",
  dwg_export: "导出 DWG",
  complete: "完成",
};

const PARSED_FIELD_LABELS: Record<string, string> = {
  raw: "原始规格",
  R_outer_finished: "成品外 R",
  R_inner_finished: "成品内 R",
  R_outer: "外 R",
  R_inner: "内 R",
  R_form: "成型主 R",
  R_form_outer: "成型外 R",
  R_form_inner: "成型内 R",
  chord_width: "弦宽",
  length: "长度",
  width: "宽度",
  thickness: "厚度",
  finished_thickness: "成品厚度",
  finished_shape: "成品形态",
  chord_width_tolerance_upper: "弦宽上公差",
  chord_width_tolerance_lower: "弦宽下公差",
  width_tolerance_upper: "宽度上公差",
  width_tolerance_lower: "宽度下公差",
  length_tolerance_upper: "长度上公差",
  length_tolerance_lower: "长度下公差",
  thickness_tolerance_upper: "厚度上公差",
  thickness_tolerance_lower: "厚度下公差",
  forming_radius_mode: "成型半径模式",
};

type CalcRowKey =
  | "slot_width"
  | "guide_thickness"
  | "center_opening"
  | "relief"
  | "center_transition"
  | "wheel_radius"
  | "arc_radius";

interface HighlightSpec {
  role: string | null;
  aliases: string[];
  fallbackGroup: DrawingPrimitiveGroup;
}

const CALC_HIGHLIGHT_MAP: Record<CalcRowKey, HighlightSpec> = {
  slot_width: {
    role: "slot_width",
    aliases: ["slot_width"],
    fallbackGroup: "cavity",
  },
  guide_thickness: {
    role: "guide_thickness",
    aliases: ["guide_thickness"],
    fallbackGroup: "cavity",
  },
  center_opening: {
    role: "section_center_opening",
    aliases: ["section_center_opening", "center_opening"],
    fallbackGroup: "dimensions",
  },
  relief: {
    role: "relief_diameter",
    aliases: ["relief_diameter", "relief_radius", "relief"],
    fallbackGroup: "cavity",
  },
  center_transition: {
    role: null,
    aliases: [],
    fallbackGroup: "cavity",
  },
  wheel_radius: {
    role: "lower_wheel_notch_opening",
    aliases: [
      "lower_wheel_notch_opening",
      "lower_wheel_key_process_height",
      "upper_wheel_key_process_height",
      "upper_wheel_local_cut_in_depth",
    ],
    fallbackGroup: "outline",
  },
  arc_radius: {
    role: "R_form",
    aliases: ["R_form", "r_form", "arc_radius"],
    fallbackGroup: "cavity",
  },
};

function mapCanvasRoleToCalcKey(role: string | null): CalcRowKey | null {
  if (!role) return null;
  for (const [key, spec] of Object.entries(CALC_HIGHLIGHT_MAP) as Array<
    [CalcRowKey, HighlightSpec]
  >) {
    if (spec.aliases.includes(role)) return key;
  }
  return null;
}

function sceneHasAnyRole(
  scene: DrawingScene | null,
  aliases: string[],
): boolean {
  if (!scene || !aliases.length) return false;
  for (const view of scene.views) {
    for (const primitive of view.primitives) {
      if (primitive.role && aliases.includes(primitive.role)) {
        return true;
      }
    }
  }
  return false;
}

function resolveReliefCount(derived: DerivedParameters): number {
  if (
    typeof derived.relief_count === "number" &&
    Number.isFinite(derived.relief_count) &&
    derived.relief_count > 0
  ) {
    return derived.relief_count;
  }
  const match = derived.relief_label?.match(/^(\d+)\s*[-×x]/i);
  if (match) {
    const parsed = Number(match[1]);
    if (Number.isFinite(parsed) && parsed > 0) return parsed;
  }
  return 4;
}

function formatParsedValue(key: string, value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "—";
    if (key.includes("tolerance")) {
      return `${value > 0 ? "+" : ""}${formatFixedHalfUp(value, 2)}`;
    }
    return formatFixedHalfUp(value, 2);
  }
  if (typeof value === "boolean") return value ? "是" : "否";
  if (key === "finished_shape") {
    if (value === "bread" || value === "bread_shape") return "馒头型";
    if (value === "tile" || value === "tile_shape") return "瓦型";
  }
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function formatDurationMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "";
  if (ms < 100) return "<0.1s";
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  const mins = Math.floor(ms / 60_000);
  const secs = Math.floor((ms % 60_000) / 1000);
  return `${mins}m${secs}s`;
}

function resolveErrorFieldId(message: string | null): string {
  const text = message ?? "";
  if (/避空|relief|相交/.test(text)) return "relief-input";
  if (/砂轮半径|wheel_radius/.test(text)) return "wheel-radius-input";
  if (/成品/.test(text)) return "finished-spec";
  return "preform-spec";
}

export function GateAuditStrip({
  auditSummary,
  dwgExport,
  releaseAllowed,
  hasDwgFile,
  inspectionPassed,
  dimensionPointsPassed,
  animateKey = null,
  onOpenSettings,
}: {
  auditSummary?: AuditSummary | null;
  dwgExport?: DwgExportStatus | null;
  releaseAllowed?: boolean;
  hasDwgFile?: boolean;
  inspectionPassed?: boolean;
  dimensionPointsPassed?: boolean;
  animateKey?: string | null;
  onOpenSettings?: () => void;
}) {
  const stripRef = useRef<HTMLDivElement>(null);
  const lastAnimatedKeyRef = useRef<string | null>(null);

  useEffect(() => {
    if (!animateKey || lastAnimatedKeyRef.current === animateKey) return;
    lastAnimatedKeyRef.current = animateKey;
    return animateGateAuditDots(stripRef.current);
  }, [animateKey]);

  const closedOk =
    auditSummary?.contour_closed ??
    (inspectionPassed != null ? inspectionPassed : releaseAllowed ? true : null);
  const layersOk =
    auditSummary?.layers_clean ??
    (inspectionPassed != null ? inspectionPassed : releaseAllowed ? true : null);
  const dimsOk =
    auditSummary?.dimensions_bound ??
    (dimensionPointsPassed != null
      ? dimensionPointsPassed
      : releaseAllowed
        ? true
        : null);

  const dimsDetailParts: string[] = [];
  if (
    typeof auditSummary?.dimension_total === "number" &&
    auditSummary.dimension_total > 0
  ) {
    const failedCount = auditSummary.dimension_failed ?? 0;
    const passedCount = Math.max(0, auditSummary.dimension_total - failedCount);
    dimsDetailParts.push(
      `${passedCount}/${auditSummary.dimension_total} 项尺寸绑定`,
    );
  }
  if (
    typeof auditSummary?.max_point_error_mm === "number" &&
    Number.isFinite(auditSummary.max_point_error_mm)
  ) {
    dimsDetailParts.push(
      `最大定义点误差 ${auditSummary.max_point_error_mm.toFixed(4)} mm`,
    );
  }
  const dimsTitle =
    dimsDetailParts.length > 0
      ? dimsDetailParts.join(" · ")
      : dimsOk === true
        ? "全部正式尺寸已绑定真实几何"
        : dimsOk === false
          ? "存在未绑定真实几何的尺寸定义点"
          : "暂无尺寸审计详情";

  const dwgGenerated = Boolean(dwgExport?.generated || hasDwgFile);
  const dwgConverterAvailable = dwgExport?.converter_available;
  const dwgTone: "is-ok" | "is-warn" | "is-muted" = dwgGenerated
    ? "is-ok"
    : dwgConverterAvailable === true && dwgExport?.error
      ? "is-warn"
      : "is-muted";
  const dwgLabel = dwgGenerated
    ? "DWG"
    : dwgConverterAvailable === true && dwgExport?.error
      ? "DWG 异常"
      : "未配置 DWG";
  const dwgTitle = dwgGenerated
    ? [
        "AutoCAD 2007 DWG 已导出",
        dwgExport?.autocad_version ? `AutoCAD ${dwgExport.autocad_version}` : null,
        typeof dwgExport?.dwg_modelspace_entity_count === "number"
          ? `模型空间 ${dwgExport.dwg_modelspace_entity_count} 图元`
          : null,
      ]
        .filter(Boolean)
        .join(" · ")
    : dwgExport?.error ||
      "未检测到 AutoCAD Core Console；DXF 正式图纸已正常生成。";

  const dotClass = (state: boolean | null) =>
    state === true ? "is-ok" : state === false ? "is-fail" : "is-muted";

  const closedTone = dotClass(closedOk);
  const layersTone = dotClass(layersOk);
  const dimsTone = dotClass(dimsOk);

  return (
    <div
      ref={stripRef}
      className="gate-audit-strip"
      aria-label="校验门禁与导出状态"
    >
      <span
        className="gate-pill"
        title={
          closedOk === true
            ? "闭合轮廓与端点连续性校验通过（误差 ≤ 0.001 mm）"
            : closedOk === false
              ? "闭合轮廓未通过连续性或闭合性检查"
              : "未执行闭合校验"
        }
      >
        <span className="gate-dot-wrap" aria-hidden="true">
          <span className={`gate-dot-ring ${closedTone}`} />
          <i className={`gate-dot ${closedTone}`} />
        </span>
        轮廓闭合
      </span>
      <span
        className="gate-pill"
        title={
          layersOk === true
            ? "正式图层规范、无残留旧图元及辅助线"
            : layersOk === false
              ? "存在非正式图层或旧参数化图元残留"
              : "未执行图层检查"
        }
      >
        <span className="gate-dot-wrap" aria-hidden="true">
          <span className={`gate-dot-ring ${layersTone}`} />
          <i className={`gate-dot ${layersTone}`} />
        </span>
        图层纯净
      </span>
      <span className="gate-pill" title={dimsTitle}>
        <span className="gate-dot-wrap" aria-hidden="true">
          <span className={`gate-dot-ring ${dimsTone}`} />
          <i className={`gate-dot ${dimsTone}`} />
        </span>
        尺寸绑定
      </span>
      <span className="gate-pill" title={dwgTitle}>
        <span className="gate-dot-wrap" aria-hidden="true">
          <span className={`gate-dot-ring ${dwgTone}`} />
          <i className={`gate-dot ${dwgTone}`} />
        </span>
        <span>{dwgLabel}</span>
        {!dwgGenerated && onOpenSettings && (
          <button
            type="button"
            className="gate-settings-link"
            onClick={onOpenSettings}
          >
            去设置
          </button>
        )}
      </span>
    </div>
  );
}

function Elapsed({
  progress,
  starting,
  disconnected,
}: {
  progress: GenerationProgress | null;
  starting: boolean;
  disconnected: boolean;
}) {
  const [seconds, setSeconds] = useState(0);
  const start = progress?.events[0]?.at;
  const running = starting || progress?.status === "running";
  const finishedAt = progress?.events[progress.events.length - 1]?.at;
  const duration =
    !running && start && finishedAt
      ? Math.max(
          0,
          Math.floor(
            (new Date(finishedAt).getTime() - new Date(start).getTime()) / 1000,
          ),
        )
      : seconds;
  useEffect(() => {
    if (!running) return;
    const begin = start ? new Date(start).getTime() : Date.now();
    const update = () =>
      setSeconds(Math.max(0, Math.floor((Date.now() - begin) / 1000)));
    update();
    const timer = setInterval(update, 1000);
    return () => clearInterval(timer);
  }, [running, start]);
  return (
    <small className="elapsed">
      {running ? (disconnected ? "已等待" : "已运行") : "耗时"} {duration} 秒
    </small>
  );
}

function ProgressStages({ progress }: { progress: GenerationProgress | null }) {
  const stageList = useMemo(() => {
    const hasDwgStage =
      progress?.stage === "dwg_export" ||
      Boolean(progress?.events.some((event) => event.stage === "dwg_export"));
    if (!hasDwgStage) return BASE_STAGES;
    const list = [...BASE_STAGES];
    const promoIndex = list.findIndex(([id]) => id === "promotion");
    list.splice(promoIndex + 1, 0, ["dwg_export", "导出 DWG"]);
    return list;
  }, [progress]);

  const stageDurations = useMemo(() => {
    const map = new Map<GenerationStage, string>();
    const allEvents = progress?.events ?? [];
    if (!allEvents.length) return map;

    const firstIndexByStage = new Map<GenerationStage, number>();
    const lastIndexByStage = new Map<GenerationStage, number>();
    allEvents.forEach((event, idx) => {
      if (!firstIndexByStage.has(event.stage)) {
        firstIndexByStage.set(event.stage, idx);
      }
      lastIndexByStage.set(event.stage, idx);
    });

    for (const [stageId, firstIdx] of firstIndexByStage.entries()) {
      const lastIdx = lastIndexByStage.get(stageId) ?? firstIdx;
      const firstEvent = allEvents[firstIdx];
      const lastEvent = allEvents[lastIdx];
      if (lastEvent.status === "running") continue;

      const startTime = new Date(firstEvent.at).getTime();
      let endTime = new Date(lastEvent.at).getTime();
      // If a stage only emitted a single terminal event, use the previous event's timestamp as start.
      let effectiveStart = startTime;
      if (firstIdx === lastIdx && firstIdx > 0) {
        effectiveStart = new Date(allEvents[firstIdx - 1].at).getTime();
      } else if (endTime <= startTime && lastIdx + 1 < allEvents.length) {
        endTime = new Date(allEvents[lastIdx + 1].at).getTime();
      }
      const delta = endTime - effectiveStart;
      if (Number.isFinite(delta) && delta >= 0) {
        map.set(stageId, formatDurationMs(delta));
      }
    }
    return map;
  }, [progress]);

  return (
    <ol className="true-progress">
      {stageList.map(([id, label], index) => {
        const events =
          progress?.events.filter((event) => event.stage === id) ?? [];
        const event = events[events.length - 1];
        const state = event?.status ?? "waiting";
        const duration = stageDurations.get(id);
        return (
          <li key={id} className={state}>
            <span>
              {state === "completed" ? (
                <Check size={12} aria-hidden="true" />
              ) : state === "failed" ? (
                <AlertTriangle size={12} aria-hidden="true" />
              ) : (
                index + 1
              )}
            </span>
            <div className="stage-body">
              <div className="stage-row">
                <strong>{label}</strong>
                {duration && <span className="stage-duration">{duration}</span>}
              </div>
              {state === "running" &&
                progress?.stage === id &&
                progress.message && <small>{progress.message}</small>}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function SpecField({
  id,
  label,
  kind,
  shape,
  pairedShape,
  value,
  submitAttempted,
  onChange,
  onSwitchShape,
}: {
  id: string;
  label: string;
  kind: SpecKind;
  shape: SpecShape;
  pairedShape: SpecShape;
  value: string;
  submitAttempted: boolean;
  onChange: (value: string) => void;
  onSwitchShape: (nextShape: ProductShape) => void;
}) {
  const preview = useMemo(
    () => parseSpec(value, kind, shape),
    [value, kind, shape],
  );
  const input = useRef<HTMLTextAreaElement>(null);
  const [touched, setTouched] = useState(false);
  const errorId = `${id}-error`;

  // Reset touched when cleared or shape switches so errors don't linger prematurely.
  useEffect(() => {
    if (!value.trim()) setTouched(false);
  }, [value]);
  useEffect(() => {
    setTouched(false);
  }, [shape]);

  const expectedCount = expectedTokenLabels(kind, shape).length;
  const partsCount = preview.normalized
    ? splitTopLevel(preview.normalized).length
    : 0;
  const endsMidToken = /[*(/\-+]$/.test(preview.normalized);
  const isCompleteSegmentCount =
    expectedCount > 0 && partsCount >= expectedCount && !endsMidToken;

  const hasShapeSuggestion = Boolean(
    preview.suggestedShape && preview.suggestedShapeLabel,
  );
  // U12-04 "Reward early, punish late": only fire hard red alert on blur,
  // submit attempt, or once the full segment count is entered.
  const showHardError =
    Boolean(preview.error) &&
    !hasShapeSuggestion &&
    (touched || submitAttempted || isCompleteSegmentCount);

  return (
    <div className="spec-field">
      <div className="field-heading">
        <label htmlFor={id}>{label}</label>
        <button
          type="button"
          className="link-button"
          onClick={() => {
            setTouched(false);
            onChange(exampleSpec(kind, shape, pairedShape));
          }}
        >
          <Sparkles size={13} aria-hidden="true" />
          载入示例
        </button>
      </div>
      <textarea
        id={id}
        ref={input}
        className="spec-input"
        rows={1}
        value={value}
        placeholder={exampleSpec(kind, shape, pairedShape)}
        spellCheck={false}
        title={specHint(kind, shape)}
        aria-description={specHint(kind, shape)}
        aria-invalid={showHardError || hasShapeSuggestion}
        aria-describedby={showHardError ? errorId : undefined}
        onChange={(event) => onChange(event.target.value)}
        onBlur={() => {
          if (value.trim()) setTouched(true);
          if (preview.normalized && preview.normalized !== value) {
            onChange(preview.normalized);
          }
        }}
        onPaste={(event) => {
          const text = event.clipboardData.getData("text");
          const normalized = normalizeSpec(text);
          const target = event.currentTarget;
          const start = target.selectionStart ?? value.length;
          const end = target.selectionEnd ?? value.length;
          if (normalized !== text) {
            event.preventDefault();
            const nextValue =
              value.slice(0, start) + normalized + value.slice(end);
            onChange(nextValue);
            const caret = start + normalized.length;
            requestAnimationFrame(() => {
              if (input.current && document.activeElement === input.current) {
                input.current.setSelectionRange(caret, caret);
              }
            });
          }
          // Pasting a complete spec should validate promptly if full text was replaced.
          if (start === 0 && end === value.length && normalized.includes("*")) {
            setTouched(true);
          }
        }}
      />
      {hasShapeSuggestion && preview.suggestedShape && preview.suggestedShapeLabel && (
        <div className="shape-recovery" role="status">
          <span>识别为{preview.suggestedShapeLabel}规格</span>
          <button
            type="button"
            className="shape-recovery-btn"
            onClick={() => {
              setTouched(false);
              onSwitchShape(preview.suggestedShape!);
            }}
          >
            切换为{preview.suggestedShapeLabel}
          </button>
        </div>
      )}
      {showHardError && (
        <p className="field-error" id={errorId} role="alert">
          <AlertTriangle size={13} aria-hidden="true" />
          {preview.error}
        </p>
      )}
      {!preview.error && preview.warning && (
        <p className="field-warning">
          <AlertTriangle size={13} aria-hidden="true" />
          {preview.warning}
        </p>
      )}
    </div>
  );
}

function RecentSpecsPopover({
  entries,
  onSelect,
}: {
  entries: RecentSpecEntry[];
  onSelect: (entry: RecentSpecEntry) => void;
}) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (!wrapRef.current?.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setOpen(false);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  if (entries.length === 0) return null;

  return (
    <div ref={wrapRef} className="recent-specs-wrap">
      <button
        type="button"
        className="link-button recent-specs-trigger"
        aria-expanded={open}
        aria-haspopup="menu"
        onClick={() => setOpen((value) => !value)}
      >
        <HistoryIcon size={13} aria-hidden="true" />
        最近规格
      </button>
      {open && (
        <div
          className="recent-specs-popover"
          role="menu"
          aria-label="当前机台最近使用规格"
        >
          {entries.map((entry) => (
            <button
              key={`${entry.finished_spec}|${entry.pre_grinding_spec}|${entry.relief}|${entry.wheel_radius}`}
              type="button"
              role="menuitem"
              className="recent-spec-item is-static"
              onClick={() => {
                onSelect(entry);
                setOpen(false);
              }}
            >
              <strong>{entry.finished_spec}</strong>
              <small>
                {entry.pre_grinding_spec} · {shapeLabel(entry.product_shape_after)}/
                {shapeLabel(entry.product_shape_before)}
              </small>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function InputRail({
  design,
  machines,
  machinesLoading,
  machinesError,
  selectedMachine,
  wheelRadiusText,
  wheelRadiusValid,
  submitAttempted,
  recentSpecs,
  onWheelRadiusTextChange,
  onMachine,
  onUpdate,
  onPatchDesign,
  onRetryMachines,
}: {
  design: DesignInput;
  machines: Machine[];
  machinesLoading: boolean;
  machinesError: string | null;
  selectedMachine: Machine | null;
  wheelRadiusText: string;
  wheelRadiusValid: boolean;
  submitAttempted: boolean;
  recentSpecs: RecentSpecEntry[];
  onWheelRadiusTextChange: (nextText: string) => void;
  onMachine: (id: string) => void;
  onUpdate: <K extends keyof DesignInput>(
    key: K,
    value: DesignInput[K],
  ) => void;
  onPatchDesign: (patch: Partial<DesignInput>) => void;
  onRetryMachines: () => void;
}) {
  const relief = parseRelief(design.relief);
  const reliefError = validateReliefInput(design.relief);
  const shapeCombinationError = validateShapeCombination(
    design.product_shape_after,
    design.product_shape_before,
  );
  const [reliefTouched, setReliefTouched] = useState(false);
  const [wheelTouched, setWheelTouched] = useState(false);

  useEffect(() => {
    if (!design.relief.trim()) setReliefTouched(false);
  }, [design.relief]);

  const showReliefError =
    !relief &&
    Boolean(design.relief.trim()) &&
    (reliefTouched || submitAttempted);
  const showWheelError =
    !wheelRadiusValid && (wheelTouched || submitAttempted);

  return (
    <>
      <div className="rail-form-section recent-specs-anchor">
        <div className="field-heading">
          <label htmlFor="machine-select">机台</label>
          <RecentSpecsPopover
            entries={recentSpecs}
            onSelect={(entry) => {
              onPatchDesign({
                finished_spec: entry.finished_spec,
                pre_grinding_spec: entry.pre_grinding_spec,
                product_shape_after: entry.product_shape_after,
                product_shape_before: entry.product_shape_before,
                relief: entry.relief,
                wheel_radius: entry.wheel_radius,
              });
            }}
          />
        </div>
        <select
          id="machine-select"
          value={design.machine_type}
          onChange={(event) => onMachine(event.target.value)}
          disabled={!machines.length}
          aria-busy={machinesLoading}
        >
          {!machines.length && (
            <option value="">
              {machinesLoading
                ? "正在读取机台…"
                : machinesError
                  ? "机台配置读取失败"
                  : "没有可用的机台"}
            </option>
          )}
          {machines.map((machine) => (
            <option
              key={machine.id}
              value={machine.id}
              disabled={!machine.supported_by_web_generation}
            >
              {machine.name}
            </option>
          ))}
        </select>
        {machinesError && (
          <div className="inline-error" role="alert">
            <AlertTriangle size={14} aria-hidden="true" />
            <span>{machinesError}</span>
            <button
              type="button"
              className="link-button"
              onClick={onRetryMachines}
              disabled={machinesLoading}
            >
              <CrossfadeIcon
                active={machinesLoading}
                activeIcon={<Loader2 className="spin" size={13} />}
                inactiveIcon={<RotateCcw size={13} />}
              />
              重试
            </button>
          </div>
        )}
        {selectedMachine && !selectedMachine.supported_by_web_generation && (
          <p className="field-warning">
            <AlertTriangle size={13} aria-hidden="true" />
            该机台暂不支持网页端生成，请改用桌面引擎。
          </p>
        )}
      </div>
      <div className="rail-form-section">
        <label htmlFor="finished-shape">
          成品形态
          <select
            id="finished-shape"
            value={design.product_shape_after}
            onChange={(event) =>
              onUpdate(
                "product_shape_after",
                event.target.value as DesignInput["product_shape_after"],
              )
            }
          >
            <option value="bread_shape">馒头型（单 R）</option>
            <option value="tile_shape">瓦型（双 R）</option>
          </select>
        </label>
        <SpecField
          id="finished-spec"
          label="成品规格"
          kind="finished"
          shape={design.product_shape_after}
          pairedShape={design.product_shape_before}
          value={design.finished_spec}
          submitAttempted={submitAttempted}
          onChange={(value) => onUpdate("finished_spec", value)}
          onSwitchShape={(nextShape) => {
            if (nextShape === "bread_shape" || nextShape === "tile_shape") {
              onUpdate("product_shape_after", nextShape);
            }
          }}
        />
      </div>
      <div className="rail-form-section">
        <label htmlFor="preform-shape">
          成型磨前形态
          <select
            id="preform-shape"
            value={design.product_shape_before}
            aria-invalid={Boolean(shapeCombinationError)}
            onChange={(event) =>
              onUpdate(
                "product_shape_before",
                event.target.value as DesignInput["product_shape_before"],
              )
            }
          >
            <option value="rectangular_block">方块</option>
            <option
              value="same_r_tile"
              disabled={design.product_shape_after === "bread_shape"}
            >
              {design.product_shape_after === "bread_shape"
                ? "同 R 瓦型（仅限瓦型成品）"
                : "同 R 瓦型"}
            </option>
          </select>
        </label>
        {shapeCombinationError && (
          <div className="shape-recovery" role="alert">
            <span>{shapeCombinationError}</span>
            <button
              type="button"
              className="shape-recovery-btn"
              onClick={() =>
                onUpdate("product_shape_before", "rectangular_block")
              }
            >
              改磨前为方块
            </button>
            <button
              type="button"
              className="shape-recovery-btn"
              onClick={() => onUpdate("product_shape_after", "tile_shape")}
            >
              改成品为瓦型
            </button>
          </div>
        )}
        <SpecField
          id="preform-spec"
          label="成型磨前规格"
          kind="preform"
          shape={design.product_shape_before}
          pairedShape={design.product_shape_after}
          value={design.pre_grinding_spec}
          submitAttempted={submitAttempted}
          onChange={(value) => onUpdate("pre_grinding_spec", value)}
          onSwitchShape={(nextShape) => {
            if (
              nextShape === "rectangular_block" ||
              nextShape === "same_r_tile"
            ) {
              onUpdate("product_shape_before", nextShape);
            }
          }}
        />
      </div>
      <div className="rail-form-section">
        <div className="rail-field-pair">
          <label htmlFor="relief-input">
            侧部避空
            <input
              id="relief-input"
              value={design.relief}
              spellCheck={false}
              aria-invalid={showReliefError}
              title="数量-直径，例如 4-1；中心固定 2×R0.50"
              aria-description="数量-直径，例如 4-1；中心固定 2×R0.50"
              onChange={(event) => onUpdate("relief", event.target.value)}
              onBlur={() => {
                setReliefTouched(true);
                const normalized = normalizeSpec(design.relief);
                if (normalized !== design.relief) {
                  onUpdate("relief", normalized);
                }
              }}
            />
          </label>
          <label htmlFor="wheel-radius-input">
            砂轮半径（mm）
            <input
              id="wheel-radius-input"
              type="text"
              inputMode="decimal"
              value={wheelRadiusText}
              placeholder="80"
              aria-invalid={showWheelError}
              onChange={(event) => onWheelRadiusTextChange(event.target.value)}
              onBlur={() => {
                setWheelTouched(true);
                const trimmed = wheelRadiusText.trim();
                const parsed = Number(trimmed);
                if (trimmed && Number.isFinite(parsed) && parsed > 0) {
                  onWheelRadiusTextChange(String(parsed));
                }
              }}
            />
          </label>
        </div>
        {showReliefError && (
          <p className="field-error" role="alert">
            <AlertTriangle size={13} aria-hidden="true" />
            {reliefError ?? "避空格式应为“数量-直径”，例如 4-1 或 4-0.6。"}
          </p>
        )}
        {showWheelError && (
          <p className="field-error" role="alert">
            <AlertTriangle size={13} aria-hidden="true" />
            砂轮半径必须大于 0。
          </p>
        )}
      </div>
      <details className="process-details">
        <summary>工艺选项</summary>
        <div>
          {(
            [
              [
                "single_side_or_high_requirement",
                "磨单边 / 高要求",
                "厚度间隙采用 0.09 mm",
              ],
              [
                "high_symmetry_requirement",
                "高对称度槽宽",
                "槽宽间隙采用 0.03 mm",
              ],
              ["large_tile_clearance", "大瓦放宽槽宽", "槽宽间隙采用 0.08 mm"],
            ] as const
          ).map(([key, label, hint]) => (
            <label className="check-option" key={key}>
              <input
                type="checkbox"
                checked={design[key]}
                disabled={
                  key === "large_tile_clearance"
                    ? design.high_symmetry_requirement
                    : key === "high_symmetry_requirement"
                      ? design.large_tile_clearance
                      : false
                }
                onChange={(event) => onUpdate(key, event.target.checked)}
              />
              <span>
                {label}
                <small>{hint}</small>
              </span>
            </label>
          ))}
          <button
            type="button"
            className="link-button reset-options"
            onClick={() =>
              onPatchDesign({
                single_side_or_high_requirement: false,
                high_symmetry_requirement: false,
                large_tile_clearance: false,
              })
            }
            disabled={
              !design.single_side_or_high_requirement &&
              !design.high_symmetry_requirement &&
              !design.large_tile_clearance
            }
          >
            <RotateCcw size={13} aria-hidden="true" />
            重置工艺选项
          </button>
        </div>
      </details>
    </>
  );
}

function SnapshotRows({
  design,
  machine,
}: {
  design: DesignInput;
  machine: Machine | null;
}) {
  return (
    <dl className="snapshot-rows">
      <dt>机台</dt>
      <dd>
        {machine?.name ?? design.machine_type}
        <small>
          {machine?.guide_length} mm · {design.wheel_sequence.join(" / ")}
        </small>
      </dd>
      <dt>成品</dt>
      <dd>{design.finished_spec}</dd>
      <dt>磨前</dt>
      <dd>{design.pre_grinding_spec}</dd>
    </dl>
  );
}

function CalculationRows({
  validation,
  activeRowKey,
  onHoverRow,
  onToggleRow,
}: {
  validation: ValidationResult;
  activeRowKey: CalcRowKey | null;
  onHoverRow: (key: CalcRowKey | null) => void;
  onToggleRow: (key: CalcRowKey) => void;
}) {
  const d = validation.derived;
  const reliefCount = resolveReliefCount(d);

  const rowProps = (key: CalcRowKey, extraClass?: string) => ({
    type: "button" as const,
    className: `calc-row is-static${extraClass ? ` ${extraClass}` : ""}${
      activeRowKey === key ? " is-highlighted" : ""
    }`,
    "aria-pressed": activeRowKey === key,
    onMouseEnter: () => onHoverRow(key),
    onMouseLeave: () => onHoverRow(null),
    onFocus: () => onHoverRow(key),
    onBlur: () => onHoverRow(null),
    onClick: () => onToggleRow(key),
  });

  return (
    <div className="calculation-rows" aria-label="关键计算参数（悬停或点击高亮对应图纸特征）">
      <button {...rowProps("slot_width", "main-value")}>
        <span>槽宽</span>
        <strong>
          {mm(d.slot_width)} <small>mm</small>
        </strong>
        <p>±{mm(d.slot_width_tolerance)} mm</p>
      </button>
      <button {...rowProps("guide_thickness")}>
        <span>导轨厚度</span>
        <strong>
          {mm(d.guide_thickness)} <small>mm</small>
        </strong>
      </button>
      <button {...rowProps("center_opening")}>
        <span>入丝口</span>
        <strong>
          {mm(d.center_opening)} <small>mm</small>
        </strong>
      </button>
      <button {...rowProps("relief")}>
        <span>侧部避空</span>
        <strong>
          {reliefCount} × Ø{mm(d.relief_diameter)}{" "}
          <small>mm / R{mm(d.relief_radius)}</small>
        </strong>
      </button>
      <button {...rowProps("center_transition")}>
        <span>中心过渡</span>
        <strong>
          {validation.derived.center_transition_count} × R
          {mm(d.center_transition_radius)}
        </strong>
      </button>
      <button {...rowProps("wheel_radius")}>
        <span>砂轮半径</span>
        <strong>
          R{mm(validation.decision.process_options.wheel_radius)}{" "}
          <small>mm</small>
        </strong>
      </button>
      {validation.decision.arc_radius != null && (
        <button {...rowProps("arc_radius")}>
          <span>
            型腔 R
            {validation.decision.arc_side === "lower"
              ? "（下侧）"
              : validation.decision.arc_side === "upper"
                ? "（上侧）"
                : ""}
          </span>
          <strong>R{mm(validation.decision.arc_radius)}</strong>
        </button>
      )}
    </div>
  );
}

const STEP2_LAYOUT_SYNC_DEBOUNCE_MS = 180;

export function Workbench({
  design,
  designEpoch = 0,
  machines,
  machinesLoading,
  machinesError,
  selectedMachine,
  job,
  onMachine,
  onUpdate,
  onPatchDesign,
  onDimensionOffsetsChange,
  onHistoryRefresh,
  onNew,
  onRetryMachines,
  onOpenSettings,
  draftRestored,
  onDismissDraft,
  onClearDraft,
  artifactActions,
}: {
  design: DesignInput;
  designEpoch?: number;
  machines: Machine[];
  machinesLoading: boolean;
  machinesError: string | null;
  selectedMachine: Machine | null;
  job: Job;
  onMachine: (id: string) => void;
  onUpdate: <K extends keyof DesignInput>(
    key: K,
    value: DesignInput[K],
  ) => void;
  onPatchDesign: (patch: Partial<DesignInput>) => void;
  onDimensionOffsetsChange?: (offsets: DimensionOffsetOverride[]) => void;
  onHistoryRefresh?: () => void;
  onNew: () => void;
  onRetryMachines: () => void;
  onOpenSettings: () => void;
  draftRestored: boolean;
  onDismissDraft: () => void;
  onClearDraft: () => void;
  artifactActions: (file: GeneratedFile) => ReactNode;
}) {
  const toast = useToast();
  const { validation, progress } = job;
  const rail = useRef<HTMLElement>(null);
  const stepperWrapRef = useRef<HTMLDivElement>(null);
  const stepperIndicatorRef = useRef<HTMLDivElement>(null);
  useStepperGlide(stepperWrapRef, stepperIndicatorRef, job.step);

  // Buffered string state for wheel_radius so Backspace never snaps to 0.
  const [wheelRadiusText, setWheelRadiusText] = useState(() =>
    Number.isFinite(design.wheel_radius) && design.wheel_radius > 0
      ? String(design.wheel_radius)
      : "80",
  );
  const lastCommittedRadius = useRef(design.wheel_radius);
  const lastDesignEpoch = useRef(designEpoch);
  useEffect(() => {
    if (
      design.wheel_radius !== lastCommittedRadius.current ||
      designEpoch !== lastDesignEpoch.current
    ) {
      lastCommittedRadius.current = design.wheel_radius;
      lastDesignEpoch.current = designEpoch;
      setWheelRadiusText(
        Number.isFinite(design.wheel_radius) && design.wheel_radius > 0
          ? String(design.wheel_radius)
          : "",
      );
      setSubmitAttempted(false);
    }
  }, [design.wheel_radius, designEpoch]);

  const handleWheelRadiusTextChange = useCallback(
    (rawText: string) => {
      // Allow digits, a single decimal dot, or empty while editing.
      const cleaned = rawText.replace(/[^\d.]/g, "");
      setWheelRadiusText(cleaned);
      const parsed = Number(cleaned);
      if (cleaned !== "" && Number.isFinite(parsed) && parsed > 0) {
        lastCommittedRadius.current = parsed;
        onUpdate("wheel_radius", parsed);
      }
    },
    [onUpdate],
  );

  const parsedWheelRadius = Number(wheelRadiusText.trim());
  const wheelRadiusValid =
    wheelRadiusText.trim() !== "" &&
    Number.isFinite(parsedWheelRadius) &&
    parsedWheelRadius > 0;

  const [submitAttempted, setSubmitAttempted] = useState(false);
  const [leaveConfirmOpen, setLeaveConfirmOpen] = useState(false);

  // Bidirectional rail <-> canvas highlighting state.
  const [hoveredRowKey, setHoveredRowKey] = useState<CalcRowKey | null>(null);
  const [pinnedRowKey, setPinnedRowKey] = useState<CalcRowKey | null>(null);
  const activeRowKey = hoveredRowKey ?? pinnedRowKey;

  useEffect(() => {
    setHoveredRowKey(null);
    setPinnedRowKey(null);
  }, [job.step, design.machine_type]);

  // Recent specs quick-pick storage per machine (last 5 validated/generated specs).
  const recentSpecsState = usePersistentState<Record<string, RecentSpecEntry[]>>(
    "recent-specs",
    {},
    { delay: 200 },
  );
  const setRecentSpecs = recentSpecsState.setValue;
  const recordRecentSpec = useCallback(
    (input: DesignInput) => {
      if (
        !input.machine_type ||
        !input.finished_spec.trim() ||
        !input.pre_grinding_spec.trim()
      ) {
        return;
      }
      const entry: RecentSpecEntry = {
        finished_spec: input.finished_spec.trim(),
        pre_grinding_spec: input.pre_grinding_spec.trim(),
        product_shape_after: input.product_shape_after,
        product_shape_before: input.product_shape_before,
        relief: input.relief.trim() || "4-1",
        wheel_radius: input.wheel_radius,
        savedAt: new Date().toISOString(),
      };
      const entrySig = `${entry.finished_spec}|${entry.pre_grinding_spec}|${entry.product_shape_after}|${entry.product_shape_before}|${entry.relief}|${entry.wheel_radius}`;
      setRecentSpecs((previous) => {
        const list = previous[input.machine_type] ?? [];
        const deduped = list.filter(
          (item) =>
            `${item.finished_spec}|${item.pre_grinding_spec}|${item.product_shape_after}|${item.product_shape_before}|${item.relief}|${item.wheel_radius}` !==
            entrySig,
        );
        return {
          ...previous,
          [input.machine_type]: [entry, ...deduped].slice(0, 5),
        };
      });
    },
    [setRecentSpecs],
  );

  const lastRecordedValidationRef = useRef<ValidationResult | null>(null);
  useEffect(() => {
    if (
      validation &&
      job.reviewed &&
      validation !== lastRecordedValidationRef.current
    ) {
      lastRecordedValidationRef.current = validation;
      recordRecentSpec(job.reviewed);
    }
  }, [validation, job.reviewed, recordRecentSpec]);

  useLayoutEffect(() => {
    if (rail.current) rail.current.scrollTop = 0;
  }, [job.step, progress?.status]);
  useLayoutEffect(() => {
    if (job.error && rail.current) rail.current.scrollTop = 0;
  }, [job.error]);

  const passed =
    progress?.status === "passed" &&
    progress.result?.ok &&
    progress.result.release_allowed;
  const gateMismatch = progress?.status === "passed" && !passed;
  const failed = progress?.status === "failed" || gateMismatch;
  const isRunning =
    job.step === 3 && (job.starting || progress?.status === "running");

  // Direct-manipulation dimension layout draft & undo stack (Step 2 auto-sync / Step 3 explicit save).
  const [dimEditHistory, setDimEditHistory] = useState<DimensionEditHistory>(
    () => createDimensionEditHistory(design.dimension_offsets),
  );
  const [step2DebouncePending, setStep2DebouncePending] = useState(false);
  const [savingDimensionLayout, setSavingDimensionLayout] = useState(false);
  const [step3LayoutError, setStep3LayoutError] = useState<string | null>(null);
  const step2SyncTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const saveLayoutAbortRef = useRef<AbortController | null>(null);
  const designRef = useRef(design);
  designRef.current = design;
  const dimEditHistoryRef = useRef(dimEditHistory);
  dimEditHistoryRef.current = dimEditHistory;

  const cancelPendingStep2Sync = useCallback(() => {
    if (step2SyncTimerRef.current) {
      clearTimeout(step2SyncTimerRef.current);
      step2SyncTimerRef.current = null;
    }
    setStep2DebouncePending(false);
  }, []);

  useEffect(
    () => () => {
      if (step2SyncTimerRef.current) clearTimeout(step2SyncTimerRef.current);
      saveLayoutAbortRef.current?.abort();
    },
    [],
  );

  const dimSessionKey =
    job.step === 2 && validation?.scene
      ? `step2:${designEpoch}:${job.reviewed?.machine_type ?? design.machine_type}`
      : job.step === 3 && passed && job.jobId
        ? `step3:${job.jobId}`
        : `idle:${designEpoch}:${job.step}`;
  const lastDimSessionKeyRef = useRef<string>("");
  useEffect(() => {
    if (lastDimSessionKeyRef.current === dimSessionKey) return;
    lastDimSessionKeyRef.current = dimSessionKey;
    cancelPendingStep2Sync();
    saveLayoutAbortRef.current?.abort();
    saveLayoutAbortRef.current = null;
    setSavingDimensionLayout(false);
    setStep3LayoutError(null);
    if (dimSessionKey.startsWith("step3:")) {
      const saved =
        progress?.result?.dimension_offsets ??
        job.reviewed?.dimension_offsets ??
        designRef.current.dimension_offsets;
      setDimEditHistory(reconcileDimensionEditHistory(saved));
    } else if (dimSessionKey.startsWith("step2:")) {
      const initial =
        job.reviewed?.dimension_offsets ?? designRef.current.dimension_offsets;
      setDimEditHistory(reconcileDimensionEditHistory(initial));
    } else {
      setDimEditHistory(
        reconcileDimensionEditHistory(designRef.current.dimension_offsets),
      );
    }
  }, [
    dimSessionKey,
    cancelPendingStep2Sync,
    job.reviewed?.dimension_offsets,
    progress?.result?.dimension_offsets,
  ]);

  const scheduleStep2Sync = useCallback(
    (nextOffsets: DimensionOffsetOverride[]) => {
      const normalized = normalizeDimensionOffsets(nextOffsets);
      onDimensionOffsetsChange?.(normalized);
      if (step2SyncTimerRef.current) {
        clearTimeout(step2SyncTimerRef.current);
        step2SyncTimerRef.current = null;
      }
      if (
        areOffsetsEqual(normalized, job.renderedOffsets) &&
        !job.layoutSyncing &&
        !job.layoutSyncError
      ) {
        setStep2DebouncePending(false);
        return;
      }
      setStep2DebouncePending(true);
      step2SyncTimerRef.current = setTimeout(() => {
        step2SyncTimerRef.current = null;
        setStep2DebouncePending(false);
        const base = designRef.current;
        const nextDesign: DesignInput = { ...base };
        if (normalized.length > 0) nextDesign.dimension_offsets = normalized;
        else delete nextDesign.dimension_offsets;
        void job.syncReviewedLayout(nextDesign);
      }, STEP2_LAYOUT_SYNC_DEBOUNCE_MS);
    },
    [
      job.layoutSyncError,
      job.layoutSyncing,
      job.renderedOffsets,
      job.syncReviewedLayout,
      onDimensionOffsetsChange,
    ],
  );

  const handleDimensionOffsetsChange = useCallback(
    (nextOffsets: DimensionOffsetOverride[]) => {
      const nextHistory = commitDimensionEdit(
        dimEditHistoryRef.current,
        nextOffsets,
      );
      if (nextHistory === dimEditHistoryRef.current) return;
      dimEditHistoryRef.current = nextHistory;
      setDimEditHistory(nextHistory);
      setStep3LayoutError(null);
      if (job.step === 2) {
        scheduleStep2Sync(nextHistory.present);
      }
    },
    [job.step, scheduleStep2Sync],
  );

  const handleUndoDimensionOffsets = useCallback(() => {
    const nextHistory = undoDimensionEdit(dimEditHistoryRef.current);
    if (nextHistory === dimEditHistoryRef.current) return;
    dimEditHistoryRef.current = nextHistory;
    setDimEditHistory(nextHistory);
    setStep3LayoutError(null);
    if (job.step === 2) {
      scheduleStep2Sync(nextHistory.present);
    }
  }, [job.step, scheduleStep2Sync]);

  const handleResetDimensionOffsets = useCallback(() => {
    const nextHistory = resetDimensionEdit(dimEditHistoryRef.current);
    if (nextHistory === dimEditHistoryRef.current) return;
    dimEditHistoryRef.current = nextHistory;
    setDimEditHistory(nextHistory);
    setStep3LayoutError(null);
    if (job.step === 2) {
      scheduleStep2Sync(nextHistory.present);
    }
  }, [job.step, scheduleStep2Sync]);

  const handleSaveDimensionOffsets = useCallback(async () => {
    if (job.step !== 3 || !passed || !job.jobId || savingDimensionLayout) {
      return;
    }
    const taskId = job.jobId;
    const offsetsToSave = normalizeDimensionOffsets(
      dimEditHistoryRef.current.present,
    );
    saveLayoutAbortRef.current?.abort();
    const controller = new AbortController();
    saveLayoutAbortRef.current = controller;
    setSavingDimensionLayout(true);
    setStep3LayoutError(null);

    try {
      const response = await api.updateTaskDimensionLayout(
        taskId,
        offsetsToSave,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      if (!response.ok || !response.release_allowed) {
        throw new Error("正式图纸校验未通过，未覆盖已有正式图纸。");
      }
      job.applyLayoutUpdate(response);
      const persistedOffsets = normalizeDimensionOffsets(
        response.dimension_offsets ?? offsetsToSave,
      );
      const reconciled = reconcileDimensionEditHistory(persistedOffsets);
      dimEditHistoryRef.current = reconciled;
      setDimEditHistory(reconciled);
      onDimensionOffsetsChange?.(persistedOffsets);
      onHistoryRefresh?.();
      toast.success("标注位置已更新并重新写入图纸");
    } catch (failure) {
      if (controller.signal.aborted) return;
      const message =
        failure instanceof Error
          ? failure.message
          : "标注位置更新失败，请检查标注是否重叠。";
      setStep3LayoutError(message);
      toast.error("保存标注位置失败", message);
    } finally {
      if (saveLayoutAbortRef.current === controller) {
        saveLayoutAbortRef.current = null;
        setSavingDimensionLayout(false);
      }
    }
  }, [
    job,
    onDimensionOffsetsChange,
    onHistoryRefresh,
    passed,
    savingDimensionLayout,
    toast,
  ]);

  const handleGenerateClick = useCallback(() => {
    cancelPendingStep2Sync();
    const currentOffsets = normalizeDimensionOffsets(
      dimEditHistoryRef.current.present,
    );
    const nextDesign: DesignInput = { ...designRef.current };
    if (currentOffsets.length > 0) {
      nextDesign.dimension_offsets = currentOffsets;
    } else {
      delete nextDesign.dimension_offsets;
    }
    void job.generate(nextDesign);
  }, [cancelPendingStep2Sync, job]);

  const editableDimensions =
    (job.step === 2 && Boolean(validation?.scene)) ||
    (job.step === 3 && Boolean(passed && job.jobId));
  const dimensionEditMode: "preview" | "release" | null =
    job.step === 2 && Boolean(validation?.scene)
      ? "preview"
      : job.step === 3 && Boolean(passed && job.jobId)
        ? "release"
        : null;
  const hasUnsavedDimensionOffsets =
    dimensionEditMode === "release"
      ? !areOffsetsEqual(dimEditHistory.present, job.renderedOffsets)
      : false;
  const inputError = job.step === 1 && Boolean(job.error);
  const files = Object.entries(progress?.result?.files ?? {}).filter(
    (entry): entry is [string, GeneratedFile] => Boolean(entry[1]),
  );
  const formalFiles = files
    .filter(([key]) => key === "release_dxf" || key === "release_dwg")
    .sort(([a], [b]) =>
      a === "release_dwg" ? -1 : b === "release_dwg" ? 1 : 0,
    );
  const otherFiles = files.filter(
    ([key]) => key !== "release_dxf" && key !== "release_dwg",
  );
  const diagnosticFiles = files.filter(
    ([key]) => key === "debug_dxf" || key === "report_json",
  );
  const hasReleaseDwg = Boolean(progress?.result?.files?.release_dwg);
  const hasReleaseDxf = Boolean(progress?.result?.files?.release_dxf);
  const isStorageCompacted =
    hasReleaseDwg &&
    (Boolean(progress?.result?.storage_compacted) || !hasReleaseDxf);

  const finishedPreview = useMemo(
    () =>
      parseSpec(design.finished_spec, "finished", design.product_shape_after),
    [design.finished_spec, design.product_shape_after],
  );
  const preformPreview = useMemo(
    () =>
      parseSpec(
        design.pre_grinding_spec,
        "preform",
        design.product_shape_before,
      ),
    [design.pre_grinding_spec, design.product_shape_before],
  );
  const reliefValid = Boolean(parseRelief(design.relief));
  const shapeCombinationError = validateShapeCombination(
    design.product_shape_after,
    design.product_shape_before,
  );

  const inputsSyntacticallyValid =
    Boolean(selectedMachine?.supported_by_web_generation) &&
    Boolean(design.finished_spec.trim()) &&
    Boolean(design.pre_grinding_spec.trim()) &&
    !finishedPreview.error &&
    !preformPreview.error &&
    !shapeCombinationError &&
    reliefValid &&
    wheelRadiusValid;

  const canValidate = inputsSyntacticallyValid && !job.validating;

  // Step 1 debounced live parametric preview (reuses snapshot on "确认计算").
  useEffect(() => {
    if (job.step !== 1) return;
    if (!design.finished_spec.trim() || !design.pre_grinding_spec.trim()) {
      job.clearLivePreview();
      return;
    }
    if (inputsSyntacticallyValid) {
      job.validateLive(design, { debounceMs: 400, includeScene: true });
    }
  }, [
    job.step,
    inputsSyntacticallyValid,
    design,
    job.validateLive,
    job.clearLivePreview,
  ]);

  const scene =
    job.step === 1
      ? (job.livePreview?.scene ?? null)
      : gateMismatch
        ? (validation?.scene ?? null)
        : (progress?.scene ?? validation?.scene ?? null);

  const canvasHighlight = useMemo<{
    role: string | null;
    group: DrawingPrimitiveGroup | null;
  }>(() => {
    if (!activeRowKey) return { role: null, group: null };
    const spec = CALC_HIGHLIGHT_MAP[activeRowKey];
    if (spec.role && sceneHasAnyRole(scene, spec.aliases)) {
      return { role: spec.role, group: null };
    }
    return { role: null, group: spec.fallbackGroup };
  }, [activeRowKey, scene]);

  const handleCanvasNotify = useCallback(
    (
      message: string,
      tone: "success" | "info" | "warning" | "error" = "success",
    ) => {
      if (tone === "error") toast.error(message);
      else if (tone === "warning") toast.warning(message);
      else if (tone === "info") toast.info(message);
      else toast.success(message);
    },
    [toast],
  );

  const handleCanvasSelectRole = useCallback((role: string | null) => {
    if (role === null) {
      setPinnedRowKey(null);
      setHoveredRowKey(null);
      return;
    }
    const mapped = mapCanvasRoleToCalcKey(role);
    setPinnedRowKey(mapped);
    if (!mapped) {
      setHoveredRowKey(null);
    }
  }, []);

  const focusErrorField = useCallback((message: string | null) => {
    const fieldId = resolveErrorFieldId(message);
    requestAnimationFrame(() => document.getElementById(fieldId)?.focus());
  }, []);

  const backToInput = useCallback(
    (errorText?: string | null) => {
      cancelPendingStep2Sync();
      saveLayoutAbortRef.current?.abort();
      saveLayoutAbortRef.current = null;
      setSavingDimensionLayout(false);
      setStep3LayoutError(null);
      job.invalidateReview();
      setSubmitAttempted(false);
      focusErrorField(errorText ?? job.error ?? progress?.error ?? null);
    },
    [cancelPendingStep2Sync, job, progress?.error, focusErrorField],
  );

  const requestBackToStep1 = useCallback(() => {
    if (isRunning) {
      setLeaveConfirmOpen(true);
      return;
    }
    backToInput();
  }, [isRunning, backToInput]);

  const handleValidateClick = useCallback(() => {
    setSubmitAttempted(true);
    if (!canValidate) return;
    void job.validate(design);
  }, [canValidate, job, design]);

  const step3FailureMessage = gateMismatch
    ? "任务状态与正式图纸门禁结果不一致，未允许打开或导出正式图纸。请查看校验报告并重新生成。"
    : job.error ||
      progress?.error ||
      progress?.message ||
      "图纸生成被阻断，请修正参数后重试。";

  const failingStageLabel = useMemo(() => {
    if (gateMismatch) return "正式图纸门禁";
    const failedEvent = [...(progress?.events ?? [])]
      .reverse()
      .find((event) => event.status === "failed");
    const stageKey = failedEvent?.stage ?? progress?.stage;
    return stageKey ? (STAGE_LABEL_MAP[stageKey] ?? stageKey) : null;
  }, [gateMismatch, progress]);

  const recentForMachine = recentSpecsState.value[design.machine_type] ?? [];
  const liveDerived = job.step === 1 ? job.livePreview?.derived : null;
  const liveArcRadius =
    job.step === 1 ? (job.livePreview?.decision.arc_radius ?? null) : null;

  return (
    <section
      className="workbench"
      onKeyDown={(event) => {
        if (!(event.metaKey || event.ctrlKey) || event.key !== "Enter") return;
        if (job.step === 1) {
          event.preventDefault();
          handleValidateClick();
        } else if (job.step === 2 && !job.starting) {
          event.preventDefault();
          handleGenerateClick();
        }
      }}
    >
      <div ref={stepperWrapRef} className="workbench-steps-wrap">
        <div
          ref={stepperIndicatorRef}
          className="stepper-indicator"
          aria-hidden="true"
        />
        <ol className="workbench-steps" aria-label="设计生成步骤">
          {["输入参数", "确认计算", "生成结果"].map((label, index) => {
            const stepNumber = index + 1;
            const isCurrent = job.step === stepNumber;
            const isDone = job.step > stepNumber;
            const canJumpBack = index === 0 && job.step > 1;
            return (
              <li
                key={label}
                className={isCurrent ? "current" : isDone ? "done" : ""}
                aria-current={isCurrent ? "step" : undefined}
              >
                {canJumpBack ? (
                  <button
                    type="button"
                    data-step-anchor={stepNumber}
                    className="step-trigger step-anchor is-static"
                    onClick={requestBackToStep1}
                    title="返回第 1 步修改参数"
                  >
                    <span className="step-badge">
                      <Check size={13} strokeWidth={2.2} aria-hidden="true" />
                    </span>
                    <strong>{label}</strong>
                  </button>
                ) : (
                  <span data-step-anchor={stepNumber} className="step-anchor">
                    <span className="step-badge">
                      {isDone ? (
                        <Check size={13} strokeWidth={2.2} aria-hidden="true" />
                      ) : (
                        stepNumber
                      )}
                    </span>
                    <strong>{label}</strong>
                  </span>
                )}
              </li>
            );
          })}
        </ol>
      </div>
      <div className="workbench-body">
        <aside ref={rail} className="parameter-rail">
          {draftRestored && job.step === 1 && (
            <div className="draft-notice" role="status">
              <RotateCcw size={15} aria-hidden="true" />
              <div>
                <strong>已恢复上次草稿</strong>
              </div>
              <button
                type="button"
                className="link-button"
                onClick={onDismissDraft}
              >
                保留
              </button>
              <button
                type="button"
                className="link-button danger"
                onClick={onClearDraft}
              >
                清除
              </button>
            </div>
          )}
          {/* On Step 3 failures, show ONE unified structured error card below instead of duplicating here. */}
          {job.step !== 3 && job.error && (
            <div className="workbench-error" role="alert">
              {job.error}
            </div>
          )}
          {job.step === 1 ? (
            <InputRail
              design={design}
              machines={machines}
              machinesLoading={machinesLoading}
              machinesError={machinesError}
              selectedMachine={selectedMachine}
              wheelRadiusText={wheelRadiusText}
              wheelRadiusValid={wheelRadiusValid}
              submitAttempted={submitAttempted}
              recentSpecs={recentForMachine}
              onWheelRadiusTextChange={handleWheelRadiusTextChange}
              onMachine={onMachine}
              onUpdate={onUpdate}
              onPatchDesign={onPatchDesign}
              onRetryMachines={onRetryMachines}
            />
          ) : job.step === 2 && validation ? (
            <div className="rail-stage stagger-group" key="rail-step-2">
              <div className="rail-heading">
                <h2>计算结果</h2>
              </div>
              <SnapshotRows
                design={job.reviewed ?? design}
                machine={validation.machine}
              />
              <CalculationRows
                validation={validation}
                activeRowKey={activeRowKey}
                onHoverRow={setHoveredRowKey}
                onToggleRow={(key) =>
                  setPinnedRowKey((prev) => (prev === key ? null : key))
                }
              />
              {validation.decision.warnings.map((warning) => (
                <p className="rail-warning" key={warning}>
                  {warning}
                </p>
              ))}
              {validation.parsed && (
                <details className="parsed-details">
                  <summary>查看引擎解析字段</summary>
                  {Object.entries(validation.parsed).map(([group, values]) => (
                    <div key={group}>
                      <strong>{group === "finished" ? "成品" : "磨前"}</strong>
                      <dl>
                        {Object.entries(values).map(([key, value]) => (
                          <div key={key}>
                            <dt title={key}>
                              {PARSED_FIELD_LABELS[key] ?? key}
                            </dt>
                            <dd>{formatParsedValue(key, value)}</dd>
                          </div>
                        ))}
                      </dl>
                    </div>
                  ))}
                </details>
              )}
            </div>
          ) : (
            <div
              className="rail-stage stagger-group"
              key={`rail-step-3-${passed ? "passed" : failed ? "failed" : "running"}`}
            >
              <div
                className={`rail-heading ${failed ? "failed" : passed ? "passed" : ""}`}
              >
                <h2>
                  {job.connectionError
                    ? "等待恢复连接"
                    : passed
                      ? "生成结果"
                      : failed
                        ? "图纸生成被阻断"
                        : "正在绘制与校验"}
                </h2>
                {!passed && !failed && (
                  <p>
                    {job.starting
                      ? "正在提交当前输入快照…"
                      : (progress?.message ?? "正在连接当前任务…")}
                  </p>
                )}
                <Elapsed
                  progress={progress}
                  starting={job.starting}
                  disconnected={Boolean(job.connectionError)}
                />
              </div>
              <div className="stage-announcement sr-only" role="status">
                {progress?.stage} {progress?.message}
              </div>
              {job.jobId && (
                <p className="task-id">
                  <span>任务</span>
                  <code>{job.jobId}</code>
                  <CopyIconButton
                    value={job.jobId}
                    size={13}
                    ariaLabel="复制任务 ID"
                    title="复制任务 ID"
                    successMessage="任务 ID 已复制"
                  />
                </p>
              )}
              {job.connectionError && (
                <div className="rail-warning" role="alert">
                  <p>
                    <WifiOff size={14} aria-hidden="true" />
                    进度连接中断：{job.connectionError}
                  </p>
                  <button
                    type="button"
                    className="button secondary with-icon"
                    onClick={job.reconnect}
                  >
                    <RotateCcw size={14} aria-hidden="true" />
                    重新连接任务
                  </button>
                </div>
              )}
              {failed && (
                <div className="step3-error-card" role="alert">
                  <div className="step3-error-header">
                    <AlertTriangle size={15} aria-hidden="true" />
                    {failingStageLabel && (
                      <span className="stage-badge">{failingStageLabel}</span>
                    )}
                  </div>
                  <p>{step3FailureMessage}</p>
                  <div className="step3-error-actions">
                    <button
                      type="button"
                      className="button secondary mini"
                      onClick={() => backToInput(step3FailureMessage)}
                    >
                      返回修正
                    </button>
                  </div>
                  {diagnosticFiles.length > 0 && (
                    <div className="step3-diag-files">
                      {diagnosticFiles.map(([key, file]) => (
                        <div
                          className="step3-diag-row"
                          key={`${job.jobId}-diag-${key}`}
                        >
                          <span>{file.label}</span>
                          {artifactActions(file)}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
              {passed ? (
                <>
                  <GateAuditStrip
                    auditSummary={progress?.result?.audit_summary}
                    dwgExport={progress?.result?.dwg_export}
                    releaseAllowed={Boolean(progress?.result?.release_allowed)}
                    hasDwgFile={Boolean(progress?.result?.files?.release_dwg)}
                    animateKey={job.jobId ? `${job.jobId}:passed` : "passed"}
                    onOpenSettings={onOpenSettings}
                  />
                  {formalFiles.map(([key, file]) => (
                    <div className="formal-file" key={`${job.jobId}-${key}`}>
                      <strong>{file.label}</strong>
                      <small>{file.name}</small>
                      {artifactActions(file)}
                    </div>
                  ))}
                  {isStorageCompacted && (
                    <p className="compacted-storage-hint">
                      已按精简模式释放 DXF，保留正式 DWG
                    </p>
                  )}
                  {validation && (
                    <CalculationRows
                      validation={validation}
                      activeRowKey={activeRowKey}
                      onHoverRow={setHoveredRowKey}
                      onToggleRow={(key) =>
                        setPinnedRowKey((prev) => (prev === key ? null : key))
                      }
                    />
                  )}
                  <details className="secondary-files">
                    <summary>校验报告与辅助文件（{otherFiles.length}）</summary>
                    {otherFiles.map(([key, file]) => (
                      <div key={`${job.jobId}-${key}`}>
                        <strong>{file.label}</strong>
                        {artifactActions(file)}
                      </div>
                    ))}
                  </details>
                </>
              ) : (
                <>
                  {failed && progress?.result?.audit_summary && (
                    <GateAuditStrip
                      auditSummary={progress.result.audit_summary}
                      dwgExport={progress.result.dwg_export}
                      releaseAllowed={false}
                      hasDwgFile={false}
                      animateKey={job.jobId ? `${job.jobId}:failed` : "failed"}
                      onOpenSettings={onOpenSettings}
                    />
                  )}
                  <ProgressStages progress={progress} />
                </>
              )}
              <details className="generation-snapshot">
                <summary>本次输入快照</summary>
                <SnapshotRows
                  design={job.reviewed ?? design}
                  machine={validation?.machine ?? selectedMachine}
                />
              </details>
            </div>
          )}
        </aside>
        <DrawingCanvas
          scene={scene}
          taskId={job.step === 3 ? job.jobId : null}
          highlightRole={canvasHighlight.role}
          highlightGroup={canvasHighlight.group}
          generationStage={
            job.step === 3
              ? (progress?.stage ?? (job.starting ? "queued" : null))
              : null
          }
          generationRunning={isRunning}
          generationFailed={job.step === 3 && failed}
          onNotify={handleCanvasNotify}
          onSelectRole={handleCanvasSelectRole}
          editableDimensions={editableDimensions}
          dimensionEditMode={dimensionEditMode}
          dimensionOffsets={dimEditHistory.present}
          renderedDimensionOffsets={job.renderedOffsets}
          canUndoDimensionOffsets={dimEditHistory.past.length > 0}
          dimensionLayoutSyncing={
            job.step === 2 ? step2DebouncePending || job.layoutSyncing : false
          }
          dimensionLayoutSaving={
            job.step === 3 ? savingDimensionLayout : false
          }
          dimensionLayoutError={
            job.step === 2
              ? job.layoutSyncError
              : job.step === 3
                ? step3LayoutError
                : null
          }
          hasUnsavedDimensionOffsets={hasUnsavedDimensionOffsets}
          onChangeDimensionOffsets={handleDimensionOffsetsChange}
          onUndoDimensionOffsets={handleUndoDimensionOffsets}
          onResetDimensionOffsets={handleResetDimensionOffsets}
          onSaveDimensionOffsets={
            dimensionEditMode === "release"
              ? () => void handleSaveDimensionOffsets()
              : undefined
          }
        />
      </div>
      <footer className="workbench-actions">
        {job.step === 1 && !job.validating && !inputError && liveDerived ? (
          <div
            className={`live-preview-strip${!inputsSyntacticallyValid ? " is-stale" : ""}`}
            aria-live="polite"
            aria-label="实时参数计算预览"
          >
            <span
              className={`live-indicator ${
                job.liveValidating
                  ? "is-busy"
                  : !inputsSyntacticallyValid
                    ? "is-stale"
                    : ""
              }`}
              title={
                job.liveValidating
                  ? "正在同步实时几何…"
                  : !inputsSyntacticallyValid
                    ? "输入编辑中，暂显示上次有效预览"
                    : "实时几何预览已就绪"
              }
              aria-hidden="true"
            />
            <button
              type="button"
              className={`live-metric-btn is-static${activeRowKey === "slot_width" ? " is-highlighted" : ""}`}
              onMouseEnter={() => setHoveredRowKey("slot_width")}
              onMouseLeave={() => setHoveredRowKey(null)}
              onClick={() =>
                setPinnedRowKey((prev) =>
                  prev === "slot_width" ? null : "slot_width",
                )
              }
            >
              槽宽 <strong>{mm(liveDerived.slot_width)}</strong>
              <small>±{mm(liveDerived.slot_width_tolerance)}</small>
            </button>
            <span className="live-sep" aria-hidden="true">
              ·
            </span>
            <button
              type="button"
              className={`live-metric-btn is-static${activeRowKey === "guide_thickness" ? " is-highlighted" : ""}`}
              onMouseEnter={() => setHoveredRowKey("guide_thickness")}
              onMouseLeave={() => setHoveredRowKey(null)}
              onClick={() =>
                setPinnedRowKey((prev) =>
                  prev === "guide_thickness" ? null : "guide_thickness",
                )
              }
            >
              导轨厚度 <strong>{mm(liveDerived.guide_thickness)}</strong>
            </button>
            <span className="live-sep" aria-hidden="true">
              ·
            </span>
            <button
              type="button"
              className={`live-metric-btn is-static${activeRowKey === "center_opening" ? " is-highlighted" : ""}`}
              onMouseEnter={() => setHoveredRowKey("center_opening")}
              onMouseLeave={() => setHoveredRowKey(null)}
              onClick={() =>
                setPinnedRowKey((prev) =>
                  prev === "center_opening" ? null : "center_opening",
                )
              }
            >
              入丝口 <strong>{mm(liveDerived.center_opening)}</strong>
            </button>
            {liveArcRadius != null && (
              <>
                <span className="live-sep" aria-hidden="true">
                  ·
                </span>
                <button
                  type="button"
                  className={`live-metric-btn is-static${activeRowKey === "arc_radius" ? " is-highlighted" : ""}`}
                  onMouseEnter={() => setHoveredRowKey("arc_radius")}
                  onMouseLeave={() => setHoveredRowKey(null)}
                  onClick={() =>
                    setPinnedRowKey((prev) =>
                      prev === "arc_radius" ? null : "arc_radius",
                    )
                  }
                >
                  型腔 <strong>R{mm(liveArcRadius)}</strong>
                </button>
              </>
            )}
          </div>
        ) : (
          <div
            className={`action-state ${
              job.step === 1 &&
              !job.validating &&
              !inputError &&
              !job.liveValidating &&
              !job.liveError
                ? "sr-only"
                : ""
            } ${failed || inputError ? "failed" : job.step === 2 || passed ? "passed" : ""}`}
          >
            <span>
              {failed || inputError ? (
                <AlertTriangle size={14} aria-hidden="true" />
              ) : job.step === 2 || passed ? (
                <Check size={14} aria-hidden="true" />
              ) : job.liveValidating || job.validating ? (
                <Loader2 className="spin" size={13} aria-hidden="true" />
              ) : (
                "○"
              )}
            </span>
            <p>
              {job.step === 1
                ? inputError
                  ? "请检查输入"
                  : job.validating
                    ? "正在计算…"
                    : job.liveValidating
                      ? "正在更新实时预览…"
                      : job.liveError
                        ? `实时校验提示：${job.liveError}`
                        : "待计算"
                : job.step === 2
                  ? "计算通过"
                  : passed
                    ? "生成完成"
                    : failed
                      ? "请修正参数后重试"
                      : job.connectionError
                        ? "进度连接中断 · 可重新连接同一任务"
                        : job.pollRetryAttempt > 0
                          ? `进度连接波动，正在自动重试 (${job.pollRetryAttempt}/3)…`
                          : (progress?.message ?? "正在提交任务…")}
            </p>
          </div>
        )}
        <div
          className="action-buttons"
          onClickCapture={(event) => {
            // A second click must not activate a different action after a fast step change.
            if (event.detail > 1) {
              event.preventDefault();
              event.stopPropagation();
            }
          }}
          onKeyDownCapture={(event) => {
            if (event.repeat && (event.key === "Enter" || event.key === " "))
              event.preventDefault();
          }}
        >
          {job.step !== 1 && (
            <button
              type="button"
              className="button secondary"
              onClick={requestBackToStep1}
            >
              {failed ? "返回修正参数" : "返回修改"}
            </button>
          )}
          {job.step === 1 ? (
            <button
              key="validate"
              type="button"
              className="button primary with-icon-right"
              disabled={!canValidate}
              onClick={handleValidateClick}
            >
              {job.validating ? "正在解析…" : "确认计算"}
              <CrossfadeIcon
                active={job.validating}
                activeIcon={<Loader2 className="spin" size={15} />}
                inactiveIcon={<ArrowRight size={15} />}
              />
            </button>
          ) : job.step === 2 ? (
            <button
              key="generate"
              type="button"
              className="button primary with-icon-right"
              disabled={job.starting}
              onClick={handleGenerateClick}
            >
              生成并校验图纸
              <ArrowRight size={15} aria-hidden="true" />
            </button>
          ) : passed || failed ? (
            <button
              key="new-task"
              type="button"
              className="button primary with-icon"
              onClick={onNew}
            >
              <Plus size={15} aria-hidden="true" />
              新建任务
            </button>
          ) : (
            <>
              {job.jobId && (
                <button
                  type="button"
                  className="button danger with-icon"
                  disabled={job.cancelling}
                  onClick={() => void job.cancelJob()}
                >
                  {job.cancelling ? (
                    <Loader2 className="spin" size={14} aria-hidden="true" />
                  ) : (
                    <Square size={13} aria-hidden="true" />
                  )}
                  {job.cancelling ? "正在取消…" : "取消任务"}
                </button>
              )}
              <button
                key="generating"
                type="button"
                className="button primary"
                disabled
              >
                {job.starting
                  ? "正在提交…"
                  : job.connectionError
                    ? "等待恢复连接"
                    : "正在生成…"}
              </button>
            </>
          )}
        </div>
      </footer>
      <ConfirmDialog
        open={leaveConfirmOpen}
        title="正在生成图纸，确认返回修改？"
        description="当前任务仍在执行。返回修改参数将尝试中止当前生成任务。"
        confirmLabel="中止并返回"
        cancelLabel="继续等待"
        tone="danger"
        busy={job.cancelling}
        onClose={() => {
          if (!job.cancelling) setLeaveConfirmOpen(false);
        }}
        onConfirm={async () => {
          if (job.jobId) {
            await job.cancelJob();
          }
          setLeaveConfirmOpen(false);
          backToInput();
        }}
      />
    </section>
  );
}
